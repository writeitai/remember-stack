"""Scheduled reconciliation of stored values (D180 §5.2.3, D181 §8).

A stored value is kept exact by the transaction that changes its authority.
This task recomputes each one from its authority once a day, repairs any
difference, and logs ``stored_value_drift`` at ERROR: drift is a bug in a
write path, or a write made outside the engine. The entity survivor mapping
(D181) is the first stored value; a later one adds its reconciler to
:meth:`StoredValueReconciler.reconcile`.
"""

from datetime import datetime
from datetime import UTC
import logging
from typing import Final
from uuid import UUID
from uuid import uuid5

from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.model import EnqueueWork
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingTarget
from rememberstack.spine.work_ledger import enqueue_on

_logger = logging.getLogger(__name__)

STORED_VALUES_VERSION: Final = "rememberstack.stored_values/v1"
"""Component version of the ``reconcile_stored_values`` stage and its slots."""

RECONCILE_INTERVAL_S: Final = 86_400
"""One run per deployment per day (a starting cadence)."""

SEEDED_SLOTS: Final = 7
"""Runs kept seeded ahead, so a run that fails for good leaves the next ones."""

SURVIVOR_BATCH_SIZE: Final = 1_000
"""Entity IDs per survivor reconciliation transaction (a starting value)."""

_RECONCILE_SURVIVORS = text(
    "SELECT last_entity_id, repaired FROM reconcile_entity_survivors("
    "CAST(:deployment_id AS uuid), CAST(:after AS uuid),"
    " CAST(:batch_size AS integer))"
)


class StoredValueReconciler:
    """Seed the daily slots and reconcile every stored value of a deployment."""

    def __init__(self, *, engine: Engine) -> None:
        """Bind the deployment's engine; every transaction runs READ COMMITTED."""
        self._engine = engine.execution_options(isolation_level="READ COMMITTED")

    def schedule(self, *, deployment_id: UUID) -> None:
        """Seed the next :data:`SEEDED_SLOTS` daily runs in one transaction.

        Slot targets are deterministic, so seeding a slot that already has a
        row is harmless; there is no scheduler or timer row.
        """
        with self._engine.begin() as connection:
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            first = int(now.timestamp() // RECONCILE_INTERVAL_S) + 1
            for slot in range(first, first + SEEDED_SLOTS):
                enqueue_on(
                    connection=connection,
                    work=EnqueueWork(
                        deployment_id=deployment_id,
                        target_kind=ProcessingTarget.STORED_VALUES,
                        target_id=uuid5(
                            deployment_id,
                            f"stored-values:{RECONCILE_INTERVAL_S}:{slot}",
                        ),
                        stage=PipelineStage.RECONCILE_STORED_VALUES,
                        component_version=STORED_VALUES_VERSION,
                        content_hash=STORED_VALUES_VERSION,
                        lane=None,
                        not_before=datetime.fromtimestamp(
                            slot * RECONCILE_INTERVAL_S, tz=UTC
                        ),
                    ),
                )

    def reconcile(self, *, deployment_id: UUID) -> int:
        """Reconcile every stored value; return the number of rows repaired."""
        return self._reconcile_survivors(deployment_id=deployment_id)

    def _reconcile_survivors(self, *, deployment_id: UUID) -> int:
        """Check ``entity_survivors`` against the redirects, batch by batch.

        Each batch is its own transaction. The ERROR for a repaired batch is
        logged before that transaction commits, so a committed repair has
        always been reported; a crash in between rolls the repair back and
        the next run repairs and reports it again.
        """
        repaired = 0
        after: UUID | None = None
        while True:
            with self._engine.begin() as connection:
                row = connection.execute(
                    _RECONCILE_SURVIVORS,
                    {
                        "deployment_id": deployment_id,
                        "after": after,
                        "batch_size": SURVIVOR_BATCH_SIZE,
                    },
                ).one()
                if row.repaired:
                    _logger.error(
                        "stored value entity_survivors drifted from its authority;"
                        " repaired %d rows of deployment %s",
                        row.repaired,
                        deployment_id,
                        extra={
                            "error_code": "stored_value_drift",
                            "stored_value": "entity_survivors",
                            "deployment_id": str(deployment_id),
                            "repaired": row.repaired,
                        },
                    )
            if row.last_entity_id is None:
                return repaired
            repaired += row.repaired
            after = row.last_entity_id
