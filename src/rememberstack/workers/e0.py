"""The E0 chain (D36): upload → ingest → convert → structure.

The upload connector performs ingest synchronously (bytes to the raw store,
rows + convert work atomically through the catalog); convert and structure are
queued stage handlers. Artifacts land ID-addressed in the artifacts store
(`<doc_id>/<content_hash>/<representation_id>/…`, D37/D65); Postgres carries
only the index.

The D79 structure stage parses canonical heading blocks, checks eligible
skeletons with a bounded judge, uses an anchor-only LLM fallback for deficient
trees, assigns title-only roles, and appends immutable generations. A document
still never fails structuring.
"""

from collections.abc import Collection
from collections.abc import Iterable
from datetime import datetime
from datetime import timezone
import hashlib
import json
import logging
import mmap
from pathlib import PurePosixPath
import re
import tempfile
from typing import Final
from typing import NoReturn
from typing import Protocol
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from pydantic import Field
from pydantic import ValidationError
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

from rememberstack.core import analyze_skeleton
from rememberstack.core import blockize
from rememberstack.core import BLOCKIZER_VERSION
from rememberstack.core import blocks_from_sidecar
from rememberstack.core import ConversionRouter
from rememberstack.core import Converter
from rememberstack.core import deterministic_section_role
from rememberstack.core import duplicate_section_key_warnings
from rememberstack.core import FileHintConverter
from rememberstack.core import LaneCheckpointConverter
from rememberstack.core import LaneUsageRecorder
from rememberstack.core import LONG_TITLE
from rememberstack.core import MAX_FALLBACK_DEPTH
from rememberstack.core import MIN_CHECK_SECTIONS
from rememberstack.core import PageCountingConverter
from rememberstack.core import parse_heading_skeleton
from rememberstack.core import resolve_fallback_skeleton
from rememberstack.core import SECTION_ROLES
from rememberstack.core import skeleton_hash
from rememberstack.core import SKELETON_PARSER_VERSION
from rememberstack.core import SKELETON_STATS_VERSION
from rememberstack.core import SkeletonAnalysis
from rememberstack.core import storage_class_for
from rememberstack.core import UrlConverter
from rememberstack.core import UrlPageCountingConverter
from rememberstack.core import VerifiedUrlConverter
from rememberstack.core import VerifiedUrlPageCounter
from rememberstack.core import with_content_hashes
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07C
from rememberstack.core.blockizer import LEGACY_LINE_GRID_VERSIONS
from rememberstack.core.content_detection import detect_content_mime
from rememberstack.core.content_detection import sniffed_text_mimes
from rememberstack.core.extraction_eligibility import block_eligibility
from rememberstack.core.extraction_eligibility import is_model_free
from rememberstack.core.extraction_eligibility import is_search_only_text
from rememberstack.core.extraction_eligibility import MixedEligibilityError
from rememberstack.core.file_card import CardConverter
from rememberstack.core.format_registry import detect_mime
from rememberstack.core.format_registry import exceeds_reading_limit
from rememberstack.core.format_registry import family_for_mime
from rememberstack.core.format_registry import FORMAT_MIMES
from rememberstack.core.managed_tokens import ENCODER_SHA256
from rememberstack.core.managed_tokens import NORMALIZER_VERSION
from rememberstack.core.managed_tokens import processed_input_tokens
from rememberstack.core.managed_tokens import TOKENIZER_VERSION
from rememberstack.core.metering import cost_class_for_route
from rememberstack.core.metering import DOC_SCAN_ALGORITHM_VERSION
from rememberstack.core.metering import DOC_TEXT_ALGORITHM_VERSION
from rememberstack.core.metering import FREE_ROUTES
from rememberstack.core.metering import IMAGE_ALGORITHM_VERSION
from rememberstack.core.metering import METERING_CLASSIFIER_VERSION
from rememberstack.core.metering import normalized_character_count
from rememberstack.core.metering import UnmeteredRouteError
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.core.storage_routing import storage_class_for_derived
from rememberstack.model import Block
from rememberstack.model import ClaimedWork
from rememberstack.model import ConversionError
from rememberstack.model import ConversionResult
from rememberstack.model import ConverterLaneError
from rememberstack.model import ConverterUsageEvent
from rememberstack.model import ConvertSource
from rememberstack.model import DerivationRange
from rememberstack.model import DocumentForgottenError
from rememberstack.model import DocumentUpload
from rememberstack.model import EnqueueWork
from rememberstack.model import FallbackStructureResponse
from rememberstack.model import FileHints
from rememberstack.model import ForgetNotCompleteError
from rememberstack.model import IngestedVersion
from rememberstack.model import IngestPrincipal
from rememberstack.model import IngestProcessingLevels
from rememberstack.model import ModelRequest
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import ObjectAlreadyExistsError
from rememberstack.model import ObjectKey
from rememberstack.model import OriginalNotWrittenError
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingLevel
from rememberstack.model import ProcessingLevelAdmissionMismatchError
from rememberstack.model import ProcessingLevelConflictError
from rememberstack.model import ProcessingLevelUnavailableError
from rememberstack.model import ProviderAccountingError
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.model import RawKeyDiscardedError
from rememberstack.model import RepresentationRecord
from rememberstack.model import RoleClassificationResponse
from rememberstack.model import SectionTreeRecord
from rememberstack.model import SkeletonCheckOutcome
from rememberstack.model import SkeletonCheckRecord
from rememberstack.model import SkeletonCheckResponse
from rememberstack.model import SnappedSection
from rememberstack.model import SourceLocator
from rememberstack.model import StorageOnlyAdmissionRequiredError
from rememberstack.model import StoredObjectRefusedError
from rememberstack.model import StructureRouteTag
from rememberstack.model import StructureSource
from rememberstack.model import UnroutableMimeError
from rememberstack.model import UploadRecord
from rememberstack.model.metering import CostClass
from rememberstack.model.metering import ManagedConversionEvidence
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedMeasurementDraft
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.metering import ManagedTokenOperands
from rememberstack.model.metering import MeterReceiptConflict
from rememberstack.model.occurrence_provenance import (
    parse_persisted_conversion_manifest,
)
from rememberstack.model.provider_cost import current_provider_dispatch
from rememberstack.model.provider_cost import ProviderDispatchDenied
from rememberstack.model.route_custody import issue_route_custody
from rememberstack.model.route_custody import VerifiedRead
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.object_store import ObjectStorePort
from rememberstack.ports.object_store import PresignedReadPort
from rememberstack.ports.object_store import StreamingReadPort
from rememberstack.spine.discards import UNKNOWN_CONTENT_HASH
from rememberstack.spine.document_catalog import DocumentCatalog
from rememberstack.spine.managed_metering import AcceptedTokenMeasurement
from rememberstack.spine.provider_cost import ManagedProviderDispatch
from rememberstack.workers.base import AdmissionPendingError
from rememberstack.workers.base import HandlerOutcome
from rememberstack.workers.base import NoRouteHandlerError
from rememberstack.workers.e0_summary import SectionSummarizer
from rememberstack.workers.e0_summary import SummarySettings
from rememberstack.workers.e1 import E1_CHUNK_VERSION

logger = logging.getLogger(__name__)

E0_CONVERT_VERSION: Final = "e0-convert-2026.08"
"""The convert sub-worker's component version (D12 idempotency key member)."""

E0_STRUCTURE_VERSION: Final = "e0-structure-2026.07h:d79-wave2"
"""The aggregate Wave-2 generation identity.

Maps old ``e0-structure-2026.07c:temp0-1`` (one-shot offsets/tree/roles/
summaries/placement) to the D79 split: deterministic/anchor skeleton, sanity
check, role pass, bottom-up summaries, and root-reduction placement.
The ``07h`` seed is input/seat identity only; provider output never mints.
It includes the fallback wire field ``subsections`` (internal ``children``),
D137 conversational section integrity and guidance prohibiting conversational
micro-turns as section anchors.
"""

E0_SKELETON_VERSION: Final = (
    f"e0-skeleton-2026.07a:d79:{SKELETON_PARSER_VERSION}"
    f":anchor-v3-depth{MAX_FALLBACK_DEPTH}"
)
"""Skeleton contract: canonical heading stack plus exact-anchor fallback."""

SKELETON_CHECK_PROMPT_CEILING: Final = 16_000
"""Hard total checker prompt ceiling, pinned by the checker version."""

E0_SKELETON_CHECK_VERSION: Final = (
    f"e0-skeleton-check-2026.07a:{SKELETON_STATS_VERSION}"
    f":sample-v2:enum-v1:ceiling{SKELETON_CHECK_PROMPT_CEILING}"
)
"""Checker prompt/sampling/schema generation. sample-v2: the greedy fit went
arithmetic (conservative digit/newline padding), so boundary selections can
differ from the per-trial re-render greedy it replaced."""

ROLE_PROMPT_CEILING: Final = 12_000
"""Hard total title-only role prompt ceiling, pinned by the role version."""

E0_ROLE_VERSION: Final = (
    f"e0-role-2026.07a:title-rules-v1:classifier-v1:ceiling{ROLE_PROMPT_CEILING}"
)
"""Deterministic normalized-title rules plus bounded title-only classifier."""

E0_RULE_ROLE_VERSION: Final = "e0-role-2026.09a:title-rules-v1:no-model"
"""Roles from the deterministic title rules alone, used when structuring a
representation without model calls (D138 §1)."""

UPLOAD_SOURCE_KIND: Final = "upload"
"""The one-shot upload connector's source kind (D55 lineage identity)."""

_TEXT_DOCUMENT_MIMES: Final = frozenset({FORMAT_MIMES["rtf"], FORMAT_MIMES["por"]})
"""Text-class bytes whose registry type keeps its own reader: RTF, and SPSS
Portable (a text encoding of a dataset)."""

_STORED_CHUNK_BYTES: Final = 1 << 20
"""Read size while a stored object is streamed for registration (D147)."""

_STORED_KEY: Final = re.compile(r"uploads/[A-Za-z0-9_-]{16,128}")
"""The namespace for objects clients upload directly (D147): opaque names,
disjoint from the engine's own keys (``<doc_id>/…``, ``forgotten/…``)."""


_STORED_REFUSALS: Final = (ValueError, DocumentForgottenError)
"""What refuses a stored object for good (size, content type,
metadata, a forgotten identity); anything else may succeed on retry."""

_REGISTRATION_ATTEMPTS: Final = 3
"""Registrations of one byte ingest: a retired content or a newly discarded key
each make the next one start over; both are races, so a few settle it."""


def _original_key(*, doc_id: UUID, content_hash: str, upload: DocumentUpload) -> str:
    """The key a byte ingest's original is written to unless it was discarded."""
    suffix = PurePosixPath(upload.filename).suffix
    return f"{doc_id}/{content_hash}/original{suffix}"


class IngestAdmission(Protocol):
    """The D159 forget records as ingest sees them: the guard and lineage IDs."""

    def guard_ingest(
        self,
        *,
        deployment_id: UUID,
        source_kind: str,
        source_ref: str,
        content_hash: str,
        allow_forgotten: bool = False,
    ) -> None:
        """Raise ``DocumentForgottenError`` when a forget record guards this content.

        With ``allow_forgotten``, raise ``ForgetNotCompleteError`` only while
        a matching record is still ``erasing``.
        """
        ...

    def lineage_doc_id(
        self, *, deployment_id: UUID, source_kind: str, source_ref: str
    ) -> UUID:
        """The lineage ID for an identity, fresh once lineages of it were forgotten."""
        ...


