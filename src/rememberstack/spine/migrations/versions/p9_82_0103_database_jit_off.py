"""D180: every session of the deployment's database runs with JIT off.

The view trees' cost estimates exceed ``jit_above_cost`` by orders of
magnitude, and since the keyed evidence arms (p9_81_0102) they exceed
``jit_optimize_above_cost`` too. A read of a few rows then spends seconds
compiling: a whole scan of ``memory_v1.fact_claim_evidence_live`` on a corpus
of 13 evidence rows took 7.8 s with JIT and 6 ms without. The SQL sandbox,
retrieval and graph queries already turn JIT off per transaction; other
readers of ``memory_v1``, such as a console, a health check or a customer's
own tool, open plain sessions. The setting is the database's default, so it
covers every role that connects, including roles created outside the engine,
and leaves the audited role settings untouched. A session may still turn JIT
on for itself. It takes effect in sessions opened after the upgrade.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "p9_82_0103"
down_revision: str | None = "p9_81_0102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Make JIT off the database's session default."""
    op.execute(
        "DO $$ BEGIN"
        " EXECUTE format('ALTER DATABASE %I SET jit = off', current_database());"
        " END $$"
    )


def downgrade() -> None:
    """Restore the server's JIT default for the database."""
    op.execute(
        "DO $$ BEGIN"
        " EXECUTE format('ALTER DATABASE %I RESET jit', current_database());"
        " END $$"
    )
