"""Run D165 ``discard_object`` work in tests, as a self-hosted worker would."""

from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.model import PipelineStage
from rememberstack.model import RunResultOutcome
from rememberstack.ports.purge import ObjectPurgePort
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import Worker
from rememberstack.workers.discard import DiscardObjectHandler


def run_discards(
    *, engine: Engine, raw_store: ObjectPurgePort
) -> list[RunResultOutcome]:
    """Run every due discard item once; return each attempt's outcome.

    The worker names the database's deployment (its ``deployments`` row) in
    its telemetry, as a self-hosted worker names its configured one.
    """
    with engine.connect() as connection:
        deployment_id = connection.execute(
            text("SELECT deployment_id FROM deployments")
        ).scalar_one()
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.DISCARD_OBJECT,
        handler=DiscardObjectHandler(
            catalog=DocumentCatalog(engine=engine), raw_store=raw_store
        ),
    )
    worker = Worker(
        ledger=WorkLedger(engine=engine, settings=WorkLedgerSettings()),
        registry=registry,
        deployment_id=deployment_id,
    )
    outcomes: list[RunResultOutcome] = []
    while True:
        result = worker.run_one(stage=PipelineStage.DISCARD_OBJECT, lane=None)
        if result.outcome is RunResultOutcome.NO_WORK:
            return outcomes
        outcomes.append(result.outcome)


def discard_items(*, engine: Engine) -> list[tuple[str, str, str | None]]:
    """Every discard item: status, content hash and the key it still holds."""
    with engine.connect() as connection:
        return [
            (row.status, row.content_hash, row.key)
            for row in connection.execute(
                text(
                    "SELECT status::text AS status, content_hash,"
                    " payload->>'key' AS key FROM processing_state"
                    " WHERE stage = 'discard_object' ORDER BY enqueued_at"
                )
            )
        ]


def defer_discards(*, engine: Engine) -> None:
    """Hold every unfinished item back, as a long dependency backoff would."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET not_before = now() + interval '1 day'"
                " WHERE stage = 'discard_object' AND status = 'pending'"
            )
        )


def wake_discards(*, engine: Engine) -> None:
    """Make every retrying item due now, as its backoff running out would."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET not_before = now()"
                " WHERE stage = 'discard_object' AND status = 'failed'"
            )
        )