class UploadIngestor:
    """The upload connector's ingest: bytes to the raw store, rows + work to the spine.

    A one-shot upload has no connector-native identity, so its lineage IS its
    content: `source_ref = content_hash` and a content-derived `doc_id`, which
    makes re-ingesting identical bytes a deterministic no-op (D55) and lets
    the raw object be written before any row exists.
    """

    def __init__(
        self,
        *,
        catalog: DocumentCatalog,
        raw_store: ObjectStorePort,
        admission: IngestAdmission,
        meter_scope: ManagedMeterScope | None = None,
        routable_mimes: Collection[str],
        default_processing: ProcessingLevel | None = None,
    ) -> None:
        """Bind the connector to the catalog and the deployment's raw bucket.

        ``routable_mimes`` is required deployment configuration (D117).
        The catalog uses it with the canonical stored MIME to schedule or
        park conversion. Admission and managed metering retain their gates.
        """
        self._catalog = catalog
        self._raw_store = raw_store
        self._admission = admission
        self._meter_scope = meter_scope
        self._routable = frozenset(routable_mimes)
        self._default_processing: ProcessingLevel | None = default_processing

    def _effective_default_processing(self) -> ProcessingLevel | None:
        if (
            self._meter_scope is not None
            and self._meter_scope.default_processing is not None
        ):
            return self._meter_scope.default_processing
        return self._default_processing

    def _allow_storage_only(self) -> bool:
        if self._meter_scope is None:
            return True
        return self._meter_scope.allow_storage_only

    def processing_levels(self) -> IngestProcessingLevels:
        """Supported per-file processing levels and default for preflight (D185)."""
        return self._catalog.processing_levels(
            default_processing=self._effective_default_processing(),
            allow_files_only=self._allow_storage_only(),
        )

    def ingest(
        self,
        *,
        deployment_id: UUID,
        upload: DocumentUpload,
        ingested_by: IngestPrincipal | None = None,
        lane: ProcessingLane = ProcessingLane.STEADY,
        storage_only_admitted: bool = False,
        storage_registration_id: UUID | None = None,
    ) -> IngestedVersion:
        """Ingest one uploaded file and enqueue its convert work.

        ``ingested_by`` attributes a NEW version to a typed principal. It is
        creation-scoped: an identical-bytes re-ingest is the D55 no-op and
        never rewrites the original attribution.
        """
        if (
            upload.version_key is not None
            or upload.effective_from is not None
            or upload.effective_until is not None
        ):
            # D140: a one-shot upload's lineage is its bytes; a version key or
            # a period only means something on a lineage that has versions
            raise ValueError(
                "version_key and effective periods require source_kind/source_ref"
            )
        content_hash = hashlib.sha256(upload.content).hexdigest()
        self._guard_ingest(
            deployment_id=deployment_id,
            source_kind=UPLOAD_SOURCE_KIND,
            source_ref=content_hash,
            content_hash=content_hash,
            allow_forgotten=upload.allow_forgotten,
        )
        upload = self._detect_upload(upload=upload)
        doc_id = self._admission.lineage_doc_id(
            deployment_id=deployment_id,
            source_kind=UPLOAD_SOURCE_KIND,
            source_ref=content_hash,
        )
        self._check_tags(doc_id=doc_id, upload=upload)
        return self._store_and_register(
            deployment_id=deployment_id,
            record=UploadRecord(
                doc_id=doc_id,
                source_kind=UPLOAD_SOURCE_KIND,
                source_ref=content_hash,
                source_uri=None,
                title=upload.title or PurePosixPath(upload.filename).stem,
                content_hash=content_hash,
                mime=upload.mime,
                byte_size=len(upload.content),
                raw_uri=_original_key(
                    doc_id=doc_id, content_hash=content_hash, upload=upload
                ),
                ingested_by=ingested_by,
                file_name=upload.filename,
                declared_title=upload.title,
                source_path=upload.source_path,
                tags=upload.tags,
                allow_forgotten=upload.allow_forgotten,
                processing=upload.processing,
                storage_registration_id=storage_registration_id,
            ),
            lane=lane,
            upload=upload,
            storage_only_admitted=storage_only_admitted,
        )

    def ingest_stored(
        self,
        *,
        deployment_id: UUID,
        key: ObjectKey,
        size: int,
        mime: str,
        filename: str,
        title: str | None = None,
        source_path: str | None = None,
        ingested_by: IngestPrincipal | None = None,
        lane: ProcessingLane = ProcessingLane.STEADY,
        allow_forgotten: bool = False,
        processing: ProcessingLevel | None = None,
        storage_only_admitted: bool = False,
        storage_registration_id: UUID | None = None,
    ) -> IngestedVersion:
        """Ingest one file a client already wrote to the raw store (D147).

        For direct, multipart uploads by pre-signed URL: the engine streams
        the object once from ``key`` to hash it, then classifies the type on
        a memory map of a temporary file, so the object is never held in
        memory whole. Admission, MIME validation, versioning and
        deduplication are exactly those of :meth:`ingest` for the same
        bytes. **The raw object stays at ``key``**: the engine neither copies
        nor moves it, and records ``key`` as the version's raw object. If the
        deployment already holds identical bytes under another key, that
        version answers, keeps its own raw object, and the registration
        commits a D165 discard item that deletes the object at ``key`` (only
        the kept object is ever purged by a forget). A repeated registration
        of the same key changes nothing. Callers never delete registered
        objects; a forget removes them. Nothing here deletes: once the
        registration commits, its receipt is the answer.

        A refusal (declared size, content type, a forgotten document's bytes
        (:class:`DocumentForgottenError`), invalid metadata, a key discarded
        earlier) raises :class:`StoredObjectRefusedError` carrying the
        original refusal, after committing a discard item for the object
        unless a content keeps ``key`` (``raw_object_deleted`` says which).
        If that item cannot be committed, the database failure is raised
        instead, and repeating the call repeats the refusal. Storage or
        database failures while streaming, classifying or registering leave
        the key intact for retry. :meth:`discard_unregistered` removes an
        abandoned upload.

        ``key`` must be ``uploads/<id>`` with an opaque ``id`` of 16–128
        characters from ``[A-Za-z0-9_-]``: a forget purges a version's raw
        key in every store, so a key outside this namespace could name
        another object, and file names would enter the forget record. ``size``
        must match the stored object. The uploader chooses the storage class.

        A metered deployment measures the version in the convert stage, as
        for every other entry point; registration itself sends nothing.

        ``allow_forgotten`` adds back a forgotten document's bytes for this
        call only (D159 §3.6). While the matching forget is still erasing it
        raises :class:`ForgetNotCompleteError` with its forget ID, after
        committing a discard item for the staged object unless a content
        keeps ``key``. Upload again to retry after erasure.
        """
        if _STORED_KEY.fullmatch(key.root) is None:
            raise ValueError(
                "a stored object's key must be uploads/<16-128 of [A-Za-z0-9_-]>"
            )
        if not isinstance(self._raw_store, StreamingReadPort):
            raise TypeError("registration needs a raw store that streams")
        digest = hashlib.sha256()
        spool = tempfile.TemporaryFile()
        try:
            received = 0
            # Storage failures while streaming are not refusals: they raise
            # unchanged and delete nothing, so a retry can succeed.
            chunks = self._raw_store.iter_bytes(key=key, chunk_size=_STORED_CHUNK_BYTES)
            try:
                for chunk in chunks:
                    digest.update(chunk)
                    spool.write(chunk)
                    received += len(chunk)
            except BaseException:
                # Close a partially consumed stream while we can handle close errors.
                try:
                    close = getattr(chunks, "close", None)
                    if close is not None:
                        close()
                except Exception as error:  # noqa: BLE001 — preserve the primary failure
                    logger.error(
                        "Staged upload stream close failed.",
                        extra={
                            "error_code": "stored_upload_stream_close_failed",
                            "exception_type": type(error).__name__,
                        },
                    )
                raise
            content_hash = digest.hexdigest()
            try:
                if received != size:
                    raise ValueError(
                        f"stored object is {received} bytes, not the declared {size}"
                    )
                self._guard_ingest(
                    deployment_id=deployment_id,
                    source_kind=UPLOAD_SOURCE_KIND,
                    source_ref=content_hash,
                    content_hash=content_hash,
                    allow_forgotten=allow_forgotten,
                )
                spool.flush()
                if received == 0:
                    detected = self._detected_mime(
                        content=b"", filename=filename, mime=mime
                    )
                else:
                    with mmap.mmap(
                        spool.fileno(), 0, access=mmap.ACCESS_READ
                    ) as mapped:
                        detected = self._detected_mime(
                            content=mapped, filename=filename, mime=mime
                        )
            except _STORED_REFUSALS as refusal:
                raise self._refused(
                    deployment_id=deployment_id,
                    key=key,
                    content_hash=content_hash,
                    refusal=refusal,
                ) from refusal
            except ForgetNotCompleteError:
                self._catalog.record_discard(
                    deployment_id=deployment_id, key=key.root, content_hash=content_hash
                )
                raise
        except BaseException:
            try:
                spool.close()
            except Exception as error:  # noqa: BLE001 — preserve the primary failure
                logger.error(
                    "Staged upload spool close failed.",
                    extra={
                        "error_code": "stored_upload_spool_close_failed",
                        "exception_type": type(error).__name__,
                    },
                )
            raise
        else:
            spool.close()
        doc_id = self._admission.lineage_doc_id(
            deployment_id=deployment_id,
            source_kind=UPLOAD_SOURCE_KIND,
            source_ref=content_hash,
        )
        routable = self._routable
        if exceeds_reading_limit(mime=detected, byte_size=received):
            routable = routable | {detected}
        try:
            record = UploadRecord(
                doc_id=doc_id,
                source_kind=UPLOAD_SOURCE_KIND,
                source_ref=content_hash,
                source_uri=None,
                title=title or PurePosixPath(filename).stem,
                content_hash=content_hash,
                mime=detected,
                byte_size=received,
                raw_uri=key.root,
                ingested_by=ingested_by,
                file_name=filename,
                declared_title=title,
                source_path=source_path,
                allow_forgotten=allow_forgotten,
                processing=processing,
                storage_registration_id=storage_registration_id,
            )
        except ValueError as refusal:
            # Invalid metadata: refused before registration.
            raise self._refused(
                deployment_id=deployment_id,
                key=key,
                content_hash=content_hash,
                refusal=refusal,
            ) from refusal
        try:
            return self._catalog.record_upload(
                deployment_id=deployment_id,
                record=record,
                convert_component_version=E0_CONVERT_VERSION,
                lane=lane,
                metered=self._meter_scope is not None,
                routable_mimes=routable,
                default_processing=self._effective_default_processing(),
                allow_storage_only=self._allow_storage_only(),
                storage_only_admitted=storage_only_admitted,
                meter_identity_key=(
                    self._meter_scope.identity_key
                    if self._meter_scope is not None
                    else None
                ),
            )
        except RawKeyDiscardedError as refusal:
            # A discarded key is never kept; registration committed a new
            # discard item for the object before raising.
            raise StoredObjectRefusedError(
                refusal=refusal, raw_object_deleted=True
            ) from refusal
        except (
            DocumentForgottenError,
            ProcessingLevelConflictError,
            ProcessingLevelUnavailableError,
            StorageOnlyAdmissionRequiredError,
            ProcessingLevelAdmissionMismatchError,
        ) as refusal:
            # Registration committed the discard item unless a content keeps
            # the key.
            raise StoredObjectRefusedError(
                refusal=refusal,
                raw_object_deleted=not self._catalog.raw_object_registered(
                    key=key.root
                ),
            ) from refusal

    def _refused(
        self,
        *,
        deployment_id: UUID,
        key: ObjectKey,
        content_hash: str,
        refusal: Exception,
    ) -> StoredObjectRefusedError:
        """Commit a discard item for a refused object unless a content keeps it."""
        recorded = self._catalog.record_discard(
            deployment_id=deployment_id, key=key.root, content_hash=content_hash
        )
        return StoredObjectRefusedError(refusal=refusal, raw_object_deleted=recorded)

    def discard_unregistered(self, *, deployment_id: UUID, key: ObjectKey) -> bool:
        """Discard a directly uploaded object that no content keeps (D147, D165).

        For objects that never became a version: an upload whose registration
        was never completed or retried, swept after it is abandoned, since
        unregistered bytes would escape a forget. Returns ``False`` and
        keeps the object when a content keeps ``key`` as its raw object;
        otherwise commits a discard item, which the work ledger completes
        however long the store is unavailable, and returns ``True``. The
        key is never registered afterwards: :meth:`ingest_stored` of it is
        refused. Discard and registration of one key need no serialization.
        ``key`` must be in the ``uploads/`` namespace.
        """
        if _STORED_KEY.fullmatch(key.root) is None:
            raise ValueError(
                "a stored object's key must be uploads/<16-128 of [A-Za-z0-9_-]>"
            )
        return self._catalog.record_discard(
            deployment_id=deployment_id, key=key.root, content_hash=UNKNOWN_CONTENT_HASH
        )

    def ingest_observed(
        self,
        *,
        deployment_id: UUID,
        source_kind: str,
        source_ref: str,
        upload: DocumentUpload,
        versioning_mode: str,
        source_modified_at: datetime | None,
        source_version_ref: str | None,
        sync_cycle_id: UUID | None,
        ingested_by: IngestPrincipal | None = None,
        lane: ProcessingLane = ProcessingLane.STEADY,
        storage_only_admitted: bool = False,
        storage_registration_id: UUID | None = None,
    ) -> IngestedVersion:
        """Ingest one WATCHED observation of a lineage (D55).

        Identity is connector-native (source_kind, source_ref) — bytes
        cannot identify a lineage (they change; that is the premise). A
        changed file becomes a new VERSION of its lineage; identical bytes
        are the content-hash no-op. The upload's D140 ``version_key`` and
        effective period, when given, are applied by the catalog in the same
        transaction.
        """
        content_hash = hashlib.sha256(upload.content).hexdigest()
        self._guard_ingest(
            deployment_id=deployment_id,
            source_kind=source_kind,
            source_ref=source_ref,
            content_hash=content_hash,
            allow_forgotten=upload.allow_forgotten,
        )
        upload = self._detect_upload(upload=upload)
        doc_id = self._admission.lineage_doc_id(
            deployment_id=deployment_id, source_kind=source_kind, source_ref=source_ref
        )
        self._check_tags(doc_id=doc_id, upload=upload)
        record = UploadRecord(
            doc_id=doc_id,
            source_kind=source_kind,
            source_ref=source_ref,
            source_uri=source_ref,
            title=upload.title or PurePosixPath(upload.filename).stem,
            content_hash=content_hash,
            mime=upload.mime,
            byte_size=len(upload.content),
            raw_uri=_original_key(
                doc_id=doc_id, content_hash=content_hash, upload=upload
            ),
            versioning_mode=versioning_mode,
            source_modified_at=source_modified_at,
            source_version_ref=source_version_ref,
            sync_cycle_id=sync_cycle_id,
            ingested_by=ingested_by,
            file_name=upload.filename,
            declared_title=upload.title,
            source_path=upload.source_path,
            version_key=upload.version_key,
            effective_from=upload.effective_from,
            effective_until=upload.effective_until,
            tags=upload.tags,
            allow_forgotten=upload.allow_forgotten,
            processing=upload.processing,
            storage_registration_id=storage_registration_id,
        )
        return self._store_and_register(
            deployment_id=deployment_id,
            record=record,
            lane=lane,
            upload=upload,
            storage_only_admitted=storage_only_admitted,
        )

    def _store_and_register(
        self,
        *,
        deployment_id: UUID,
        record: UploadRecord,
        lane: ProcessingLane,
        upload: DocumentUpload,
        storage_only_admitted: bool = False,
    ) -> IngestedVersion:
        """Write the original only if needed, then register it (D165 §6.2).

        No object is written when the content already keeps one: an unchanged
        re-ingest touches no store. Otherwise the original goes to its key,
        created conditionally, so a retry after a failure before the commit
        reuses the same object, or to a fresh key when that one was discarded
        (a discarded key is never kept). The
        catalog decides the rest in one transaction, including the discard
        item of a redundant or refused object; nothing here deletes.
        Registration starts over when a forget retired the content after the
        lookup (the original must be written) or when the key was discarded
        meanwhile (a fresh key is used).
        """
        default_processing = self._effective_default_processing()
        allow_storage_only = self._allow_storage_only()
        metered = self._meter_scope is not None
        self._catalog.check_registration(
            record=record,
            metered=metered,
            default_processing=default_processing,
            allow_storage_only=allow_storage_only,
            storage_only_admitted=storage_only_admitted,
        )
        base = record.raw_uri
        for _ in range(_REGISTRATION_ATTEMPTS):
            kept = self._catalog.raw_object_key(content_hash=record.content_hash)
            key = (
                base
                if kept is not None
                else self._undiscarded_key(deployment_id=deployment_id, record=record)
            )
            if kept is None:
                try:
                    self._raw_store.write_bytes(
                        key=ObjectKey(key),
                        content=upload.content,
                        # D51: media a harness reads stays hot; text originals
                        # kept only for audit go cold — routed at the write
                        storage_class=storage_class_for(mime=upload.mime),
                    )
                except ObjectAlreadyExistsError:
                    pass  # an earlier attempt stored these bytes at this key
            try:
                return self._catalog.record_upload(
                    deployment_id=deployment_id,
                    record=record.model_copy(update={"raw_uri": key}),
                    convert_component_version=E0_CONVERT_VERSION,
                    lane=lane,
                    metered=metered,
                    routable_mimes=self._routable_for(upload=upload),
                    original_written=kept is None,
                    default_processing=default_processing,
                    allow_storage_only=allow_storage_only,
                    storage_only_admitted=storage_only_admitted,
                    meter_identity_key=(
                        self._meter_scope.identity_key
                        if self._meter_scope is not None
                        else None
                    ),
                )
            except (OriginalNotWrittenError, RawKeyDiscardedError):
                continue
        raise RuntimeError("the original's registration did not settle; retry")

    def _undiscarded_key(self, *, deployment_id: UUID, record: UploadRecord) -> str:
        """The original's key, or a fresh one when that key was discarded (§6.3)."""
        if not self._catalog.discarded_keys(
            deployment_id=deployment_id, keys=(record.raw_uri,)
        ):
            return record.raw_uri
        owner, content_hash, name = record.raw_uri.split("/")
        # Under the lineage's prefix, so the lineage's forget sweeps it.
        return f"{owner}/{content_hash}/{uuid4().hex}/{name}"

    def _check_tags(self, *, doc_id: UUID, upload: DocumentUpload) -> None:
        """D156: refuse unknown tags or a tag limit before bytes or rows are stored.

        The write transaction checks both again. If a tag is deleted or the
        limit is reached in between, that refusal records no row except a
        D165 discard item for the written original; a later ingest of the
        same bytes writes a fresh key, because a discarded key is never kept.
        """
        if upload.tags:
            self._catalog.check_tags(doc_id=doc_id, tags=upload.tags)

    def _detect_upload(self, *, upload: DocumentUpload) -> DocumentUpload:
        """Use byte classes first and registry hints within compatible families."""
        detected = self._detected_mime(
            content=upload.content, filename=upload.filename, mime=upload.mime
        )
        return upload.model_copy(update={"mime": detected})

    def _detected_mime(
        self, *, content: bytes | mmap.mmap, filename: str, mime: str
    ) -> str:
        """The MIME E0 stores: byte classes first, registry hints within families."""
        detected = detect_content_mime(content=content, declared_mime=mime)
        if detected == "application/octet-stream":
            sniffed = sniffed_text_mimes(content=content)
            if sniffed:
                # Text that is not UTF-8 (UTF-16 delimited, 8-bit email): the
                # name, then the declaration, may pick one of its families;
                # otherwise it stays unread, never a binary family.
                for hint in (
                    detect_mime(
                        file_name=filename,
                        declared_mime="",
                        content=b"\x00",
                        routed_mimes=self._routable,
                    ),
                    detect_mime(
                        file_name="",
                        declared_mime=mime,
                        content=b"\x00",
                        routed_mimes=self._routable,
                    ),
                ):
                    if hint in sniffed:
                        return hint
                return detected
        if detected in {"text/plain", "text/markdown", "application/octet-stream"}:
            routed = detect_mime(
                file_name=filename,
                declared_mime=mime,
                content=content,
                routed_mimes=self._routable,
            )
            family = family_for_mime(mime=routed).name
            if detected.startswith("text/") and (
                family
                in {
                    "markdown",
                    "text",
                    "other_text",
                    "log",
                    "code",
                    "config",
                    "delimited",
                    "email",
                    "notebook",
                    "html",
                }
                or routed in _TEXT_DOCUMENT_MIMES
            ):
                detected = routed
            elif detected == "application/octet-stream" and family in {
                "archive",
                "dataset",
                "ebook",
                "binary",
            }:
                detected = routed
        return detected

    def _routable_for(self, *, upload: DocumentUpload) -> frozenset[str]:
        """The deployment's routable MIMEs; an oversized file is always routable.

        A file over its family's reading limit is converted into a card
        (D138 §3) whether or not its own MIME has a route, so it never parks.
        """
        if exceeds_reading_limit(mime=upload.mime, byte_size=len(upload.content)):
            return self._routable | {upload.mime}
        return self._routable

    def _guard_ingest(
        self,
        *,
        deployment_id: UUID,
        source_kind: str,
        source_ref: str,
        content_hash: str,
        allow_forgotten: bool,
    ) -> None:
        """Refuse forgotten content before writing its bytes (D159 §3.6).

        Checked again at registration under the lineage row lock, where an
        ``allow_forgotten`` re-add releases what it matched.
        """
        self._admission.guard_ingest(
            deployment_id=deployment_id,
            source_kind=source_kind,
            source_ref=source_ref,
            content_hash=content_hash,
            allow_forgotten=allow_forgotten,
        )


