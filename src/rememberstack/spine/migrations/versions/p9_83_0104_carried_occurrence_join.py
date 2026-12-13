"""D180: plan the carried-claim occurrence check as a join, not per claim.

``v_memory_claim_carried_periodised`` keeps a claim when its origin version is
no longer visible but a current reading still carries it. Its occurrence
``EXISTS`` named the claim's document in a ``JOIN ... ON`` clause. PostgreSQL
turns an ``EXISTS`` into a semi-join only when its outer references sit in the
``WHERE`` clause, so this one stayed a subplan, and a subplan runs inside the
claim scan before the view's other conditions. Every claim that a fact or a
claim view tried against the carried arm therefore walked every chunk of its
document and probed every ``chunk_claims`` partition, although the cheap
``NOT EXISTS`` over ``claims_visible_history`` then removed it. On the WriteIt
Brain that check was 2.4 s of the console's 6.3 s observation sort.

The document condition now sits in the ``EXISTS``'s ``WHERE`` clause. An inner
join's ``ON`` condition and a ``WHERE`` condition select the same rows, so the
view's rows are unchanged; the planner can now order the check with the others
and reach the occurrence through its ``claim_id`` index. The downgrade restores
D182's text (p9_80_0101).
"""

from collections.abc import Sequence

from rememberstack.spine.migrations._helpers import _split_sql
from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
    D182_VIEW_DDL,
)

revision: str = "p9_83_0104"
down_revision: str | None = "p9_82_0103"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VIEW = "v_memory_claim_carried_periodised"


def _previous() -> str:
    """D182's definition and comment of the view, as ``CREATE OR REPLACE``."""
    create = f"CREATE VIEW {_VIEW} ("
    statements = [
        statement
        for statement in _split_sql(sql=D182_VIEW_DDL)
        if statement.startswith((create, f"COMMENT ON VIEW {_VIEW} IS"))
    ]
    if len(statements) != 2 or not statements[0].startswith(create):
        raise RuntimeError(f"D182 does not author {_VIEW} as expected")
    return (
        "CREATE OR REPLACE VIEW"
        + statements[0].removeprefix("CREATE VIEW")
        + "\n"
        + statements[1]
        + "\n\n"
    )


def _moved(sql: str) -> str:
    """Move the occurrence's document condition from ``ON`` to ``WHERE``."""
    fragments = (
        (
            "JOIN chunks ch ON ch.chunk_id = occurrence.chunk_id"
            " AND ch.doc_id = c.doc_id\n",
            "JOIN chunks ch ON ch.chunk_id = occurrence.chunk_id\n",
        ),
        (
            "WHERE occurrence.claim_id = c.claim_id));",
            "WHERE occurrence.claim_id = c.claim_id AND ch.doc_id = c.doc_id));",
        ),
    )
    for old, new in fragments:
        if sql.count(old) != 1:
            raise RuntimeError(f"D182 {_VIEW} has an unexpected shape")
        sql = sql.replace(old, new)
    return sql


_PREVIOUS_CARRIED = _previous()

CARRIED_OCCURRENCE_DDL = _moved(_PREVIOUS_CARRIED)
"""The carried-claim view with an occurrence check PostgreSQL can join."""


def upgrade() -> None:
    """Replace the view body; its rows stay the same."""
    apply_view_ddl(sql=CARRIED_OCCURRENCE_DDL)


def downgrade() -> None:
    """Restore D182's view body."""
    apply_view_ddl(sql=_PREVIOUS_CARRIED)
