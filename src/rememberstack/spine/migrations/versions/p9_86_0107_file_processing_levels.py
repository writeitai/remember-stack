"""D185: per-file processing levels and stable pinned corpus path.

Adds nullable ``document_versions.processing`` (``'files_only' | 'sources' | 'full'``)
plus nullable ``documents.corpus_pinned_path`` for preserving mounted paths of
``files_only`` documents across promotion and archive/unarchive.

D160 rolling-deploy compatibility:
- All columns are nullable with no default rewrite, so adding them takes only
  a brief metadata lock and previous-release workers continue inserting rows
  with ``processing = NULL`` and ``corpus_pinned_path = NULL``.
- No new tables are added to ``public``, keeping native storage capture intact.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "p9_86_0107"
down_revision: str | None = "p9_85_0106"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add document_versions.processing and documents.corpus_pinned_path."""
    op.execute(
        """
        ALTER TABLE document_versions
          ADD COLUMN processing text,
          ADD COLUMN storage_registration_id uuid;

        ALTER TABLE document_versions
          ADD CONSTRAINT document_versions_processing_values CHECK (
            processing IS NULL OR processing IN ('files_only', 'sources', 'full')
          ) NOT VALID;

        COMMENT ON COLUMN document_versions.processing IS
          'D185: per-version processing level (files_only, sources, or full). NULL for legacy versions predating D185.';

        ALTER TABLE documents
          ADD COLUMN corpus_pinned_path text;

        COMMENT ON COLUMN documents.corpus_pinned_path IS
          'D185: stable corpus folder path persisted when a document is first published without a converted reading (files_only), reused across promotion and archive/unarchive; NULL for documents first published with a converted reading.';
        """
    )


def downgrade() -> None:
    """Drop D185 columns; refuse if files_only rows exist."""
    op.execute(
        """
        LOCK TABLE document_versions IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
          IF EXISTS (
            SELECT 1 FROM document_versions
            WHERE processing = 'files_only'
          ) THEN
            RAISE EXCEPTION 'p9_86_0107 downgrade would discard files_only processing authority';
          END IF;
          IF EXISTS (
            SELECT 1 FROM document_versions
            WHERE processing = 'sources'
          ) AND EXISTS (
            SELECT 1 FROM deployment_processing_layers
            WHERE claims_enabled OR facts_enabled
          ) THEN
            RAISE EXCEPTION 'p9_86_0107 downgrade would discard sources processing consent on an enabled deployment';
          END IF;
        END $$;

        ALTER TABLE document_versions
          DROP CONSTRAINT document_versions_processing_values,
          DROP COLUMN storage_registration_id,
          DROP COLUMN processing;

        ALTER TABLE documents
          DROP COLUMN corpus_pinned_path;
        """
    )
