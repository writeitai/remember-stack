"""Keep dispatch-time provider evidence alongside unchanged v4 receipts."""

from collections.abc import Sequence

from alembic import op

revision: str = "p9_66_0087"
down_revision: str | None = "p9_65_0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add an exact ledger and a separate, replayable cost proof outbox."""
    op.execute("""
      ALTER TABLE managed_ingest_measurements
        ADD COLUMN provider_cost_tariffs jsonb,
        ADD COLUMN provider_cost_close_reason text;
      CREATE TABLE managed_provider_calls (
        slot_id uuid PRIMARY KEY,
        measurement_id uuid NOT NULL REFERENCES managed_ingest_measurements,
        processing_id uuid NOT NULL,
        attempt integer NOT NULL CHECK (attempt > 0),
        provider text NOT NULL,
        model text NOT NULL,
        issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        native_id_digest text,
        cost_usd numeric CHECK (cost_usd >= 0),
        billable_units bigint CHECK (billable_units >= 0),
        tariff_digest text,
        disposition text CHECK (disposition IN (
          'cost', 'unbilled', 'duplicate', 'conflict', 'late'
        )),
        CHECK ((billable_units IS NULL) = (tariff_digest IS NULL)),
        CHECK (disposition <> 'cost' OR
               (cost_usd IS NOT NULL AND native_id_digest IS NOT NULL))
      );
      CREATE INDEX ix_managed_provider_calls_measurement
        ON managed_provider_calls (measurement_id, slot_id);
      CREATE UNIQUE INDEX uq_managed_provider_native_cost
        ON managed_provider_calls (provider, native_id_digest)
        WHERE disposition = 'cost';
      CREATE TABLE managed_provider_cost_conflicts (
        slot_id uuid NOT NULL REFERENCES managed_provider_calls,
        evidence_digest text NOT NULL,
        native_id_digest text,
        cost_usd numeric,
        billable_units bigint,
        tariff_digest text,
        observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (slot_id, evidence_digest)
      );
      CREATE TABLE managed_provider_projection_sources (
        application_id uuid PRIMARY KEY,
        measurement_id uuid NOT NULL REFERENCES managed_ingest_measurements
      );
      CREATE INDEX ix_managed_provider_projections_measurement
        ON managed_provider_projection_sources (measurement_id, application_id);
      CREATE INDEX ix_normalize_staging_application
        ON normalize_observation_staging (deployment_id, application_id, version_id);
      CREATE TABLE managed_provider_cost_attestations (
        measurement_id uuid PRIMARY KEY REFERENCES managed_ingest_outcomes,
        body bytea NOT NULL,
        delivery_attempts integer NOT NULL DEFAULT 0,
        next_attempt_at timestamptz,
        accepted_at timestamptz,
        rejected_at timestamptz
      );
      CREATE INDEX ix_managed_provider_cost_delivery
        ON managed_provider_cost_attestations (next_attempt_at, measurement_id)
        WHERE accepted_at IS NULL AND rejected_at IS NULL;
    """)


def downgrade() -> None:
    """Refuse to erase dispatch or attestation evidence."""
    op.execute("""
      LOCK TABLE managed_ingest_measurements, managed_provider_calls,
        managed_provider_cost_conflicts, managed_provider_cost_attestations,
        managed_provider_projection_sources
        IN ACCESS EXCLUSIVE MODE;
      DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM managed_ingest_measurements
                   WHERE provider_cost_tariffs IS NOT NULL)
           OR EXISTS (SELECT 1 FROM managed_provider_calls)
           OR EXISTS (SELECT 1 FROM managed_provider_cost_attestations) THEN
          RAISE EXCEPTION 'p9_66_0087 downgrade would discard provider cost evidence';
        END IF;
      END $$;
      DROP TABLE managed_provider_cost_attestations;
      DROP TABLE managed_provider_cost_conflicts;
      DROP TABLE managed_provider_calls;
      DROP TABLE managed_provider_projection_sources;
      DROP INDEX ix_normalize_staging_application;
      ALTER TABLE managed_ingest_measurements
        DROP COLUMN provider_cost_close_reason,
        DROP COLUMN provider_cost_tariffs;
    """)
