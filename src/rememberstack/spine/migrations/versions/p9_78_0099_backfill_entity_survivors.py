"""D181: fill ``entity_survivors`` for every deployment.

revision: p9_78_0099

p9_77_0098 committed the table, its functions and the triggers that keep it
exact from then on. This revision writes the rows of every merged entity
that existed before. Each deployment is filled in keyset batches, each its
own transaction; a batch that has rows to write holds the deployment's
identity epoch exclusive like a merge, so a merge, un-merge or sweep waits
for one short batch, and readers never wait. Every lock wait keeps the
runner's timeout (D161): a batch that times out fails the revision, and the
runner's retry resumes from p9_77_0098, reading the finished batches without
the epoch. A redirect that changes after its batch commits is recomputed by
its trigger, so the table is complete when the last batch commits. No reader
uses it until p9_79_0100 switches the views. Offline ``--sql`` mode is
refused.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text

from rememberstack.spine.migrations.versions.p9_77_0098_entity_survivors import (
    restore_walk_views,
)

revision: str = "p9_78_0099"
down_revision: str | None = "p9_77_0098"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL_BATCH_SIZE = 1_000
"""Entity IDs per backfill transaction (a starting value, D181 §10)."""


def upgrade() -> None:
    """Fill every deployment in committed batches."""
    if op.get_context().as_sql:
        raise RuntimeError(
            "D181 p9_78_0099 backfills entity_survivors in committed batches and"
            " cannot run in offline --sql mode; run `upgrade` against the database"
        )
    with op.get_context().autocommit_block():
        _backfill(connection=op.get_bind())


def downgrade() -> None:
    """Restore any switched view; p9_77_0098's triggers keep the rows exact."""
    if op.get_context().as_sql:
        raise RuntimeError("D181 p9_78_0099 requires an online downgrade")
    restore_walk_views()


def _backfill(*, connection: Connection) -> None:
    """Fill every deployment in batches that each hold the epoch only to write."""
    deployments = connection.execute(
        text("SELECT deployment_id FROM deployments ORDER BY deployment_id")
    ).scalars()
    for deployment_id in list(deployments):
        after = None
        while True:
            after = connection.execute(
                text(
                    "SELECT last_entity_id FROM reconcile_entity_survivors("
                    "CAST(:deployment_id AS uuid), CAST(:after AS uuid),"
                    " CAST(:batch_size AS integer))"
                ),
                {
                    "deployment_id": deployment_id,
                    "after": after,
                    "batch_size": BACKFILL_BATCH_SIZE,
                },
            ).scalar_one()
            if after is None:
                break
