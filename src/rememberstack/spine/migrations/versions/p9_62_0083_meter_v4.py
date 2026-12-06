"""Add D123 proof alongside immutable historical managed-meter receipts.

The legacy producer can still write v3 before the fleet enables v4. Drain
and stop old producers and collectors before enabling v4 on a deployment.
Once v4 evidence exists, downgrading would discard billing history and is
refused. Operators install the new original-view capture reader at the cut.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "p9_62_0083"
down_revision: str | None = "p9_61_0082"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Keep old row semantics and add v4-only content-free columns."""
    op.execute("""
      ALTER TABLE managed_ingest_measurements
        ADD COLUMN v4_measurement jsonb,
        ADD COLUMN v4_dispatch_authorization jsonb,
        ADD COLUMN v4_final_tokens bigint CHECK (v4_final_tokens >= 0),
        ADD COLUMN v4_completed_pages integer CHECK (v4_completed_pages > 0),
        ADD CONSTRAINT managed_v4_evidence_requires_measurement CHECK (
          v4_measurement IS NOT NULL OR (
            v4_dispatch_authorization IS NULL AND v4_final_tokens IS NULL
            AND v4_completed_pages IS NULL
          )
        );
      ALTER TABLE managed_ingest_outcomes ADD COLUMN v4_outcome jsonb;
    """)


def downgrade() -> None:
    """Refuse to erase any v4 billing evidence."""
    op.execute("""
      LOCK TABLE managed_ingest_measurements, managed_ingest_outcomes
        IN ACCESS EXCLUSIVE MODE;
      DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM managed_ingest_measurements
                   WHERE v4_measurement IS NOT NULL OR v4_dispatch_authorization IS NOT NULL
                      OR v4_final_tokens IS NOT NULL OR v4_completed_pages IS NOT NULL)
           OR EXISTS (SELECT 1 FROM managed_ingest_outcomes
                      WHERE v4_outcome IS NOT NULL) THEN
          RAISE EXCEPTION 'p9_62_0083 downgrade would discard v4 meter evidence';
        END IF;
      END $$;
      ALTER TABLE managed_ingest_outcomes DROP COLUMN v4_outcome;
      ALTER TABLE managed_ingest_measurements
        DROP CONSTRAINT managed_v4_evidence_requires_measurement,
        DROP COLUMN v4_measurement,
        DROP COLUMN v4_dispatch_authorization,
        DROP COLUMN v4_final_tokens,
        DROP COLUMN v4_completed_pages;
    """)
