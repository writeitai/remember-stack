"""Key the live mention survivor walk and share exact entity counts."""

from collections.abc import Sequence

from alembic import op

from rememberstack.spine.migrations._helpers import _split_sql
from rememberstack.spine.migrations.versions.p9_14_0035_drop_entity_type import (
    MEMORY_V1_TYPE_CUT_DDL,
)
from rememberstack.spine.migrations.versions.p9_48_0069_shared_eligibility import (
    ENTITIES_CONSTRAINED_PROVENANCE_DDL,
)

revision: str = "p9_65_0086"
down_revision: str | None = "p9_64_0085"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PRIOR_MENTIONS = next(
    statement
    for statement in _split_sql(sql=MEMORY_V1_TYPE_CUT_DDL)
    if statement.startswith("CREATE OR REPLACE VIEW v_memory_mention_current_content (")
)
_PRIOR_ENTITIES = _split_sql(sql=ENTITIES_CONSTRAINED_PROVENANCE_DDL)[0]


def _replace(*, source: str, old: str, new: str) -> str:
    """Replace one fragment of the frozen predecessor's authored view."""
    if source.count(old) != 1:
        raise RuntimeError("Unexpected Memory view definition")
    return source.replace(old, new)


# The lateral boundary makes PostgreSQL bind the decision's deployment and
# entity before starting the recursive merge walk, even with skewed estimates.
MENTION_SURVIVOR_DDL = _replace(
    source=_PRIOR_MENTIONS,
    old="""LEFT JOIN v_memory_entity_survivor AS s
  ON s.deployment_id = m.deployment_id
 AND s.entity_id = live.entity_id""",
    new="""LEFT JOIN LATERAL (
  SELECT survivor.survivor_entity_id
  FROM v_memory_entity_survivor AS survivor
  WHERE survivor.deployment_id = m.deployment_id
    AND survivor.entity_id = live.entity_id
  OFFSET 0
) AS s ON true""",
)

# A single grouped read serves count ordering across entities. The left join
# preserves visible entities with no current mentions and can be pruned when a
# query selects only identity fields. Visibility remains the existing EXISTS.
ENTITY_BROWSE_COUNTS_DDL = _replace(
    source=_replace(
        source=_PRIOR_ENTITIES,
        old="""  live.mention_count,
  live.document_count,""",
        new="""  coalesce(live.mention_count, 0::bigint),
  coalesce(live.document_count, 0::bigint),""",
    ),
    old="""LEFT JOIN LATERAL (
  SELECT coalesce(sum(edm.mention_count), 0)::bigint AS mention_count,
         count(*)::bigint AS document_count
  FROM memory_v1.entity_document_mentions AS edm
  WHERE edm.deployment_id = e.deployment_id
    AND edm.entity_id = e.entity_id
) AS live ON true""",
    new="""LEFT JOIN (
  SELECT edm.deployment_id, edm.entity_id,
         sum(edm.mention_count)::bigint AS mention_count,
         count(*) AS document_count
  FROM memory_v1.entity_document_mentions AS edm
  GROUP BY edm.deployment_id, edm.entity_id
) AS live ON live.deployment_id = e.deployment_id
         AND live.entity_id = e.entity_id""",
)


def upgrade() -> None:
    """Replace the view plans while preserving ownership, grants and comments."""
    op.execute(MENTION_SURVIVOR_DDL)
    op.execute(ENTITY_BROWSE_COUNTS_DDL)


def downgrade() -> None:
    """Restore the prior query plans without rewriting stored data."""
    op.execute(_PRIOR_ENTITIES)
    op.execute(_PRIOR_MENTIONS)
