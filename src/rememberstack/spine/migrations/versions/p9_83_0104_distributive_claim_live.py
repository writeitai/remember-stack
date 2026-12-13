"""D180: one join per evidence table and claim source in ``v_memory_fact_claim_live``.

p9_81_0102 reached the live and carried claim arms of this view through
``JOIN LATERAL``, keyed by each evidence row. That keeps a read of one fact's
or one document's evidence keyed, but a read of the whole view runs both claim
arms once per evidence row instead of joining the sets. The console's sort of
observations by mentions aggregates every observation's evidence, and it went
from about 2.6 s to past its 5 s budget on the largest Project.

A join to a union equals the union of the joins, so the view is now four
``UNION ALL`` arms, one per evidence table and claim source, and returns the
same rows. No arm joins a union, so a fact or document key still reaches each
arm's evidence and claim indexes, and a whole read can hash-join each arm.
The other two views of p9_81_0102 keep their per-row form. The downgrade
restores p9_81_0102's definition.
"""

from collections.abc import Sequence

from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations.versions.p9_81_0102_keyed_evidence_arms import (
    _PREVIOUS_CLAIM_LIVE,
)
from rememberstack.spine.migrations.versions.p9_81_0102_keyed_evidence_arms import (
    FACT_CLAIM_LIVE_DDL,
)

revision: str = "p9_83_0104"
down_revision: str | None = "p9_82_0103"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CLAIM_COLUMNS = (
    "source_kind",
    "source_handle",
    "asserted_at",
    "claim_valid_from",
    "claim_valid_until",
    "claim_valid_precision",
    "claim_valid_kind",
)


def _arm(*, kind: str, table: str, fact: str, source: str) -> str:
    claim = "".join(f"    claim.{column},\n" for column in _CLAIM_COLUMNS)
    return (
        f" SELECT '{kind}'::text AS fact_kind,\n"
        f"    evidence.{fact} AS fact_id,\n"
        "    evidence.claim_id,\n"
        "    evidence.stance::text AS stance,\n"
        "    evidence.doc_id,\n"
        f"{claim}"
        "    evidence.created_at AS linked_at\n"
        f"   FROM {table} evidence\n"
        f"     JOIN {source} claim"
        " ON claim.claim_id = evidence.claim_id AND claim.doc_id = evidence.doc_id"
    )


_HEADER, _BODY = _PREVIOUS_CLAIM_LIVE.split(") AS\n", 1)
_COMMENT = _BODY[_BODY.index("COMMENT ON VIEW v_memory_fact_claim_live IS") :]

DISTRIBUTIVE_CLAIM_LIVE_DDL = (
    _HEADER
    + ") AS\n"
    + "\nUNION ALL\n".join(
        _arm(kind=kind, table=table, fact=fact, source=source)
        for kind, table, fact in (
            ("relation", "relation_evidence", "relation_id"),
            ("observation", "observation_evidence", "observation_id"),
        )
        for source in ("memory_v1.claims_live", "v_memory_claim_carried_periodised")
    )
    + ";\n"
    + _COMMENT
)
"""Each evidence table joins each claim source in its own arm."""


def upgrade() -> None:
    """Replace the lateral claim arms with one join per arm."""
    apply_view_ddl(sql=DISTRIBUTIVE_CLAIM_LIVE_DDL)


def downgrade() -> None:
    """Restore p9_81_0102's lateral claim arms."""
    apply_view_ddl(sql=FACT_CLAIM_LIVE_DDL)
