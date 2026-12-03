"""Bind current mention survivor lookups to each resolution decision."""

from collections.abc import Sequence

from alembic import op

from rememberstack.spine.migrations._helpers import _split_sql
from rememberstack.spine.migrations.versions.p9_14_0035_drop_entity_type import (
    MEMORY_V1_TYPE_CUT_DDL,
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


_PRIOR_JOIN = """LEFT JOIN v_memory_entity_survivor AS s
  ON s.deployment_id = m.deployment_id
 AND s.entity_id = live.entity_id"""

if _PRIOR_MENTIONS.count(_PRIOR_JOIN) != 1:
    raise RuntimeError("Unexpected current mention view definition")

# The lateral boundary binds the decision's deployment and entity before
# PostgreSQL starts the merge walk, even with skewed estimates.
MENTION_SURVIVOR_DDL = _PRIOR_MENTIONS.replace(
    _PRIOR_JOIN,
    """LEFT JOIN LATERAL (
  SELECT survivor.survivor_entity_id
  FROM v_memory_entity_survivor AS survivor
  WHERE survivor.deployment_id = m.deployment_id
    AND survivor.entity_id = live.entity_id
  OFFSET 0
) AS s ON true""",
)


def upgrade() -> None:
    """Replace the view plan while preserving ownership, grants and comments."""
    op.execute(MENTION_SURVIVOR_DDL)


def downgrade() -> None:
    """Restore the prior query plan without rewriting stored data."""
    op.execute(_PRIOR_MENTIONS)
