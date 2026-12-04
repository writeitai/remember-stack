"""Store a pending quote reference alongside its exact source receipt."""

from collections.abc import Sequence

from alembic import op

revision: str = "p9_67_0088"
down_revision: str | None = "p9_66_0087"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the optional data-plane projection without rewriting receipt rows."""
    # All pre-existing rows acquire nulls. Enforce the shape on writes
    # without scanning receipt history under the ALTER TABLE lock.
    op.execute(
        """
        ALTER TABLE managed_ingest_measurements
          ADD COLUMN pending_quote_id uuid,
          ADD COLUMN pending_quote_digest text,
          ADD COLUMN pending_quote_expires_at timestamptz,
          ADD COLUMN last_quote_sequence bigint,
          ADD COLUMN last_quote_id uuid,
          ADD COLUMN quote_sequences jsonb,
          ADD CONSTRAINT managed_ingest_pending_quote_shape CHECK (
            num_nonnulls(pending_quote_id, pending_quote_digest, pending_quote_expires_at) = 0
            OR (
              num_nonnulls(pending_quote_id, pending_quote_digest, pending_quote_expires_at) = 3
              AND pending_quote_digest ~ '^[0-9a-f]{64}$'
              AND v4_measurement IS NOT NULL
              AND last_quote_sequence IS NOT NULL
              AND last_quote_sequence > 0
              AND last_quote_id IS NOT NULL
              AND last_quote_id = pending_quote_id
            )
          ) NOT VALID
        """
    )


def downgrade() -> None:
    """Drop the replayable projection while preserving all metering evidence."""
    op.execute(
        """
        ALTER TABLE managed_ingest_measurements
          DROP CONSTRAINT managed_ingest_pending_quote_shape,
          DROP COLUMN pending_quote_id,
          DROP COLUMN pending_quote_digest,
          DROP COLUMN pending_quote_expires_at,
          DROP COLUMN last_quote_sequence,
          DROP COLUMN last_quote_id,
          DROP COLUMN quote_sequences
        """
    )