class ConvertHandler:
    """The convert stage (D38/D57): raw bytes → document.md + blocks + manifest.

    One representation per run: converter output and the deterministic block
    sequence are written ID-addressed to the artifacts store, then recorded as
    an immutable `document_representations` row (D65). Chains structure.
    """

    def __init__(
        self,
        *,
        catalog: DocumentCatalog,
        raw_store: ObjectStorePort,
        artifact_store: ObjectStorePort,
        router: ConversionRouter,
        deployment_id: UUID,
        meter_scope: ManagedMeterScope | None = None,
    ) -> None:
        """Bind the handler to its catalog, both stores, and the route table.

        ``meter_scope`` makes this a metered deployment: each new version is
        measured here and waits for the control plane's approval before any
        work that calls a model provider. ``deployment_id`` is the identity
        those measurements report (D182: the rows no longer carry it).
        """
        self._deployment_id = deployment_id
        self._catalog = catalog
        self._raw_store = raw_store
        self._artifact_store = artifact_store
        self._router = router
        self._meter_scope = meter_scope

    @property
    def _token_profile(self) -> ManagedPdfMeterProfile | None:
        return (
            self._meter_scope.pdf_token_profile
            if self._meter_scope is not None
            else None
        )

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Convert one document version and record its representation.

        Replay before regenerate (D65/D7): a representation this toolchain
        already produced for the version is re-chained as-is — the converter
        is never re-called on a retried or replayed attempt.

        Managed work parks for admission before OCR or structure. D123 adds
        an exact local count or a PDF ceiling, then proves the complete count
        of the converted input. A card reads nothing and has no processing
        measurement.
        """
        source = self._catalog.convert_source(
            version_id=_payload_uuid(work=work, field="version_id")
        )
        if source.processing == "files_only":
            raise NonRetryableHandlerError("files_only_version_cannot_convert")
        oversized = source.byte_size is not None and exceeds_reading_limit(
            mime=source.mime, byte_size=source.byte_size
        )
        try:
            converter = self._converter_for(source=source)
        except UnroutableMimeError as err:
            if source.mime == "application/pdf" and oversized:
                self._fail_oversized_pdf(source=source)
            # Configuration can differ from the ingestor or resume command.
            # This runs before reading bytes or making a provider call, so the
            # runner may park and return the unused attempt (D117).
            raise NoRouteHandlerError(str(err), mime=source.mime) from err
        if (
            source.mime == "application/pdf"
            and oversized
            and not self._reads_by_url(converter)
        ):
            # The reading limit guards this process, which would read the PDF;
            # a route that fetches it by URL is not bound by it (D147).
            self._fail_oversized_pdf(source=source)
        # A route's provider ceiling (the PDF route's, the image route's)
        # fails the version before measurement, download or any provider call.
        provider_limit = getattr(converter, "provider_limit_bytes", None)
        if (
            source.byte_size is not None
            and isinstance(provider_limit, int)
            and source.byte_size > provider_limit
        ):
            error = (
                f"PDF exceeds the pre-OCR provider limit of {provider_limit} bytes"
                if source.mime == "application/pdf"
                else f"{source.mime} exceeds the {converter.name} provider limit "
                f"of {provider_limit} bytes"
            )
            self._catalog.mark_version_failed(version_id=source.version_id, error=error)
            raise NonRetryableHandlerError(error)
        if (
            self._token_profile is not None
            and isinstance(converter, VerifiedUrlConverter)
            and not (self._reads_by_url(converter) and source.byte_size is not None)
        ):
            # D170: such a route's paid requests are custodied only by URL;
            # its bytes path would run them with no committed slot.
            error = "d123_verified_route_requires_url_reading"
            self._catalog.mark_version_failed(version_id=source.version_id, error=error)
            raise NonRetryableHandlerError(error)
        cost_class = self._admission(work=work, source=source, converter=converter)
        token_approval = (
            self._catalog.accepted_token_measurement(version_id=source.version_id)
            if self._meter_scope is not None
            and converter.name not in FREE_ROUTES
            and cost_class is None
            else None
        )
        # A pre-upgrade attempt may have committed conversion before handoff.
        # Admission parking can refund the attempt, so replay by toolchain.
        existing = self._catalog.existing_representation(
            version_id=source.version_id,
            route=converter.name,
            converter_version=converter.version,
            blockizer_version=BLOCKIZER_VERSION,
            compatible_blockizer_versions=LEGACY_LINE_GRID_VERSIONS
            if BLOCKIZER_VERSION == BLOCKIZER_VERSION_07C
            else (),
        )
        try:
            if token_approval is not None and (
                existing is None or token_approval.cost_scoped
            ):
                self._require_v4_approval(
                    source=source, converter=converter, approval=token_approval
                )
            elif (
                token_approval is None
                and self._token_profile is not None
                and cost_class is None
            ):
                if converter.name not in FREE_ROUTES:
                    raise ConversionError("d123_legacy_admission_requires_drain")
                if (
                    self._catalog.measurement_state(version_id=source.version_id)
                    is not None
                ):
                    raise ConversionError(
                        "d123_paid_measurement_cannot_dispatch_as_card"
                    )
        except ConversionError as err:
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=str(err)
            )
            raise NonRetryableHandlerError(str(err)) from err
        if existing is not None:
            if token_approval is not None and not self._catalog.has_v4_conversion(
                measurement=token_approval.measurement, version_id=source.version_id
            ):
                error = "d123_prior_conversion_unmeasured"
                self._catalog.mark_version_failed(
                    version_id=source.version_id, error=error
                )
                raise NonRetryableHandlerError(error)
            if cost_class == "doc-text":
                if self._token_profile is not None:
                    error = "d123_prior_conversion_unmeasured"
                    self._catalog.mark_version_failed(
                        version_id=source.version_id, error=error
                    )
                    raise NonRetryableHandlerError(error)
                # A reading made before its measurement was recorded.
                markdown = self._artifact_store.read_bytes(
                    key=ObjectKey(
                        f"{source.doc_id}/{source.content_hash}/{existing}/document.md"
                    )
                ).decode("utf-8")
                self._measure_text(
                    work=work, source=source, converter=converter, markdown=markdown
                )
            return self._structure_follow_up(
                work=work, version_id=source.version_id, representation_id=existing
            )
        lane_meter = _ConvertLaneMeter(meter=meter, converter_name=converter.name)
        hints = FileHints(file_name=source.file_name, source_path=source.source_path)
        # D138/D147: an oversized file's card is metadata only, so its bytes
        # are never read, whatever the store.
        unread = (
            isinstance(converter, CardConverter)
            and source.byte_size is not None
            and exceeds_reading_limit(mime=source.mime, byte_size=source.byte_size)
        )
        by_url = (
            not unread
            and self._reads_by_url(converter)
            and source.byte_size is not None
        )
        uses_lane_checkpoints = (
            not by_url and not unread and isinstance(converter, LaneCheckpointConverter)
        )
        metering_evidence = None
        verified_read: VerifiedRead | None = None
        try:
            if unread:
                assert isinstance(converter, CardConverter)
                assert source.byte_size is not None
                result = converter.convert_unread(
                    size=source.byte_size, mime=source.mime, hints=hints
                )
            elif by_url and self._token_profile is not None:
                # D170: the route reads the object itself and proves which
                # object it read. Its paid requests run against slots
                # committed here first.
                assert isinstance(converter, VerifiedUrlConverter)
                assert isinstance(self._raw_store, PresignedReadPort)
                assert source.byte_size is not None
                specs = converter.provider_calls(mime=source.mime)
                paid_scan = (
                    token_approval is not None
                    and token_approval.measurement.cost_class == "doc-scan"
                )
                if paid_scan and len(specs) != 1:
                    # The managed PDF profile admits exactly one OCR request.
                    raise ConversionError("d123_pdf_requires_one_ocr_request")
                if not paid_scan and specs:
                    raise ConversionError("d123_unadmitted_provider_calls")
                url = self._raw_store.presign_get(
                    key=ObjectKey(source.raw_uri), ttl_s=converter.url_ttl_s
                )
                custody = issue_route_custody(specs=specs)
                verified = converter.convert_verified(
                    url=url,
                    size=source.byte_size,
                    sha256=source.content_hash,
                    mime=source.mime,
                    hints=hints,
                    custody=custody,
                )
                if custody is not None and custody.reported_unused():
                    # A reading came back, yet its paid request was "never
                    # sent": it ran outside custody. Never seal that as zero.
                    raise ConversionError("d123_paid_request_reported_unused")
                result = verified.result
                verified_read = verified.read
            elif by_url:
                # D147: the route reads the object itself; the bytes never
                # pass through this worker.
                assert isinstance(converter, UrlConverter)
                assert isinstance(self._raw_store, PresignedReadPort)
                assert source.byte_size is not None
                result = converter.convert_from_url(
                    url=self._raw_store.presign_get(
                        key=ObjectKey(source.raw_uri), ttl_s=converter.url_ttl_s
                    ),
                    size=source.byte_size,
                    mime=source.mime,
                    hints=hints,
                )
            else:
                content = (
                    self._verified_source_bytes(source=source)
                    if token_approval is not None
                    or (cost_class == "doc-text" and self._token_profile is not None)
                    else self._raw_store.read_bytes(key=ObjectKey(source.raw_uri))
                )
                if (
                    token_approval is not None
                    and token_approval.measurement.cost_class == "doc-scan"
                ):
                    if not isinstance(converter, PageCountingConverter) or (
                        converter.count_pages(content=content)
                        != token_approval.measurement.source_quantity
                    ):
                        raise ConversionError("d123_accepted_pdf_page_count_changed")
                    # Check the dispatch clock again after local input inspection.
                    if token_approval.authorization.dispatch_expires_at <= datetime.now(
                        timezone.utc
                    ):
                        raise ConversionError("d123_dispatch_authorization_expired")
                result = _convert_with_lane_checkpoints(
                    converter=converter,
                    content=content,
                    mime=source.mime,
                    hints=hints,
                    checkpoint_store=self._artifact_store,
                    checkpoint_prefix=(
                        f"{source.doc_id}/{source.content_hash}/conversion-checkpoints"
                    ),
                    record_usage=lane_meter,
                )
            if not uses_lane_checkpoints:
                for event in result.usage_events:
                    # billed before coherence: the spend is real even if the
                    # envelope is later rejected, so it enters the ledger first
                    meter.record(
                        call_key=f"convert:{event.call_key}",
                        tier=converter.name,
                        usage=event.usage,
                    )
            if verified_read is not None:
                # After the spend is recorded: it is real even for a wrong object.
                verified_read.require(
                    byte_size=source.byte_size, sha256=source.content_hash
                )
            _require_coherent_envelope(result=result)
            if token_approval is not None:
                metering_evidence = _v4_conversion_evidence(
                    measurement=token_approval.measurement, result=result
                )
                if (
                    token_approval.measurement.cost_class == "doc-text"
                    and token_approval.authorization.dispatch_expires_at
                    <= datetime.now(timezone.utc)
                ):
                    raise ConversionError("d123_dispatch_authorization_expired")
            elif cost_class == "doc-text" and self._token_profile is not None:
                _require_v4_text(result=result)
                self._measure_text(
                    work=work,
                    source=source,
                    converter=converter,
                    markdown=result.document_md,
                )
        except ConverterLaneError as err:
            if not uses_lane_checkpoints:
                _record_lane_usage(
                    meter=meter, converter_name=converter.name, error=err
                )
            if err.retryable:
                raise
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=str(err)
            )
            raise NonRetryableHandlerError(str(err)) from err
        except ValidationError as err:
            # a converter that cannot build its own envelope models is a
            # deterministic converter bug, exactly like an incoherent envelope
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=f"invalid envelope: {err}"
            )
            raise NonRetryableHandlerError(str(err)) from err
        except ConversionError as err:
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=str(err)
            )
            raise NonRetryableHandlerError(str(err)) from err
        blocks = blockize(document_md=result.document_md)
        try:
            # D133 §4.5: eligibility may change only at block boundaries
            block_eligibility(blocks=blocks, ranges=result.manifest.derivation_ranges)
        except MixedEligibilityError as err:
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=f"invalid envelope: {err}"
            )
            raise NonRetryableHandlerError(str(err)) from err

        representation_id = uuid4()
        base = f"{source.doc_id}/{source.content_hash}/{representation_id}"
        markdown_bytes = result.document_md.encode("utf-8")
        markdown_hash = hashlib.sha256(markdown_bytes).hexdigest()
        blocks_bytes = _json_bytes(
            payload={
                "blockizer_version": BLOCKIZER_VERSION,
                "block_count": len(blocks),
                "markdown_chars": len(result.document_md),
                "blocks": [
                    block.model_dump(mode="json", exclude_none=True) for block in blocks
                ],
            }
        )
        source_map_bytes: bytes | None = None
        if result.source_map is not None:
            source_map_bytes = _json_bytes(
                payload={
                    "entries": [
                        entry.model_dump(mode="json", exclude_none=True)
                        for entry in result.source_map
                    ]
                }
            )
        asset_payloads: dict[str, bytes] = {}
        asset_inventory: list[dict[str, object]] = []
        for asset in result.derived_assets:
            asset_uri = f"{base}/media/{asset.name}"
            asset_payloads[asset_uri] = asset.content
            asset_inventory.append(
                {
                    "name": asset.name,
                    "kind": asset.kind,
                    "media_type": asset.media_type,
                    "description": asset.description,
                    "uri": asset_uri,
                    "sha256": hashlib.sha256(asset.content).hexdigest(),
                    "locators": [
                        locator.model_dump(mode="json", exclude_none=True)
                        for locator in asset.locators
                    ],
                }
            )
        manifest_bytes = _json_bytes(
            payload={
                "route": converter.name,
                "converter": {"name": converter.name, "version": converter.version},
                "blockizer_version": BLOCKIZER_VERSION,
                "components": [
                    component.model_dump(mode="json")
                    for component in result.manifest.components
                ],
                "coverage": result.manifest.coverage.model_dump(mode="json"),
                "derivation_ranges": [
                    labeled.model_dump(mode="json", exclude_none=True)
                    for labeled in result.manifest.derivation_ranges
                ],
                "tracks": [
                    track.model_dump(mode="json", exclude_none=True)
                    for track in result.manifest.tracks
                ],
                "page_dimensions": [
                    dims.model_dump(mode="json", exclude_none=True)
                    for dims in result.manifest.page_dimensions
                ],
                "markdown_sha256": markdown_hash,
                "source_map": None
                if source_map_bytes is None or result.source_map is None
                else {
                    "uri": f"{base}/source_map.json",
                    "sha256": hashlib.sha256(source_map_bytes).hexdigest(),
                    "entry_count": len(result.source_map),
                },
                "derived_assets": asset_inventory,
                "warnings": list(result.warnings),
            }
        )
        meta_bytes = _json_bytes(
            payload={
                "doc_id": str(source.doc_id),
                "version_id": str(source.version_id),
                "representation_id": str(representation_id),
                "content_hash": source.content_hash,
                "mime": source.mime,
                "title": source.title,
                "route": converter.name,
            }
        )
        artifacts = {
            f"{base}/document.md": markdown_bytes,
            f"{base}/blocks.json": blocks_bytes,
            f"{base}/conversion.json": manifest_bytes,
            f"{base}/meta.json": meta_bytes,
            **asset_payloads,
        }
        if source_map_bytes is not None:
            artifacts[f"{base}/source_map.json"] = source_map_bytes
        for uri, payload_bytes in artifacts.items():
            self._artifact_store.write_bytes(
                key=ObjectKey(uri),
                content=payload_bytes,
                storage_class=storage_class_for_derived(),
            )

        record = RepresentationRecord(
            representation_id=representation_id,
            version_id=source.version_id,
            route=converter.name,
            converter_name=converter.name,
            converter_version=converter.version,
            blockizer_version=BLOCKIZER_VERSION,
            markdown_uri=f"{base}/document.md",
            blocks_uri=f"{base}/blocks.json",
            conversion_uri=f"{base}/conversion.json",
            meta_uri=f"{base}/meta.json",
            markdown_hash=markdown_hash,
            manifest_hash=hashlib.sha256(manifest_bytes).hexdigest(),
        )
        try:
            self._catalog.record_representation(
                record=record,
                metadata=result.metadata,
                metering_evidence=metering_evidence,
            )
        except MeterReceiptConflict as error:
            reason = "d123_conflicting_conversion_proof"
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=reason
            )
            raise NonRetryableHandlerError(reason) from error
        if cost_class == "doc-text":
            self._measure_text(
                work=work,
                source=source,
                converter=converter,
                markdown=result.document_md,
            )
        return self._structure_follow_up(
            work=work, version_id=source.version_id, representation_id=representation_id
        )

    def _admission(
        self, *, work: ClaimedWork, source: ConvertSource, converter: Converter
    ) -> CostClass | None:
        """Gate a metered conversion; return ``doc-text`` when it must be measured.

        Returns None when nothing is metered here: no meter, a free card, or
        an approved measurement. A recorded but unapproved measurement parks
        the work again. A PDF (its pages) and an image (one unit) are
        measured now, before any provider call, and park. A reading route
        converts first and is measured after.
        """
        if self._meter_scope is None or converter.name in FREE_ROUTES:
            return None
        try:
            cost_class = cost_class_for_route(route=converter.name)
        except UnmeteredRouteError as err:
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=str(err)
            )
            raise NonRetryableHandlerError(str(err)) from err
        state = self._catalog.measurement_state(version_id=source.version_id)
        if state == "accepted":
            return None
        if state is not None:
            raise AdmissionPendingError(f"measurement {state}")
        if cost_class == "doc-text":
            return cost_class
        if cost_class == "image":
            if self._token_profile is not None:
                error = "d123_image_processing_unavailable"
                self._catalog.mark_version_failed(
                    version_id=source.version_id, error=error
                )
                raise NonRetryableHandlerError(error)
            self._record_measurement(
                work=work,
                source=source,
                cost_class=cost_class,
                native_quantity=1,
                algorithm_version=IMAGE_ALGORITHM_VERSION,
            )
            raise AdmissionPendingError("measured one image before provider calls")
        by_url = self._reads_by_url(converter) and source.byte_size is not None
        profile = self._token_profile
        token_operands = None
        try:
            if profile is not None and (
                source.byte_size is None or source.byte_size > profile.max_source_bytes
            ):
                raise ConversionError("d123_pdf_source_byte_limit")
            if (
                by_url
                and profile is not None
                and isinstance(converter, VerifiedUrlPageCounter)
            ):
                # D170: count by URL and prove the counted object is this version.
                assert isinstance(converter, VerifiedUrlConverter)
                assert isinstance(self._raw_store, PresignedReadPort)
                assert source.byte_size is not None
                counted = converter.count_pages_verified(
                    url=self._raw_store.presign_get(
                        key=ObjectKey(source.raw_uri), ttl_s=converter.url_ttl_s
                    ),
                    size=source.byte_size,
                    sha256=source.content_hash,
                )
                counted.read.require(
                    byte_size=source.byte_size, sha256=source.content_hash
                )
                pages = counted.pages
            elif (
                by_url
                and profile is None
                and isinstance(converter, UrlPageCountingConverter)
            ):
                assert isinstance(converter, UrlConverter)
                assert isinstance(self._raw_store, PresignedReadPort)
                assert source.byte_size is not None
                pages = converter.count_pages_from_url(
                    url=self._raw_store.presign_get(
                        key=ObjectKey(source.raw_uri), ttl_s=converter.url_ttl_s
                    ),
                    size=source.byte_size,
                )
            elif not by_url and isinstance(converter, PageCountingConverter):
                content = (
                    self._verified_source_bytes(source=source)
                    if profile is not None
                    else self._raw_store.read_bytes(key=ObjectKey(source.raw_uri))
                )
                pages = converter.count_pages(content=content)
            else:
                error = f"route {converter.name!r} cannot count pages before OCR"
                self._catalog.mark_version_failed(
                    version_id=source.version_id, error=error
                )
                raise NonRetryableHandlerError(error)
            if profile is not None:
                if not 1 <= pages <= profile.max_pages:
                    raise ConversionError("d123_pdf_page_limit")
                token_operands = ManagedTokenOperands(
                    converter_version=converter.version,
                    tokenizer_version=TOKENIZER_VERSION,
                    normalizer_version=NORMALIZER_VERSION,
                    encoder_sha256=ENCODER_SHA256,
                    source_unit="page",
                    source_quantity=pages,
                    max_tokens=pages * profile.max_tokens_per_page,
                )
        except ConversionError as err:
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=str(err)
            )
            raise NonRetryableHandlerError(str(err)) from err
        self._record_measurement(
            work=work,
            source=source,
            cost_class=cost_class,
            native_quantity=pages,
            algorithm_version=DOC_SCAN_ALGORITHM_VERSION,
            token_operands=token_operands,
        )
        raise AdmissionPendingError("measured pages before OCR")

    def _measure_text(
        self,
        *,
        work: ClaimedWork,
        source: ConvertSource,
        converter: Converter,
        markdown: str,
    ) -> NoReturn:
        """Measure the whole local reading before release to any paid stage."""
        token_operands = None
        if self._token_profile is not None:
            token_operands = ManagedTokenOperands(
                converter_version=converter.version,
                tokenizer_version=TOKENIZER_VERSION,
                normalizer_version=NORMALIZER_VERSION,
                encoder_sha256=ENCODER_SHA256,
                measured_tokens=_d123_count(sections=(markdown,)),
            )
        self._record_measurement(
            work=work,
            source=source,
            cost_class="doc-text",
            native_quantity=0
            if token_operands is not None
            else normalized_character_count(text=markdown),
            algorithm_version=DOC_TEXT_ALGORITHM_VERSION,
            token_operands=token_operands,
        )
        raise AdmissionPendingError("measured local text before paid stages")

    def _record_measurement(
        self,
        *,
        work: ClaimedWork,
        source: ConvertSource,
        cost_class: CostClass,
        native_quantity: int,
        algorithm_version: str,
        token_operands: ManagedTokenOperands | None = None,
    ) -> None:
        """Record the version's one content-free measurement."""
        scope = self._meter_scope
        assert scope is not None
        try:
            processing_profile_id = self._processing_profile_id(
                cost_class=cost_class,
                converter_version=token_operands.converter_version
                if token_operands is not None
                else None,
                processing=source.processing,
            )
        except ProcessingLevelUnavailableError as err:
            self._catalog.mark_version_failed(
                version_id=source.version_id, error=str(err)
            )
            raise NonRetryableHandlerError(str(err)) from err
        self._catalog.record_measurement(
            draft=ManagedMeasurementDraft(
                measurement_id=uuid4(),
                ingest_attempt_id=f"convert:{work.processing_id}:{work.attempt}",
                org_id=scope.org_id,
                project_id=scope.project_id,
                format_family=family_for_mime(mime=source.mime).name,
                cost_class=cost_class,
                native_quantity=native_quantity,
                canonical_source_bytes=source.byte_size or 0,
                classifier_version=(
                    "route-cost-class-d123-v1"
                    if token_operands is not None
                    else METERING_CLASSIFIER_VERSION
                ),
                measurement_algorithm_version=(
                    "d123-canonical-tokens-v1"
                    if token_operands is not None
                    else algorithm_version
                ),
                processing_profile_id=processing_profile_id,
                measured_at=datetime.now(timezone.utc),
                identity_key=scope.identity_key,
                provider_cost_tariffs=scope.provider_cost_tariffs
                if token_operands is not None
                else None,
                provider_dispatch_profile=scope.provider_dispatch_profile
                if token_operands is not None
                else None,
                token_operands=token_operands,
            ),
            deployment_id=self._deployment_id,
            doc_id=source.doc_id,
            version_id=source.version_id,
            convert_component_version=work.component_version,
            lane=(work.lane or ProcessingLane.STEADY).value,
        )

    def _processing_profile_id(
        self,
        *,
        cost_class: CostClass,
        converter_version: str | None,
        include_supplier_tariffs: bool = True,
        measured_layer_profile: str | None = None,
        processing: ProcessingLevel | None = None,
    ) -> str:
        """Bind v4 dispatch to the same converter, layers and finite PDF profile."""
        layer_profile = measured_layer_profile or self._catalog.processing_profile_id(
            cost_class=cost_class, processing=processing
        )
        if converter_version is None:
            return layer_profile
        profile = self._token_profile if cost_class == "doc-scan" else None
        pins = {
            "converter_version": converter_version,
            "encoder_sha256": ENCODER_SHA256,
            "normalizer_version": NORMALIZER_VERSION,
            "pdf_limits": profile.model_dump(mode="json")
            if profile is not None
            else None,
            "tokenizer_version": TOKENIZER_VERSION,
        }
        scope = self._meter_scope
        if (
            include_supplier_tariffs
            and scope is not None
            and scope.provider_cost_tariffs is not None
        ):
            pins["supplier_tariff_digests"] = sorted(
                tariff.digest for tariff in scope.provider_cost_tariffs
            )
            pins["provider_dispatch_profile"] = scope.provider_dispatch_profile
        digest = hashlib.sha256(
            json.dumps(
                pins, ensure_ascii=True, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()
        # Keep the existing layer suffix so terminal readiness certifies those same layers.
        return f"d123-{digest}:{layer_profile}"

    def _require_v4_approval(
        self,
        *,
        source: ConvertSource,
        converter: Converter,
        approval: AcceptedTokenMeasurement,
    ) -> None:
        """Refuse changed pins, scope or an expired quote before conversion."""
        measurement = approval.measurement
        authorization = approval.authorization
        layer_profile = measurement.processing_profile_id.rpartition(":")[2]
        scope = self._meter_scope
        profile = self._token_profile
        assert scope is not None
        if source.processing == "files_only":
            raise ConversionError("d185_files_only_cannot_dispatch")
        if (
            source.processing == "sources"
            and layer_profile != f"{measurement.cost_class}-sources-v1"
        ) or (
            source.processing == "full"
            and layer_profile != f"{measurement.cost_class}-standard-v1"
        ):
            raise ConversionError("d185_processing_level_profile_mismatch")
        if (
            profile is None
            or measurement.org_id != scope.org_id
            or measurement.project_id != scope.project_id
            or measurement.deployment_id != self._deployment_id
            or measurement.canonical_source_bytes != source.byte_size
            or measurement.converter_version != converter.version
            or measurement.tokenizer_version != TOKENIZER_VERSION
            or measurement.normalizer_version != NORMALIZER_VERSION
            or measurement.encoder_sha256 != ENCODER_SHA256
            or measurement.cost_class != cost_class_for_route(route=converter.name)
            or not layer_profile.startswith(f"{measurement.cost_class}-")
            or measurement.processing_profile_id
            != self._processing_profile_id(
                cost_class=measurement.cost_class,
                converter_version=converter.version,
                include_supplier_tariffs=approval.cost_scoped,
                measured_layer_profile=layer_profile,
            )
            or authorization.measurement_digest
            != v4_receipt_digest(receipt=measurement)
        ):
            raise ConversionError("d123_dispatch_measurement_mismatch")
        if measurement.source_quantity is not None and (
            measurement.canonical_source_bytes > profile.max_source_bytes
            or measurement.source_quantity > profile.max_pages
            or measurement.max_tokens
            != measurement.source_quantity * profile.max_tokens_per_page
        ):
            raise ConversionError("d123_dispatch_pdf_limit_mismatch")
        if authorization.dispatch_expires_at <= datetime.now(timezone.utc):
            raise ConversionError("d123_dispatch_authorization_expired")
        if approval.cost_scoped:
            dispatch = current_provider_dispatch()
            if not isinstance(dispatch, ManagedProviderDispatch):
                raise ProviderDispatchDenied(
                    "managed conversion lacks worker dispatch custody"
                )
            if (
                dispatch.authorization != authorization
                or dispatch.measurement_id != measurement.measurement_id
            ):
                # A recovered convert can claim a measured version just before
                # approval arrives. Refund the stale attempt before paid work.
                raise AdmissionPendingError(
                    "managed conversion approval moved during claim"
                )

    def _verified_source_bytes(self, *, source: ConvertSource) -> bytes:
        """Bind local inspection and dispatch to the immutable source version."""
        key = ObjectKey(source.raw_uri)
        if source.byte_size is None:
            raise ConversionError("d123_canonical_source_size_missing")
        if isinstance(self._raw_store, StreamingReadPort):
            chunks = self._raw_store.iter_bytes(key=key, chunk_size=_STORED_CHUNK_BYTES)
            collected = bytearray()
            try:
                for chunk in chunks:
                    if len(collected) + len(chunk) > source.byte_size:
                        raise ConversionError("d123_canonical_source_changed")
                    collected.extend(chunk)
            finally:
                close = getattr(chunks, "close", None)
                if close is not None:
                    close()
            content = bytes(collected)
        else:
            content = self._raw_store.read_bytes(key=key)
        if (
            source.byte_size != len(content)
            or source.content_hash != hashlib.sha256(content).hexdigest()
        ):
            raise ConversionError("d123_canonical_source_changed")
        return content

    def _converter_for(self, *, source: ConvertSource) -> Converter:
        """The routed converter, or a card for an oversized non-PDF file.

        D138 §3: an oversized file is carded, and the card states the limit it
        exceeded, because converting it would read it into this process. A
        route that fetches its input by URL from a presigning store reads
        nothing here, so an oversized file goes to that route (D147).
        """
        if self._token_profile is not None and source.mime.startswith(
            ("image/", "audio/", "video/")
        ):
            # v4 meters no image or media processing: card it. A verified
            # by-URL card route keeps the bytes out of this process (D170);
            # a legacy version with no recorded size cannot be read by URL.
            try:
                routed = self._router.converter_for(mime=source.mime)
            except UnroutableMimeError:
                return CardConverter()
            if (
                source.byte_size is not None
                and self._reads_by_url(routed)
                and routed.name in FREE_ROUTES
            ):
                return routed
            return CardConverter()
        if (
            source.mime != "application/pdf"
            and source.byte_size is not None
            and exceeds_reading_limit(mime=source.mime, byte_size=source.byte_size)
        ):
            try:
                routed = self._router.converter_for(mime=source.mime)
            except UnroutableMimeError:
                return CardConverter()
            return routed if self._reads_by_url(routed) else CardConverter()
        return self._router.converter_for(mime=source.mime)

    def _reads_by_url(self, converter: Converter) -> bool:
        """Whether this route would fetch its input by URL instead of bytes.

        Under a PDF token profile only a route that proves which object it
        read and carries provider-cost custody qualifies (D170); every other
        route is read and verified locally.
        """
        if not isinstance(self._raw_store, PresignedReadPort):
            return False
        if self._token_profile is not None:
            return isinstance(converter, VerifiedUrlConverter)
        return isinstance(converter, UrlConverter)

    def _fail_oversized_pdf(self, *, source: ConvertSource) -> NoReturn:
        """Refuse a PDF this process would have to read beyond its limit."""
        limit = family_for_mime(mime=source.mime).reading_limit_bytes
        error = f"PDF exceeds the pre-OCR reading limit of {limit} bytes"
        self._catalog.mark_version_failed(version_id=source.version_id, error=error)
        raise NonRetryableHandlerError(error)

    def finalize_terminal_failure(self, *, work: ClaimedWork, error: str) -> None:
        """A convert whose retries exhausted must not leave the version in-flight."""
        self._catalog.mark_version_failed(
            version_id=_payload_uuid(work=work, field="version_id"),
            error=f"convert terminated: {error}",
        )

    def _structure_follow_up(
        self, *, work: ClaimedWork, version_id: UUID, representation_id: UUID
    ) -> HandlerOutcome:
        """Chain the structure stage for one (version, representation)."""
        return HandlerOutcome(
            follow_up=(
                EnqueueWork(
                    target_kind=work.target_kind,
                    target_id=work.target_id,
                    stage=PipelineStage.STRUCTURE,
                    component_version=E0_STRUCTURE_VERSION,
                    content_hash=work.content_hash,
                    lane=work.lane,
                    payload={
                        "version_id": str(version_id),
                        "representation_id": str(representation_id),
                    },
                ),
            )
        )


class StructurerSettings(BaseSettings):
    """The D79 fallback structure-proposal seat and deterministic gate knobs.

    ``REMEMBERSTACK_STRUCTURER_*`` is retained for deployment compatibility
    but now names only the anchor-proposal fallback. ``min_blocks_for_llm`` is
    accepted as a deprecated compatibility value; parser/check routing never
    reads it. Gate metrics come from the same computation persisted as D79
    stats. These operational starting points are not stat-to-verdict rules.
    """

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_STRUCTURER_")

    model: str = Field(default="openai/gpt-6-luna")
    min_blocks_for_llm: int = Field(default=8, ge=1)
    max_prompt_chars: int = Field(default=200_000, ge=1_000)
    min_heading_density_per_10k: float = Field(default=0.25, ge=0)
    max_oversized_leaf_ratio: float = Field(default=0.75, ge=0, le=1)


class SkeletonCheckSettings(BaseSettings):
    """The independent D79 skeleton-check seat."""

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_SKELETON_CHECK_")

    model: str = Field(default="openai/gpt-6-luna")


class RoleSettings(BaseSettings):
    """The narrow bounded title-only role classifier seat."""

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_ROLE_")

    model: str = Field(default="openai/gpt-6-luna")


_FALLBACK_PROMPT: Final = """You propose section starts for a document whose \
markdown headings were insufficient. Return a hierarchical tree of anchors.

Each node has exactly:
- anchor: an EXACT non-empty substring contained wholly in one rendered block
- occurrence_index: zero-based occurrence of that exact substring inside the \
enclosing parent's block range
- subsections: nested nodes using the same shape

Never return character offsets, block ordinals, roles, summaries, or placement.
Individual conversational turns, rhetorical questions, and brief remarks must \
not form section headings. Section anchors must represent substantive topic \
shifts, meeting agenda items, or document sections.
If no reliable internal sections exist, return an empty sections list.

Document title: {title}
Source kind: {source_kind}
Rendered blocks ({included} included, {omitted} omitted):
{blocks}"""

_CHECK_INSTRUCTION: Final = """Judge whether this document SECTION SKELETON \
is structurally coherent. You see statistics and heading lines only, never \
section body text. Return exactly one primary verdict:
coherent | incoherent_repeated_boilerplate | \
incoherent_heading_sequence | incoherent_junk_titles | \
incoherent_over_fragmented.
Do not propose structure and do not add a reason or confidence."""

_CHECK_PROMPT_TEMPLATE: Final = """{instruction}
Document title: {title}
Source kind: {source_kind}
Stats:
{stats}
Section lines: {included} included, {omitted} omitted
{lines}"""

_ROLE_INSTRUCTION: Final = """Assign one section role from this closed set:
{roles}
Use only the provided title. Return assignments keyed by the exact node_path.
Do not summarize or inspect body content."""

_CHECK_PROMPT_HASH: Final = hashlib.sha256(
    _CHECK_PROMPT_TEMPLATE.format(
        instruction=_CHECK_INSTRUCTION,
        title="{capped_document_title}",
        source_kind="{capped_source_kind}",
        stats="{canonical_stats_json}",
        included="{included_count}",
        omitted="{omitted_count}",
        lines="{ordered_sampled_lines}",
    ).encode("utf-8")
).hexdigest()
_CHECK_SCHEMA_HASH: Final = hashlib.sha256(
    json.dumps(
        SkeletonCheckResponse.model_json_schema(), separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
).hexdigest()


class StructureHandler:
    """D79 parse → stats/gates → check/fallback → roles → immutable generation."""

    def __init__(
        self,
        *,
        catalog: DocumentCatalog,
        artifact_store: ObjectStorePort,
        model_provider: ModelProviderPort | None = None,
        settings: StructurerSettings | None = None,
        check_settings: SkeletonCheckSettings | None = None,
        role_settings: RoleSettings | None = None,
        summary_settings: SummarySettings | None = None,
    ) -> None:
        """Bind the handler to all four independently versioned seats."""
        self._catalog = catalog
        self._artifact_store = artifact_store
        self._model_provider = model_provider
        self._settings = settings or StructurerSettings()
        self._check_settings = check_settings or SkeletonCheckSettings()
        self._role_settings = role_settings or RoleSettings()
        self._summarizer = SectionSummarizer(
            catalog=catalog,
            artifact_store=artifact_store,
            model_provider=model_provider,
            settings=summary_settings,
        )

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Run the acyclic D79 state machine and flip currency once."""
        source = self._catalog.structure_source(
            representation_id=_payload_uuid(work=work, field="representation_id")
        )
        blocks_doc = json.loads(
            self._artifact_store.read_bytes(key=ObjectKey(source.blocks_uri))
        )
        markdown = self._artifact_store.read_bytes(
            key=ObjectKey(source.markdown_uri)
        ).decode("utf-8")
        blocks = blocks_from_sidecar(blocks_doc=blocks_doc, document_md=markdown)
        ranges = self._derivation_ranges(source=source)
        if not blocks or is_model_free(ranges=ranges):
            return self._structure_without_models(
                work=work,
                source=source,
                blocks=blocks,
                markdown=markdown,
                flat=is_search_only_text(ranges=ranges),
            )
        configured_check_version = _skeleton_check_version(
            settings=self._check_settings
        )
        configured_role_version = _role_version(settings=self._role_settings)
        configured_skeleton_version = _skeleton_version(settings=self._settings)
        current = self._catalog.current_section_tree(
            representation_id=source.representation_id
        )
        replay_summary = None
        if (
            current is not None
            and current.skeleton_version == configured_skeleton_version
            and current.skeleton_check_version == configured_check_version
            and current.roles_version == configured_role_version
        ):
            # A summary-seat/prompt swap copies the immutable selected
            # skeleton + role fields byte-for-byte. Parser/check/role calls
            # are skipped; only the new summary/placement generations run.
            if (
                current.summary_version == self._summarizer.version
                and current.placement_version == self._summarizer.placement_version
                and current.placement_path is not None
                and all(section.summary is not None for section in current.sections)
            ):
                selected = current.sections
                replay_summary = current
            else:
                selected = tuple(
                    section.model_copy(update={"summary": None})
                    for section in current.sections
                )
            route = current.route_tag
            selection_analysis = analyze_skeleton(
                sections=selected, blocks=blocks, markdown_chars=len(markdown)
            )
            selection_candidate_hash = current.candidate_skeleton_hash
            selecting_check_id = current.selecting_check_id
            check_version = current.skeleton_check_version
            producer_family = current.skeleton_producer_family
        else:
            parsed = parse_heading_skeleton(
                blocks=blocks,
                title=source.title,
                markdown_chars=blocks_doc["markdown_chars"],
            )
            parsed_analysis = analyze_skeleton(
                sections=parsed, blocks=blocks, markdown_chars=len(markdown)
            )
            parsed_hash = skeleton_hash(sections=parsed)

            selected = parsed
            selection_analysis = parsed_analysis
            selection_candidate_hash = parsed_hash
            selecting_check_id = None
            check_version = None
            producer_family = "N/A"

            if (
                parsed_analysis.heading_density
                < self._settings.min_heading_density_per_10k
            ):
                (
                    route,
                    selected,
                    selection_analysis,
                    selection_candidate_hash,
                    selecting_check_id,
                    producer_family,
                ) = self._fallback_with_terminal(
                    source=source,
                    work=work,
                    blocks=blocks,
                    markdown=markdown,
                    meter=meter,
                    parsed_root=parsed[0],
                    kept_route=StructureRouteTag.FALLBACK_DENSITY,
                )
                check_version = configured_check_version
            elif (
                parsed_analysis.oversized_leaf_ratio
                > self._settings.max_oversized_leaf_ratio
            ):
                (
                    route,
                    selected,
                    selection_analysis,
                    selection_candidate_hash,
                    selecting_check_id,
                    producer_family,
                ) = self._fallback_with_terminal(
                    source=source,
                    work=work,
                    blocks=blocks,
                    markdown=markdown,
                    meter=meter,
                    parsed_root=parsed[0],
                    kept_route=StructureRouteTag.FALLBACK_LEAF,
                )
                check_version = configured_check_version
            else:
                initial_outcome, initial_check_id = self._check(
                    source=source,
                    work=work,
                    sections=parsed,
                    analysis=parsed_analysis,
                    meter=meter,
                    terminal=False,
                )
                selecting_check_id = initial_check_id
                check_version = configured_check_version
                if _is_incoherent(outcome=initial_outcome):
                    self._persist_generation(
                        source=source,
                        sections=parsed,
                        blocks=blocks,
                        markdown=markdown,
                        route=StructureRouteTag.PARSER_DEMOTED_CHECK,
                        analysis=parsed_analysis,
                        candidate_skeleton_hash=parsed_hash,
                        selecting_check_id=initial_check_id,
                        check_version=configured_check_version,
                        roles_version=None,
                        summary_version=None,
                        placement_version=None,
                        placement_path=None,
                        summary_cache_keys={},
                        producer_family="N/A",
                        make_current=False,
                    )
                    (
                        route,
                        selected,
                        selection_analysis,
                        selection_candidate_hash,
                        selecting_check_id,
                        producer_family,
                    ) = self._fallback_with_terminal(
                        source=source,
                        work=work,
                        blocks=blocks,
                        markdown=markdown,
                        meter=meter,
                        parsed_root=parsed[0],
                        kept_route=StructureRouteTag.FALLBACK_AFTER_CHECK,
                    )
                else:
                    route = StructureRouteTag.PARSER

            if (
                current is not None
                and current.route_tag == route
                and current.skeleton_version == configured_skeleton_version
                and current.skeleton_hash == skeleton_hash(sections=selected)
                and current.roles_version == configured_role_version
                and current.summary_version == self._summarizer.version
                and current.placement_version == self._summarizer.placement_version
                and current.placement_path is not None
                and all(section.summary is not None for section in current.sections)
            ):
                # A checker-only bump already appended its check record. If it
                # kept the route and selected tree, the complete current seats
                # remain authoritative: no roles/summaries or pointer write.
                return _chunk_outcome(work=work, source=source)

            selected = self._assign_roles(sections=selected, meter=meter)

        if replay_summary is not None:
            replay_placement = replay_summary.placement_path
            if replay_placement is None:
                raise AssertionError(
                    "a complete summary generation must carry root placement"
                )
            summary_result = self._summarizer.replay(
                source=source,
                sections=selected,
                placement_path=replay_placement,
                blocks=blocks,
                markdown=markdown,
            )
        else:
            summary_result = self._summarizer.summarize(
                source=source,
                sections=selected,
                blocks=blocks,
                markdown=markdown,
                meter=meter,
            )
        self._persist_generation(
            source=source,
            sections=summary_result.sections,
            blocks=blocks,
            markdown=markdown,
            route=route,
            analysis=selection_analysis,
            candidate_skeleton_hash=selection_candidate_hash,
            selecting_check_id=selecting_check_id,
            check_version=check_version,
            roles_version=configured_role_version,
            summary_version=summary_result.summary_version,
            placement_version=summary_result.placement_version,
            placement_path=summary_result.placement_path,
            summary_cache_keys=summary_result.cache_keys,
            producer_family=producer_family,
            make_current=True,
        )
        return _chunk_outcome(work=work, source=source)

    def _derivation_ranges(
        self, *, source: StructureSource
    ) -> tuple[DerivationRange, ...]:
        """The converter's labelled ranges; a legacy row without a manifest has none."""
        if source.conversion_uri is None:
            return ()
        return parse_persisted_conversion_manifest(
            payload=self._artifact_store.read_bytes(
                key=ObjectKey(source.conversion_uri)
            ),
            uri=source.conversion_uri,
        ).derivation_ranges

    def _structure_without_models(
        self,
        *,
        work: ClaimedWork,
        source: StructureSource,
        blocks: tuple[Block, ...],
        markdown: str,
        flat: bool,
    ) -> HandlerOutcome:
        """D138 §1: search-only text, profiles, cards and empty readings make
        no model calls.

        The parsed heading skeleton is kept as is (no check, no fallback),
        roles come from the deterministic title rules alone, and no summary
        or placement is written — the generation's summary slots stay null.
        Search-only text (``flat``) keeps only the root section: in code,
        configuration and logs a ``#`` line is a comment, not a heading.
        """
        parsed = parse_heading_skeleton(
            blocks=blocks, title=source.title, markdown_chars=len(markdown)
        )
        if flat:
            parsed = parsed[:1]
        sections = tuple(
            section.model_copy(
                update={
                    "role": (
                        deterministic_section_role(
                            normalized_title=section.normalized_title
                        )
                        if section.node_path != "0"
                        else None
                    )
                    or "body",
                    "summary": None,
                }
            )
            for section in parsed
        )
        self._persist_generation(
            source=source,
            sections=sections,
            blocks=blocks,
            markdown=markdown,
            route=StructureRouteTag.PARSER,
            analysis=analyze_skeleton(
                sections=parsed, blocks=blocks, markdown_chars=len(markdown)
            ),
            candidate_skeleton_hash=skeleton_hash(sections=parsed),
            selecting_check_id=None,
            check_version=None,
            roles_version=E0_RULE_ROLE_VERSION,
            summary_version=None,
            placement_version=None,
            placement_path=None,
            summary_cache_keys={},
            producer_family="N/A",
            make_current=True,
        )
        return _chunk_outcome(work=work, source=source)

    def _fallback_with_terminal(
        self,
        *,
        source: StructureSource,
        work: ClaimedWork,
        blocks: tuple[Block, ...],
        markdown: str,
        meter: CostMeterPort,
        parsed_root: SnappedSection,
        kept_route: StructureRouteTag,
    ) -> tuple[
        StructureRouteTag, tuple[SnappedSection, ...], SkeletonAnalysis, str, UUID, str
    ]:
        """Every fallback tree faces the terminal judge (§4.1 state machine).

        The plausible-wrong-tree failure mode does not care which gate demoted
        the document, so density/leaf demotions get the same terminal check as
        incoherent-verdict demotions. Terminal incoherence degrades to the
        synthetic root — honest no-structure over a plausible-wrong tree; the
        check-record chain preserves which gate started the demotion. The
        returned analysis/candidate hash always describe the SELECTED tree —
        generation rows describe what is persisted, check records describe the
        candidates they judged.
        """
        fallback, producer_family = self._fallback(
            source=source, blocks=blocks, markdown=markdown, meter=meter
        )
        fallback_analysis = analyze_skeleton(
            sections=fallback, blocks=blocks, markdown_chars=len(markdown)
        )
        terminal_outcome, terminal_check_id = self._check(
            source=source,
            work=work,
            sections=fallback,
            analysis=fallback_analysis,
            meter=meter,
            terminal=True,
        )
        if _is_incoherent(outcome=terminal_outcome):
            synthetic = (parsed_root,)
            return (
                StructureRouteTag.SYNTHETIC_AFTER_CHECK,
                synthetic,
                analyze_skeleton(
                    sections=synthetic, blocks=blocks, markdown_chars=len(markdown)
                ),
                skeleton_hash(sections=synthetic),
                terminal_check_id,
                "N/A",
            )
        return (
            kept_route,
            fallback,
            fallback_analysis,
            skeleton_hash(sections=fallback),
            terminal_check_id,
            producer_family,
        )

    def _fallback(
        self,
        *,
        source: StructureSource,
        blocks: tuple[Block, ...],
        markdown: str,
        meter: CostMeterPort,
    ) -> tuple[tuple[SnappedSection, ...], str]:
        """Return the resolved proposal and actual family; failures are N/A roots."""
        if self._model_provider is None:
            return (
                resolve_fallback_skeleton(
                    proposed=(), blocks=blocks, document_md=markdown, title=source.title
                ),
                "N/A",
            )
        prompt = _render_fallback_prompt(
            source=source,
            blocks=blocks,
            markdown=markdown,
            ceiling=self._settings.max_prompt_chars,
        )
        try:
            generated = self._model_provider.generate(
                request=ModelRequest(
                    model=self._settings.model, prompt=prompt, temperature=0.0
                ),
                response_type=FallbackStructureResponse,
            )
        except ProviderAccountingError:
            raise
        except ProviderCallError as error:
            logger.error(
                "Model-based document structuring failed.",
                extra={
                    "error_code": "structure_fallback",
                    "exception_type": type(error).__name__,
                },
            )
            if error.usage is not None:
                meter.record(
                    call_key="structure_fallback_failure",
                    tier="fallback_failed_response",
                    usage=error.usage,
                    outcome="provider_error",
                )
            return (
                resolve_fallback_skeleton(
                    proposed=(), blocks=blocks, document_md=markdown, title=source.title
                ),
                "N/A",
            )
        except Exception as error:  # noqa: BLE001 — a document never fails structuring
            logger.error(
                "Model-based document structuring failed.",
                extra={
                    "error_code": "structure_fallback",
                    "exception_type": type(error).__name__,
                },
            )
            return (
                resolve_fallback_skeleton(
                    proposed=(), blocks=blocks, document_md=markdown, title=source.title
                ),
                "N/A",
            )
        meter.record(
            call_key="structure_fallback",
            tier="structure_fallback",
            usage=generated.usage,
        )
        return (
            resolve_fallback_skeleton(
                proposed=generated.output.sections,
                blocks=blocks,
                document_md=markdown,
                title=source.title,
            ),
            _model_family(model=generated.usage.model_name),
        )

    def _check(
        self,
        *,
        source: StructureSource,
        sections: tuple[SnappedSection, ...],
        analysis: SkeletonAnalysis,
        work: ClaimedWork,
        meter: CostMeterPort,
        terminal: bool,
    ) -> tuple[SkeletonCheckOutcome, UUID]:
        """Append one explicit checker outcome; failures are fail-open."""
        outcome = SkeletonCheckOutcome.NOT_RUN_SHORT
        usage: ProviderCallUsage | None = None
        failure: dict[str, str | int | float | bool | None] | None = None
        # A prompt no call will ever send gets no render and no hash — a
        # not_run_short record with a sampled_input_hash would bookkeep an
        # input that never existed (and rendering is the expensive part).
        sampled_hash: str | None = None
        if len(sections) - 1 >= MIN_CHECK_SECTIONS:
            prompt = _render_check_prompt(
                source=source, sections=sections, analysis=analysis
            )
            sampled_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            if self._model_provider is None:
                outcome = SkeletonCheckOutcome.PROVIDER_ERROR
                failure = {"error_type": "provider_unavailable", "has_usage": False}
            else:
                try:
                    generated = self._model_provider.generate(
                        request=ModelRequest(
                            model=self._check_settings.model,
                            prompt=prompt,
                            temperature=0.0,
                        ),
                        response_type=SkeletonCheckResponse,
                    )
                    usage = generated.usage
                    outcome = SkeletonCheckOutcome(generated.output.verdict)
                except ProviderAccountingError:
                    raise
                except (
                    ProviderInvalidResponseError,
                    # ValueError covers pydantic ValidationError AND the
                    # off-enum verdict coercion from a non-OpenRouter
                    # provider — both are invalid responses, not outages
                    ValueError,
                ) as error:
                    logger.error(
                        "The document skeleton check failed.",
                        extra={
                            "error_code": "skeleton_check_failed",
                            "exception_type": type(error).__name__,
                        },
                    )
                    outcome = SkeletonCheckOutcome.INVALID_RESPONSE
                    usage = getattr(error, "usage", None) or usage
                    failure = _failure_envelope(error=error, usage=usage)
                except ProviderCallError as error:
                    logger.error(
                        "The document skeleton check failed.",
                        extra={
                            "error_code": "skeleton_check_failed",
                            "exception_type": type(error).__name__,
                        },
                    )
                    outcome = SkeletonCheckOutcome.PROVIDER_ERROR
                    usage = error.usage
                    failure = _failure_envelope(error=error, usage=usage)
                except Exception as error:  # noqa: BLE001 - guard is fail-open
                    logger.error(
                        "The document skeleton check failed.",
                        extra={
                            "error_code": "skeleton_check_failed",
                            "exception_type": type(error).__name__,
                        },
                    )
                    outcome = SkeletonCheckOutcome.PROVIDER_ERROR
                    failure = _failure_envelope(error=error, usage=None)

        call_key = "skeleton_check_terminal" if terminal else "skeleton_check"
        if usage is not None:
            meter.record(call_key=call_key, tier="skeleton_check", usage=usage)
        check_id = uuid4()
        checker_model = (
            usage.model_name if usage is not None else self._check_settings.model
        )
        self._catalog.record_skeleton_check(
            record=SkeletonCheckRecord(
                check_id=check_id,
                processing_id=work.processing_id,
                doc_id=source.doc_id,
                version_id=source.version_id,
                representation_id=source.representation_id,
                candidate_skeleton_hash=skeleton_hash(sections=sections),
                stats_version=SKELETON_STATS_VERSION,
                stats=analysis.stats,
                sampled_input_hash=sampled_hash,
                check_outcome=outcome,
                checker_component_version=E0_SKELETON_CHECK_VERSION,
                checker_model=checker_model,
                checker_model_hash=hashlib.sha256(
                    checker_model.encode("utf-8")
                ).hexdigest(),
                checker_prompt_hash=_CHECK_PROMPT_HASH,
                checker_schema_hash=_CHECK_SCHEMA_HASH,
                provider_failure=failure,
                tokens_in=usage.tokens_in if usage is not None else None,
                tokens_out=usage.tokens_out if usage is not None else None,
                cost_usd=usage.cost_usd if usage is not None else None,
                latency_ms=usage.latency_ms if usage is not None else None,
            )
        )
        return outcome, check_id

    def _assign_roles(
        self, *, sections: tuple[SnappedSection, ...], meter: CostMeterPort
    ) -> tuple[SnappedSection, ...]:
        """Rules first, one bounded title-only call second, explicit body last."""
        roles: dict[str, str] = {"0": "body"}
        undecided: list[SnappedSection] = []
        for section in sections[1:]:
            role = deterministic_section_role(normalized_title=section.normalized_title)
            if role is None:
                undecided.append(section)
            else:
                roles[section.node_path] = role

        included, prompt = _render_role_prompt(sections=tuple(undecided))
        if included and self._model_provider is not None:
            try:
                generated = self._model_provider.generate(
                    request=ModelRequest(
                        model=self._role_settings.model, prompt=prompt, temperature=0.0
                    ),
                    response_type=RoleClassificationResponse,
                )
                meter.record(
                    call_key="section_roles",
                    tier="title_classifier",
                    usage=generated.usage,
                )
                allowed = {section.node_path for section in included}
                for assignment in generated.output.assignments:
                    if (
                        assignment.node_path in allowed
                        and assignment.node_path not in roles
                    ):
                        roles[assignment.node_path] = assignment.role
            except ProviderAccountingError:
                raise
            except ProviderCallError as error:
                logger.error(
                    "Section title role classification failed.",
                    extra={
                        "error_code": "section_roles_failed",
                        "exception_type": type(error).__name__,
                    },
                )
                if error.usage is not None:
                    meter.record(
                        call_key="section_roles_failure",
                        tier="title_classifier_failed_response",
                        usage=error.usage,
                        outcome="provider_error",
                    )
            except Exception as error:  # noqa: BLE001 - undecided titles become body
                logger.error(
                    "Section title role classification failed.",
                    extra={
                        "error_code": "section_roles_failed",
                        "exception_type": type(error).__name__,
                    },
                )
        return tuple(
            section.model_copy(update={"role": roles.get(section.node_path, "body")})
            for section in sections
        )

    def _persist_generation(
        self,
        *,
        source: StructureSource,
        sections: tuple[SnappedSection, ...],
        blocks: tuple[Block, ...],
        markdown: str,
        route: StructureRouteTag,
        analysis: SkeletonAnalysis,
        candidate_skeleton_hash: str,
        selecting_check_id: UUID | None,
        check_version: str | None,
        roles_version: str | None,
        summary_version: str | None,
        placement_version: str | None,
        placement_path: str | None,
        summary_cache_keys: dict[str, str],
        producer_family: str,
        make_current: bool,
    ) -> None:
        """Append one generation, then write its versioned sidecar.

        The generation identity is selected-input and seat identity only,
        never checker version or provider output. A checker bump over an
        unchanged route+tree derives the same id, while a route/tree or seat
        change appends a generation. Degraded markers still re-mint repairs.

        Every section is stamped with its D140 content hashes here, the one
        write path, and duplicate section keys are recorded as structure
        warnings in the generation's sidecar.
        """
        sections = with_content_hashes(sections=sections, blocks=blocks)
        key_warnings = duplicate_section_key_warnings(sections=sections, blocks=blocks)
        for warning in key_warnings:
            logger.warning(
                "duplicate section key %r in representation %s: heading %s"
                " keeps no key, %s holds it",
                warning["section_key"],
                source.representation_id,
                warning["node_path"],
                warning["kept_node_path"],
            )
        skeleton_version = _skeleton_version(settings=self._settings)
        generation_id = uuid5(
            NAMESPACE_URL,
            "rememberstack:structure:"
            f"{source.representation_id}:{E0_STRUCTURE_VERSION}:"
            f"{route.value}:{skeleton_hash(sections=sections)}:"
            f"{skeleton_version}:{roles_version or 'none'}:"
            f"{summary_version or 'degraded'}:"
            f"{placement_version or 'degraded'}",
        )
        sidecar_key = (
            source.blocks_uri.rsplit("/", 1)[0]
            + f"/structure/{generation_id}/pageindex.json"
        )
        persisted = self._catalog.record_section_tree(
            record=SectionTreeRecord(
                doc_id=source.doc_id,
                version_id=source.version_id,
                representation_id=source.representation_id,
                structure_generation_id=generation_id,
                sections=sections,
                placement_path=placement_path,
                structurer_name=route.value,
                structurer_version=E0_STRUCTURE_VERSION,
                skeleton_version=skeleton_version,
                skeleton_hash=skeleton_hash(sections=sections),
                skeleton_producer_family=producer_family,
                skeleton_check_version=check_version,
                roles_version=roles_version,
                summary_version=summary_version,
                placement_version=placement_version,
                selecting_check_id=selecting_check_id,
                route_tag=route,
                candidate_skeleton_hash=candidate_skeleton_hash,
                stats_version=SKELETON_STATS_VERSION,
                stats=analysis.stats,
                pageindex_uri=sidecar_key,
                make_current=make_current,
            )
        )
        persisted_cache_keys = summary_cache_keys
        if persisted.sections != sections or persisted.placement_path != placement_path:
            if persisted.placement_path is not None and all(
                section.summary is not None for section in persisted.sections
            ):
                persisted_cache_keys = self._summarizer.replay(
                    source=source,
                    sections=persisted.sections,
                    placement_path=persisted.placement_path,
                    blocks=blocks,
                    markdown=markdown,
                ).cache_keys
            else:
                # A concurrent first write with different partial output did
                # not necessarily see the prompts keyed by this attempt.
                persisted_cache_keys = {}
        payload = _json_bytes(
            payload={
                "structure_generation_id": str(persisted.structure_generation_id),
                "structurer_version": persisted.structurer_version,
                "generations": {
                    "skeleton": persisted.skeleton_version,
                    "skeleton_check": persisted.skeleton_check_version,
                    "roles": persisted.roles_version,
                    "summary": persisted.summary_version,
                    "placement": persisted.placement_version,
                },
                "route_tag": persisted.route_tag.value,
                "selecting_check_id": (
                    str(persisted.selecting_check_id)
                    if persisted.selecting_check_id is not None
                    else None
                ),
                "candidate_skeleton_hash": persisted.candidate_skeleton_hash,
                "stats_version": persisted.stats_version,
                "stats": persisted.stats.model_dump(mode="json"),
                "placement": persisted.placement_path,
                "warnings": list(
                    duplicate_section_key_warnings(
                        sections=persisted.sections, blocks=blocks
                    )
                ),
                "sections": [
                    {
                        **section.model_dump(mode="json"),
                        "summary_cache_key": persisted_cache_keys.get(
                            section.node_path
                        ),
                    }
                    for section in persisted.sections
                ],
            }
        )
        try:
            self._artifact_store.write_bytes(
                key=ObjectKey(persisted.pageindex_uri),
                content=payload,
                storage_class=storage_class_for_derived(),
            )
        except ObjectAlreadyExistsError:
            pass


def _chunk_outcome(*, work: ClaimedWork, source: StructureSource) -> HandlerOutcome:
    """Continue the selected representation into deterministic chunking."""
    return HandlerOutcome(
        follow_up=(
            EnqueueWork(
                target_kind=work.target_kind,
                target_id=work.target_id,
                stage=PipelineStage.CHUNK,
                component_version=E1_CHUNK_VERSION,
                content_hash=work.content_hash,
                lane=work.lane,
                payload={
                    "version_id": str(source.version_id),
                    "representation_id": str(source.representation_id),
                },
            ),
        )
    )


def _render_fallback_prompt(
    *, source: StructureSource, blocks: tuple[Block, ...], markdown: str, ceiling: int
) -> str:
    """Render whole block excerpts under the compatibility prompt ceiling."""
    rendered: list[str] = []
    for block in blocks:
        raw = markdown[block.char_start : block.char_end]
        line = f"[{block.type.value}]\n{raw}"
        trial = "\n\n".join((*rendered, line))
        prompt = _FALLBACK_PROMPT.format(
            title=(source.title or "(untitled)")[:LONG_TITLE],
            source_kind=source.source_kind[:LONG_TITLE],
            included=len(rendered) + 1,
            omitted=len(blocks) - len(rendered) - 1,
            blocks=trial,
        )
        if len(prompt) > ceiling:
            break
        rendered.append(line)
    return _FALLBACK_PROMPT.format(
        title=(source.title or "(untitled)")[:LONG_TITLE],
        source_kind=source.source_kind[:LONG_TITLE],
        included=len(rendered),
        omitted=len(blocks) - len(rendered),
        blocks="\n\n".join(rendered),
    )


def _render_check_prompt(
    *,
    source: StructureSource,
    sections: tuple[SnappedSection, ...],
    analysis: SkeletonAnalysis,
) -> str:
    """Anomaly-first deterministic sampling, rendered back in document order.

    Linear, not quadratic: every candidate line renders exactly once, the
    static envelope (stats block, header) renders exactly once, and the
    greedy fit tracks lengths arithmetically — the previous shape re-rendered
    the full prompt per candidate, ~5s of pure CPU on a 6,000-heading
    document. The fit is conservative (worst-case count digits, a newline
    per line), so the final render can only land under the ceiling; the
    assert is the belt to that suspenders.
    """
    candidates = sections[1:]
    priorities = _anomaly_priority(sections=candidates, analysis=analysis)
    line_for = tuple(
        _check_line(
            section=section,
            direct_body_chars=analysis.direct_body_chars[section.node_path],
        )
        for section in candidates
    )
    stats_json = json.dumps(
        analysis.stats.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )

    def compose(ordered: tuple[int, ...]) -> str:
        return _CHECK_PROMPT_TEMPLATE.format(
            instruction=_CHECK_INSTRUCTION,
            title=(source.title or "(untitled)")[:LONG_TITLE],
            source_kind=source.source_kind[:LONG_TITLE],
            stats=stats_json,
            included=len(ordered),
            omitted=len(candidates) - len(ordered),
            lines="\n".join(line_for[index] for index in ordered),
        )

    overhead = len(compose(()))
    budget = SKELETON_CHECK_PROMPT_CEILING - overhead
    selected: set[int] = set()
    used = 0
    for index in priorities:
        cost = len(line_for[index]) + 1  # +1: the joining newline, worst case
        if used + cost <= budget:
            selected.add(index)
            used += cost
    rendered = compose(tuple(sorted(selected)))
    if len(rendered) > SKELETON_CHECK_PROMPT_CEILING:
        raise AssertionError("checker prompt base exceeds its versioned hard ceiling")
    return rendered


def _anomaly_priority(
    *, sections: tuple[SnappedSection, ...], analysis: SkeletonAnalysis
) -> tuple[int, ...]:
    """Repeated titles, jumps, tiny bodies, large leaves, then head/tail."""
    priorities: list[int] = []

    def add(indexes: Iterable[int]) -> None:
        for index in indexes:
            if index not in priorities:
                priorities.append(index)

    multiplicity: dict[str, int] = {}
    for section in sections:
        multiplicity[section.normalized_title] = (
            multiplicity.get(section.normalized_title, 0) + 1
        )
    add(
        tuple(
            index
            for index, section in sorted(
                enumerate(sections),
                key=lambda item: (-multiplicity[item[1].normalized_title], item[0]),
            )
            if multiplicity[section.normalized_title] > 1
        )[:8]
    )
    jumps = sorted(
        (
            (
                # raw levels only — a pair missing a raw level is no jump,
                # matching the d79-v2 stat rule (tree depth would fake zero
                # or invent jumps that steer the sample)
                max(0, right.heading_level - left.heading_level - 1)
                if left.heading_level is not None and right.heading_level is not None
                else 0,
                index + 1,
            )
            for index, (left, right) in enumerate(
                zip(sections, sections[1:], strict=False)
            )
        ),
        key=lambda item: (-item[0], item[1]),
    )
    add(tuple(index for jump, index in jumps if jump > 0)[:8])
    add(
        tuple(
            index
            for index, _ in sorted(
                enumerate(sections),
                key=lambda item: (
                    analysis.direct_body_chars[item[1].node_path],
                    item[0],
                ),
            )
        )[:8]
    )
    add(
        tuple(
            index
            for index, section in sorted(
                enumerate(sections),
                key=lambda item: (
                    -analysis.leaf_span_chars.get(item[1].node_path, -1),
                    item[0],
                ),
            )
            if section.node_path in analysis.leaf_span_chars
        )[:8]
    )
    add(range(min(8, len(sections))))
    add(range(max(0, len(sections) - 8), len(sections)))
    add(range(len(sections)))
    return tuple(priorities)


def _check_line(*, section: SnappedSection, direct_body_chars: int) -> str:
    title = section.title
    if len(title) > LONG_TITLE:
        title = title[: LONG_TITLE - 1] + "…"
    # anchor-derived sections carry no raw level; "null" tells the judge the
    # truth instead of a tree depth masquerading as one
    level = "null" if section.heading_level is None else str(section.heading_level)
    return (
        f"(level={level}, "
        f"title={json.dumps(title, ensure_ascii=False)}, "
        f"direct_body_chars={direct_body_chars})"
    )


def _render_role_prompt(
    *, sections: tuple[SnappedSection, ...]
) -> tuple[tuple[SnappedSection, ...], str]:
    included: list[SnappedSection] = []
    instruction = _ROLE_INSTRUCTION.format(roles=", ".join(sorted(SECTION_ROLES)))
    for section in sections:
        line = (
            f"{section.node_path}\t"
            f"{json.dumps(section.title[:LONG_TITLE], ensure_ascii=False)}"
        )
        trial = "\n".join(
            (
                instruction,
                f"Title lines: {len(included) + 1} included,"
                f" {len(sections) - len(included) - 1} omitted",
                *(
                    f"{item.node_path}\t"
                    f"{json.dumps(item.title[:LONG_TITLE], ensure_ascii=False)}"
                    for item in included
                ),
                line,
            )
        )
        if len(trial) > ROLE_PROMPT_CEILING:
            break
        included.append(section)
    prompt = "\n".join(
        (
            instruction,
            f"Title lines: {len(included)} included,"
            f" {len(sections) - len(included)} omitted",
            *(
                f"{item.node_path}\t"
                f"{json.dumps(item.title[:LONG_TITLE], ensure_ascii=False)}"
                for item in included
            ),
        )
    )
    return tuple(included), prompt


def _failure_envelope(
    *, error: Exception, usage: ProviderCallUsage | None
) -> dict[str, str | int | float | bool | None]:
    """Metadata-only failure fingerprint; never persist exception/completion text."""
    return {
        "error_type": type(error).__name__,
        "error_fingerprint": hashlib.sha256(str(error).encode("utf-8")).hexdigest(),
        "has_usage": usage is not None,
    }


def _is_incoherent(*, outcome: SkeletonCheckOutcome) -> bool:
    return outcome.value.startswith("incoherent_")


def _model_family(*, model: str) -> str:
    return model.split("/", 1)[0] if "/" in model else model


def _skeleton_version(*, settings: StructurerSettings) -> str:
    return (
        f"{E0_SKELETON_VERSION}"
        f":density{settings.min_heading_density_per_10k:g}"
        f":leaf{settings.max_oversized_leaf_ratio:g}"
        f":fallback-model-{hashlib.sha256(settings.model.encode()).hexdigest()[:12]}"
    )


def _role_version(*, settings: RoleSettings) -> str:
    """Bind the independently configured classifier model into role provenance."""
    model_hash = hashlib.sha256(settings.model.encode("utf-8")).hexdigest()[:12]
    return f"{E0_ROLE_VERSION}:model-{model_hash}"


def _skeleton_check_version(*, settings: SkeletonCheckSettings) -> str:
    """Bind the checker seat model into its generation slot."""
    model_hash = hashlib.sha256(settings.model.encode("utf-8")).hexdigest()[:12]
    return f"{E0_SKELETON_CHECK_VERSION}:model-{model_hash}"


def _payload_uuid(*, work: ClaimedWork, field: str) -> UUID:
    """Read a required UUID from the claimed payload; absence is non-retryable."""
    value = (work.payload or {}).get(field)
    if not isinstance(value, str):
        raise NonRetryableHandlerError(
            f"stage {work.stage} work {work.processing_id} carries no {field!r} payload"
        )
    return UUID(value)


def _json_bytes(*, payload: dict[str, object]) -> bytes:
    """Serialize one artifact JSON document deterministically."""
    return json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")


def _require_resolvable_tracks(
    *, locators: tuple[SourceLocator, ...], track_ids: set[str]
) -> None:
    """A locator naming a track the manifest never defined is unresolvable."""
    for locator in locators:
        track = getattr(locator, "track", None)
        if track is not None and track not in track_ids:
            raise ConversionError(
                f"locator references undefined timeline track {track!r}"
            )


class _ConvertLaneMeter:
    """Adapt the convert worker's per-attempt meter to the lane-callback contract."""

    def __init__(self, *, meter: CostMeterPort, converter_name: str) -> None:
        """Bind one processing attempt and the route name used as the cascade tier."""
        self._meter = meter
        self._converter_name = converter_name

    def record(self, *, event: ConverterUsageEvent, outcome: str = "ok") -> None:
        """Persist one billed lane call under ``convert:<lane>``."""
        self._meter.record(
            call_key=f"convert:{event.call_key}",
            tier=self._converter_name,
            usage=event.usage,
            outcome=outcome,
        )


def _convert_with_lane_checkpoints(
    *,
    converter: Converter,
    content: bytes,
    mime: str,
    hints: FileHints,
    checkpoint_store: ObjectStorePort,
    checkpoint_prefix: str,
    record_usage: LaneUsageRecorder,
) -> ConversionResult:
    """Call convert, supplying lane checkpoints or file hints when the route
    uses them; every other route receives only bytes and MIME."""
    if isinstance(converter, LaneCheckpointConverter):
        from rememberstack.workers.lane_checkpoints import ObjectStoreLaneCheckpoints

        return converter.convert(
            content=content,
            mime=mime,
            checkpoints=ObjectStoreLaneCheckpoints(
                object_store=checkpoint_store, prefix=checkpoint_prefix
            ),
            record_usage=record_usage,
        )
    if isinstance(converter, FileHintConverter):
        return converter.convert(content=content, mime=mime, hints=hints)
    return converter.convert(content=content, mime=mime)


def _record_lane_usage(
    *, meter: CostMeterPort, converter_name: str, error: ConverterLaneError
) -> None:
    """Meter every billed lane attempt from a dual-lane failure, including rejects."""
    failed = set(error.failed_call_keys)
    for event in error.usage_events:
        meter.record(
            call_key=f"convert:{event.call_key}",
            tier=converter_name,
            usage=event.usage,
            outcome="provider_error" if event.call_key in failed else "ok",
        )


def _d123_count(*, sections: tuple[str, ...]) -> int:
    try:
        return processed_input_tokens(sections=sections)
    except UnicodeEncodeError as error:
        raise ConversionError("d123_invalid_unicode_scalar") from error


def _require_v4_text(*, result: ConversionResult) -> None:
    if not result.manifest.coverage.complete:
        raise ConversionError("d123_incomplete_text_conversion")
    if result.usage_events:
        raise ConversionError("d123_text_conversion_must_be_provider_free")


def _v4_conversion_evidence(
    *, measurement: ManagedIngestMeasurementV4, result: ConversionResult
) -> ManagedConversionEvidence:
    """Prove all canonical text or accepted OCR pages before starting structure."""
    completed_pages = None
    if measurement.cost_class == "doc-text":
        _require_v4_text(result=result)
        final_tokens = _d123_count(sections=(result.document_md,))
    else:
        pages = result.ocr_page_text
        assert measurement.source_quantity is not None
        if (
            not result.manifest.coverage.complete
            or pages is None
            or tuple(number for number, _ in pages)
            != tuple(range(1, measurement.source_quantity + 1))
        ):
            raise ConversionError("d123_incomplete_ocr_page_coverage")
        completed_pages = len(pages)
        final_tokens = _d123_count(sections=tuple(text for _, text in pages))
    if not measurement.matches_conversion(
        final_tokens=final_tokens, completed_pages=completed_pages
    ):
        raise ConversionError("d123_token_quantity_outside_measurement")
    return ManagedConversionEvidence(
        measurement_id=measurement.measurement_id,
        final_tokens=final_tokens,
        completed_pages=completed_pages,
    )


def _require_coherent_envelope(*, result: ConversionResult) -> None:
    """Reject a converter envelope that does not fit its own text (D65/§5).

    Deterministic for the given bytes and converter version, so a violation is
    a converter bug: it dead-letters exactly like any other ConversionError.
    """
    length = len(result.document_md)
    ranges = result.manifest.derivation_ranges
    if not ranges:
        if length:
            raise ConversionError(
                "derivation labeling is total (§5): a non-empty document.md "
                "must be fully labeled"
            )
    else:
        contiguous = ranges[0].start == 0 and ranges[-1].end == length
        if contiguous:
            contiguous = all(
                following.start == labeled.end
                for labeled, following in zip(ranges, ranges[1:], strict=False)
            )
        if not contiguous:
            raise ConversionError(
                "derivation ranges must cover document.md exactly, "
                "contiguously from 0 to its length"
            )
    track_ids = {track.id for track in result.manifest.tracks}
    for entry in result.source_map or ():
        if entry.end > length:
            raise ConversionError(
                "source map entry extends past the end of document.md"
            )
        _require_resolvable_tracks(locators=entry.locators, track_ids=track_ids)
    for asset in result.derived_assets:
        _require_resolvable_tracks(locators=asset.locators, track_ids=track_ids)
    names = [asset.name for asset in result.derived_assets]
    if len(names) != len(set(names)):
        raise ConversionError("derived asset names must be unique")
