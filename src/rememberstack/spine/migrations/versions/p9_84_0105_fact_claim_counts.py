"""D180: each visible fact carries its live claim count and latest link.

The remember.dev console sorts observations by how many claims mention them
and by when evidence last arrived. It aggregated
``memory_v1.fact_claim_evidence_live`` over the whole deployment and joined
that to ``facts_visible_history``: every evidence row paid the view's fact
visibility check again, and the planner, which cannot estimate an aggregate's
row count, rescanned the aggregate once per fact. On the WriteIt Brain the two
sorts took 6.3 s and 6.8 s against a 5 s budget.

``facts_visible_history`` now publishes both values per fact:
``claim_count_current`` counts the distinct claims of the fact's
``fact_claim_evidence_live`` rows, and ``last_linked_at_current`` is the latest
``linked_at`` among them. A lateral aggregate keyed by the fact reads only that
fact's evidence, and a visible fact needs no second visibility check, so a
sorted page costs about as much as reading the facts. A read that does not
select the columns plans exactly as before: PostgreSQL removes a left join to
an aggregate that is not used.

PostgreSQL cannot drop a view's column in place, so the downgrade drops the
view and the four views built on it and recreates D182's definitions
(p9_80_0101) with their recorded owners and grants.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from rememberstack.spine.migrations._helpers import _split_sql
from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
    _RECORD_VIEW_COLUMN_PRIVILEGES,
)
from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
    _RECORD_VIEW_PRIVILEGES,
)
from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
    _restore_privileges,
)
from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
    D182_VIEW_DDL,
)

revision: str = "p9_84_0105"
down_revision: str | None = "p9_83_0104"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VIEW = "memory_v1.facts_visible_history"
_DEPENDENTS = (
    "memory_v1.facts_current",
    "memory_v1.contradiction_members_current",
    "memory_v1.graph_edges_visible_history",
    "memory_v1.graph_edges_current",
)
"""Every view built on ``facts_visible_history``; the downgrade recreates them."""
_ADDED = ("claim_count_current", "last_linked_at_current")


def _d182_views(names: Sequence[str]) -> list[str]:
    """D182's definitions and comments of the named views, in creation order."""
    statements = [
        statement
        for statement in _split_sql(sql=D182_VIEW_DDL)
        if statement.startswith(
            tuple(
                prefix
                for name in names
                for prefix in (f"CREATE VIEW {name} (", f"COMMENT ON VIEW {name} IS")
            )
        )
    ]
    if len(statements) != 2 * len(names):
        raise RuntimeError("D182 does not author the fact views as expected")
    return statements


def _created(statements: Sequence[str]) -> list[str]:
    """The view names the statements create, in order."""
    return [
        statement.removeprefix("CREATE VIEW ").split(" ", 1)[0]
        for statement in statements
        if statement.startswith("CREATE VIEW ")
    ]


def _replace(*, sql: str, old: str, new: str) -> str:
    """Replace an exact authored fragment, refusing any other shape."""
    if sql.count(old) != 1:
        raise RuntimeError("D182 facts_visible_history has an unexpected shape")
    return sql.replace(old, new)


_PREVIOUS = "\n".join(_d182_views([_VIEW])) + "\n"

FACT_CLAIM_COUNTS_DDL = _replace(
    sql=_replace(
        sql=_PREVIOUS.replace("CREATE VIEW", "CREATE OR REPLACE VIEW", 1),
        old=(
            "  valid_precision -- Chosen world-date precision; unknown and partial"
            " boundaries are distinct from explicitly open.\n) AS\n"
        ),
        new=(
            "  valid_precision, -- Chosen world-date precision; unknown and partial"
            " boundaries are distinct from explicitly open.\n"
            "  claim_count_current, -- LIVE count of distinct current-testimony"
            " claims linked to the fact in fact_claim_evidence_live, of either"
            " stance, read now and never a historical reconstruction.\n"
            "  last_linked_at_current -- When the latest of those claim links was"
            " recorded, null when the fact has none; a processing instant rather"
            " than a validity clock, read now.\n"
            ") AS\n"
        ),
    ),
    old="    valid_precision\n   FROM v_memory_fact_visible fact;",
    new=(
        "    valid_precision,\n"
        "    evidence.claim_count_current,\n"
        "    evidence.last_linked_at_current\n"
        "   FROM v_memory_fact_visible fact\n"
        "     LEFT JOIN LATERAL ( SELECT count(DISTINCT claim.claim_id)"
        " AS claim_count_current,\n"
        "            max(claim.linked_at) AS last_linked_at_current\n"
        "           FROM v_memory_fact_claim_live claim\n"
        "          WHERE claim.fact_kind = fact.fact_kind"
        " AND claim.fact_id = fact.fact_id) evidence ON true;"
    ),
)
"""``facts_visible_history`` with each fact's live claim count and latest link."""


def upgrade() -> None:
    """Append the two columns; every existing column keeps its meaning."""
    apply_view_ddl(sql=FACT_CLAIM_COUNTS_DDL)


def downgrade() -> None:
    """Recreate D182's fact views without the columns, with their privileges."""
    connection = op.get_bind()
    statements = _d182_views([_VIEW, *_DEPENDENTS])
    names = _created(statements)
    views = list(connection.execute(text(_RECORD_VIEW_PRIVILEGES), {"names": names}))
    # A grant on an appended column has nothing to return to.
    view_columns = [
        row
        for row in connection.execute(
            text(_RECORD_VIEW_COLUMN_PRIVILEGES), {"names": names}
        )
        if not (row.name == _VIEW and row.column_name in _ADDED)
    ]
    if {row.name for row in views} != set(names):
        raise RuntimeError("D180 found a different set of fact views than expected")
    for name in reversed(names):  # dependents first
        op.execute(f"DROP VIEW {name}")
    apply_view_ddl(sql="\n".join(statements) + "\n")
    _restore_privileges(
        connection=connection, views=views, view_columns=view_columns, functions=[]
    )
