"""Read pending quote references under the data plane's deployment scope."""

from uuid import UUID

from sqlalchemy import bindparam
from sqlalchemy import text
from sqlalchemy import Uuid
from sqlalchemy.engine import Connection

from rememberstack.model.client import PendingProcessingQuote

_PENDING_QUOTES = text(
    """
    SELECT m.version_id, m.pending_quote_id, m.pending_quote_digest,
           m.pending_quote_expires_at
    FROM managed_ingest_measurements m
    JOIN document_versions v USING (deployment_id, doc_id, version_id)
    JOIN documents d USING (deployment_id, doc_id)
    WHERE m.deployment_id = :deployment_id AND m.version_id IN :version_ids
      AND m.delivery_state = 'parked' AND m.decision_reason = 'quote_acceptance_required'
      AND m.pending_quote_expires_at > statement_timestamp()
      AND v.status NOT IN ('failed', 'deleted', 'ready') AND v.deleted_at IS NULL
      AND d.deleted_at IS NULL AND d.archived_at IS NULL
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))


def pending_processing_quotes_on(
    *, connection: Connection, deployment_id: UUID, version_ids: tuple[UUID, ...]
) -> dict[UUID, PendingProcessingQuote]:
    """Return only live parked references for the requested versions."""
    if not version_ids:
        return {}
    rows = connection.execute(
        _PENDING_QUOTES, {"deployment_id": deployment_id, "version_ids": version_ids}
    ).mappings()
    return {
        row["version_id"]: PendingProcessingQuote(
            quote_id=row["pending_quote_id"],
            quote_digest=row["pending_quote_digest"],
            expires_at=row["pending_quote_expires_at"],
        )
        for row in rows
    }
