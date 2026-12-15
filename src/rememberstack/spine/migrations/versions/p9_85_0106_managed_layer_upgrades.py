"""D184: separate immutable measurement scope for managed sources-to-full upgrades.

A managed deployment configured for sources-only processing closes each
version's original ``-sources-v1`` measurement, outcome, provider-call ledger,
and cost attestation when ``embed_chunk`` finishes. Upgrading that deployment
one-way to full processing attaches at most one sibling
``measurement_scope = 'layer_upgrade'`` row to each eligible historical version,
linked via ``upgrade_version_id``, ``parent_measurement_id``, and
``upgrade_request_id``, without mutating the closed ``'ingest'`` receipt.

D160 rolling-deploy compatibility:
- ``managed_ingest_measurements_one_per_version UNIQUE (version_id)`` is kept
  intact, so previous-release workers running ``INSERT ... ON CONFLICT
  (version_id) DO NOTHING`` keep working throughout the rollout.
- ``version_id`` becomes nullable and is ``NULL`` on ``'layer_upgrade'`` rows
  (which store the target version in ``upgrade_version_id``). Previous-release
  queries joining ``managed_ingest_measurements`` on ``version_id`` never see
  duplicate rows or upgrade scopes.
- Every downstream custody table (``managed_ingest_outcomes``,
  ``managed_provider_calls``, ``managed_provider_projection_sources``,
  ``managed_provider_projection_reuse``, ``managed_provider_cost_attestations``)
  already references ``managed_ingest_measurements(measurement_id)``, so no new
  tables are added to ``public`` and native storage capture continues working
  unchanged.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "p9_85_0106"
down_revision: str | None = "p9_84_0105"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add measurement_scope, upgrade_version_id, and parent link while preserving UNIQUE (version_id)."""
    op.execute(
        """
        ALTER TABLE managed_ingest_measurements
          ALTER COLUMN version_id DROP NOT NULL,
          ADD COLUMN measurement_scope text NOT NULL DEFAULT 'ingest',
          ADD COLUMN upgrade_version_id uuid,
          ADD COLUMN parent_measurement_id uuid
            REFERENCES managed_ingest_measurements(measurement_id) ON DELETE RESTRICT,
          ADD COLUMN upgrade_request_id uuid;

        ALTER TABLE managed_ingest_measurements
          ADD CONSTRAINT managed_ingest_measurements_scope_values CHECK (
            measurement_scope IN ('ingest', 'layer_upgrade')
          ),
          ADD CONSTRAINT managed_ingest_measurements_scope_contract CHECK (
            (measurement_scope = 'ingest'
             AND version_id IS NOT NULL
             AND upgrade_version_id IS NULL
             AND parent_measurement_id IS NULL
             AND upgrade_request_id IS NULL)
            OR (measurement_scope = 'layer_upgrade'
                AND version_id IS NULL
                AND upgrade_version_id IS NOT NULL
                AND parent_measurement_id IS NOT NULL
                AND parent_measurement_id <> measurement_id
                AND upgrade_request_id IS NOT NULL
                AND v4_measurement IS NOT NULL
                AND provider_cost_tariffs IS NOT NULL
                AND provider_dispatch_profile IS NOT NULL)
          );

        -- Keep managed_ingest_measurements_one_per_version UNIQUE (version_id) intact
        -- so previous-release INSERT ... ON CONFLICT (version_id) DO NOTHING stays valid (D160).
        ALTER TABLE managed_ingest_measurements
          DROP CONSTRAINT managed_ingest_measurements_opaque_lineage_id_key,
          ADD CONSTRAINT managed_ingest_measurements_opaque_lineage_scope_key
            UNIQUE (opaque_lineage_id, opaque_source_version_id, measurement_scope);

        CREATE UNIQUE INDEX uq_managed_ingest_measurements_upgrade_version
          ON managed_ingest_measurements (upgrade_version_id)
          WHERE upgrade_version_id IS NOT NULL;

        CREATE UNIQUE INDEX uq_managed_ingest_measurements_parent_upgrade
          ON managed_ingest_measurements (parent_measurement_id)
          WHERE parent_measurement_id IS NOT NULL;

        CREATE INDEX ix_managed_ingest_measurements_upgrade_request
          ON managed_ingest_measurements (upgrade_request_id, upgrade_version_id)
          WHERE upgrade_request_id IS NOT NULL;
        """
    )


def downgrade() -> None:
    """Restore NOT NULL version_id and original opaque uniqueness; refuse if upgrade rows exist."""
    op.execute(
        """
        LOCK TABLE managed_ingest_measurements IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
          IF EXISTS (
            SELECT 1 FROM managed_ingest_measurements
            WHERE measurement_scope <> 'ingest' OR version_id IS NULL
          ) THEN
            RAISE EXCEPTION 'p9_85_0106 downgrade would discard layer_upgrade measurements';
          END IF;
        END $$;

        DROP INDEX ix_managed_ingest_measurements_upgrade_request;
        DROP INDEX uq_managed_ingest_measurements_parent_upgrade;
        DROP INDEX uq_managed_ingest_measurements_upgrade_version;

        ALTER TABLE managed_ingest_measurements
          DROP CONSTRAINT managed_ingest_measurements_opaque_lineage_scope_key,
          DROP CONSTRAINT managed_ingest_measurements_scope_contract,
          DROP CONSTRAINT managed_ingest_measurements_scope_values,
          ADD CONSTRAINT managed_ingest_measurements_opaque_lineage_id_key
            UNIQUE (opaque_lineage_id, opaque_source_version_id),
          DROP COLUMN upgrade_request_id,
          DROP COLUMN parent_measurement_id,
          DROP COLUMN upgrade_version_id,
          DROP COLUMN measurement_scope,
          ALTER COLUMN version_id SET NOT NULL;
        """
    )
