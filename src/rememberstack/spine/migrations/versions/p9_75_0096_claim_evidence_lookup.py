"""Check fact visibility after selecting the claim evidence rows."""

from collections.abc import Sequence

from rememberstack.spine.migrations._helpers import _split_sql
from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations.versions.p9_09_0030_fact_authority_performance import (
    FACT_AUTHORITY_DDL,
)

revision: str = "p9_75_0096"
down_revision: str | None = "p9_74_0095"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The keyed lateral lookup prevents an evidence read for one claim from
# iterating through the entire set of visible facts first.
CLAIM_EVIDENCE_LOOKUP_DDL = """
CREATE OR REPLACE VIEW memory_v1.fact_claim_evidence_live (
  deployment_id,
  fact_kind,
  fact_id,
  claim_id,
  stance,
  doc_id,
  source_kind,
  source_handle,
  asserted_at,
  claim_valid_from,
  claim_valid_until,
  claim_valid_precision,
  claim_valid_kind,
  linked_at
) AS
SELECT evidence.*
FROM v_memory_fact_claim_live AS evidence
JOIN LATERAL (
  SELECT 1
  FROM v_memory_fact_visible AS fact
  WHERE fact.deployment_id = evidence.deployment_id
    AND fact.fact_kind = evidence.fact_kind
    AND fact.fact_id = evidence.fact_id
  LIMIT 1
) AS visible ON true;
"""


def upgrade() -> None:
    """Use a visibility lookup scoped to the fact named by each evidence row."""
    apply_view_ddl(sql=CLAIM_EVIDENCE_LOOKUP_DDL)


def downgrade() -> None:
    """Restore the previous join plan."""
    prior = next(
        statement
        for statement in _split_sql(sql=FACT_AUTHORITY_DDL)
        if statement.startswith(
            "CREATE OR REPLACE VIEW memory_v1.fact_claim_evidence_live ("
        )
    )
    apply_view_ddl(sql=prior)
