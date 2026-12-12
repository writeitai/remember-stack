"""The watch loop (lifecycle §2, D55): one recorded poll cycle per pass.

The efficiency ladder's cheapest exits live here: unchanged revision → no
fetch; a file being actively edited coalesces to one ingested version per
stability window (the debounce discipline); identical bytes are the
content-hash no-op downstream. A deletion observation archives the lineage
(``archived_by = source``, D159); the cycle finalizer runs its cascade, and the
file reappearing undoes it: identical bytes unarchive, changed bytes are a new
version.
"""

from collections.abc import Mapping
from datetime import datetime
from datetime import timedelta
from datetime import UTC
import logging
from typing import Final
from uuid import UUID

from pydantic import Field
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

from rememberstack.model import DocumentForgottenError
from rememberstack.model import DocumentUpload
from rememberstack.model import IngestedVersion
from rememberstack.model import ProcessingLane
from rememberstack.model import SourceItem
from rememberstack.model import SyncCycleSummary
from rememberstack.ports.connector import WatchedSourcePort
from rememberstack.spine.sync import SyncCatalog
from rememberstack.workers.e0 import UploadIngestor
from rememberstack.workers.reconcile import DocumentArchiver

_logger = logging.getLogger(__name__)

DEFAULT_VERSIONING_MODE_BY_KIND: Final = {
    # spike 6's starting heuristic: edit-in-place leans living;
    # replace-whole-file and rolling logs lean archival (snapshot)
    "watched_directory": "living",
    "google_drive": "living",
    "upload": "snapshot",
}


class SyncSettings(BaseSettings):
    """The watch loop's knobs (starting points, D22)."""

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_SYNC_")

    debounce_quiet_seconds: float = Field(default=120.0, ge=0.0)
    lane: ProcessingLane = ProcessingLane.STEADY


class SyncCycleRunner:
    """Run one recorded poll cycle for one source kind."""

    def __init__(
        self,
        *,
        catalog: SyncCatalog,
        ingestor: UploadIngestor,
        archiver: DocumentArchiver,
        settings: SyncSettings,
    ) -> None:
        """Bind the runner to the cycle catalog, ingest path, archive, settings."""
        self._catalog = catalog
        self._ingestor = ingestor
        self._archiver = archiver
        self._settings = settings

    def run_cycle(
        self, *, deployment_id: UUID, source_kind: str, source: WatchedSourcePort
    ) -> SyncCycleSummary:
        """One poll pass: observe, debounce, ingest, tombstone, record.

        ``deployment_id`` is the deployment's own identity (from its
        settings): ingest derives the forget source identity from it and
        names it in each ingested version, and unarchive's profile refresh
        derives identity-check slots from it. The cycle row always reaches ``completed_at`` — one bad item (or a
        failed poll) must not strand a cycle that already stamped versions,
        because an eternally open cycle can never pass reconciliation's
        finalization barrier. Lost items are counted on the row instead.
        """
        known = self._catalog.known_revisions(source_kind=source_kind)
        cycle_id = self._catalog.open_cycle(source_kind=source_kind)
        items: tuple[SourceItem, ...] = ()
        ingested: list[UUID] = []
        deletions: list[UUID] = []
        unchanged = 0
        debounced = 0
        failed = 0
        now = datetime.now(tz=UTC)
        quiet = timedelta(seconds=self._settings.debounce_quiet_seconds)
        versioning_mode = DEFAULT_VERSIONING_MODE_BY_KIND.get(source_kind, "snapshot")
        try:
            items = source.poll(known=known)
            for item in items:
                try:
                    outcome = self._observe_item(
                        deployment_id=deployment_id,
                        source_kind=source_kind,
                        cycle_id=cycle_id,
                        source=source,
                        item=item,
                        known=known,
                        now=now,
                        quiet=quiet,
                        versioning_mode=versioning_mode,
                    )
                except Exception as error:  # noqa: BLE001 — the pass must stay recorded
                    _logger.error(
                        "A synchronization item failed.",
                        extra={
                            "error_code": "sync_item_failed",
                            "exception_type": type(error).__name__,
                        },
                    )
                    failed += 1
                    continue
                kind, ref = outcome
                if kind == "ingested" and ref is not None:
                    ingested.append(ref)
                elif kind == "deleted" and ref is not None:
                    deletions.append(ref)
                elif kind == "unchanged":
                    unchanged += 1
                elif kind == "debounced":
                    debounced += 1
        finally:
            self._catalog.complete_cycle(
                cycle_id=cycle_id, observed=len(items), failed=failed
            )
        return SyncCycleSummary(
            cycle_id=cycle_id,
            observed=len(items),
            ingested=tuple(ingested),
            unchanged=unchanged,
            debounced=debounced,
            deletions_observed=tuple(deletions),
            failed=failed,
        )

    def _observe_item(
        self,
        *,
        deployment_id: UUID,
        source_kind: str,
        cycle_id: UUID,
        source: WatchedSourcePort,
        item: SourceItem,
        known: Mapping[str, str],
        now: datetime,
        quiet: timedelta,
        versioning_mode: str,
    ) -> tuple[str, UUID | None]:
        """Route one observed item down the efficiency ladder."""
        if item.deleted:
            lineage = self._catalog.observe_deletion(
                source_kind=source_kind, source_ref=item.source_ref, cycle_id=cycle_id
            )
            return ("deleted", lineage)
        if known.get(item.source_ref) == item.revision:
            return ("unchanged", None)  # revision no-op: no fetch, no bytes moved
        if now - item.modified_at < quiet:
            return ("debounced", None)  # actively edited: coalesce to a later cycle
        content = source.fetch(source_ref=item.source_ref)
        try:
            result = self._ingest_observed(
                deployment_id=deployment_id,
                source_kind=source_kind,
                cycle_id=cycle_id,
                item=item,
                content=content,
                versioning_mode=versioning_mode,
            )
        except DocumentForgottenError as error:
            # D159 §3.6: a forgotten file the source still has is skipped,
            # never re-added; only a deliberate request can bring it back.
            _logger.info(
                "sync.item_forgotten source_kind=%s forget_id=%s",
                source_kind,
                error.forget_id,
            )
            return ("forgotten", None)
        if result.created:
            return ("ingested", result.version_id)
        # The same bytes again: a file the source had deleted is back, which
        # undoes its source archive (never a caller's archive, D159 §2.3).
        self._archiver.unarchive_document(
            deployment_id=deployment_id, doc_id=result.doc_id, only_source=True
        )
        return ("unchanged", None)  # content-hash no-op (revision churn, same bytes)

    def _ingest_observed(
        self,
        *,
        deployment_id: UUID,
        source_kind: str,
        cycle_id: UUID,
        item: SourceItem,
        content: bytes,
        versioning_mode: str,
    ) -> IngestedVersion:
        """Ingest one fetched item as an observed version of its lineage."""
        return self._ingestor.ingest_observed(
            deployment_id=deployment_id,
            source_kind=source_kind,
            source_ref=item.source_ref,
            upload=DocumentUpload(
                filename=item.filename or item.source_ref,
                mime=item.mime,
                content=content,
                source_path=item.source_path,
            ),
            versioning_mode=versioning_mode,
            source_modified_at=item.modified_at,
            source_version_ref=item.revision,
            sync_cycle_id=cycle_id,
            lane=self._settings.lane,
        )
