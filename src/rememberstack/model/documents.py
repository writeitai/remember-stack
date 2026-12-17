"""E0 document-layer values: uploads, ledger records, and stage-load shapes (D36/D37).

Object URIs in these models are provider-neutral object-store *keys*; which
bucket a key resolves in (raw vs artifacts) is deployment configuration, and
the composing profile binds one `ObjectStorePort` per bucket.
"""

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import Annotated
from typing import Self
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

from remember.models import IngestedVersion as IngestedVersion  # noqa: F401
from remember.models import ProcessingLevel
from remember.models import TagRef
from remember.models import TAGS_PER_DOCUMENT_MAX
from remember.models import VERSION_KEY_MAX_LEN
from rememberstack.model.queue import UTCDateTime

NonEmptyString = Annotated[str, Field(min_length=1)]


class IngestPrincipalKind(StrEnum):
    """What kind of actor ingested a version.

    The three are genuinely different referents and are never collapsed:
    ``USER`` is a person, ``API_CREDENTIAL`` is a machine credential a person
    once minted, and ``SERVICE`` is the deployment's own automation.
    Attributing credential activity to that person would be false attribution.
    """

    USER = "user"
    API_CREDENTIAL = "api_credential"
    SERVICE = "service"


class IngestPrincipal(BaseModel):
    """The typed actor a caller claims created this version.

    ``external_ref`` is opaque to the engine — the caller's stable id for the
    principal — and is treated as erasable PII.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: IngestPrincipalKind
    external_ref: Annotated[
        str,
        # Printable ASCII only: the reference travels in an HTTP header, and a
        # header cannot carry non-ASCII. Constraining it makes that an explicit
        # 422 instead of an encoding crash at the transport. Callers use opaque
        # ids (``user:{uuid}``), so this costs nothing real.
        Field(min_length=1, max_length=255, pattern=r"^[\x20-\x7e]+$"),
    ]


class DocumentUpload(BaseModel):
    """One file handed to the upload connector: bytes plus what the caller knows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: NonEmptyString
    mime: NonEmptyString
    content: bytes
    title: str | None = None
    source_path: str | None = None
    """Where the file lives at its source (a folder path, a URL), as observed
    now; recorded per version in D134 document metadata and names."""
    version_key: str | None = Field(
        default=None, min_length=1, max_length=VERSION_KEY_MAX_LEN
    )
    """D140: the caller's immutable key for the version these bytes are; a key
    new to the lineage always creates a version."""
    effective_from: UTCDateTime | None = None
    """D140: start of the period this version is in force for (inclusive)."""
    effective_until: UTCDateTime | None = None
    """D140: declared end of that period (exclusive); requires a start."""
    tags: tuple[TagRef, ...] = Field(default=(), max_length=TAGS_PER_DOCUMENT_MAX)
    """D156: registered tags (names or ids) added to the lineage's tags; an
    ingest never removes a tag and tags never decide whether a version is
    created."""
    allow_forgotten: bool = False
    """D159 §3.6: add back content a forget record guards, for this request
    only, once that record is no longer ``erasing``."""
    processing: ProcessingLevel | None = None
    """D185: explicit per-file processing override, or None to use the default / lineage policy."""

    @model_validator(mode="after")
    def _period_is_well_formed(self) -> Self:
        _check_period(start=self.effective_from, end=self.effective_until)
        return self


class UploadRecord(BaseModel):
    """The complete row-write input for recording one upload in the spine."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    doc_id: UUID
    source_kind: NonEmptyString
    source_ref: NonEmptyString
    source_uri: str | None
    title: str | None
    content_hash: NonEmptyString
    mime: NonEmptyString
    byte_size: int = Field(ge=0)
    raw_uri: NonEmptyString
    versioning_mode: str = "snapshot"  # snapshot (fail-safe) | living (D55)
    source_modified_at: UTCDateTime | None = None
    source_version_ref: str | None = None
    sync_cycle_id: UUID | None = None
    ingested_by: IngestPrincipal | None = None
    file_name: str | None = None
    """The file name observed with these bytes (D134 metadata and names)."""
    declared_title: str | None = None
    """The title the caller declared, if any; ``title`` above is the lineage
    title, which falls back to the file stem."""
    source_path: str | None = None
    """The source location observed with these bytes (D134)."""
    version_key: str | None = Field(
        default=None, min_length=1, max_length=VERSION_KEY_MAX_LEN
    )
    """D140: the version's caller-chosen key, assigned only when the version
    is created."""
    effective_from: UTCDateTime | None = None
    """D140: start of the declared in-force period (inclusive)."""
    effective_until: UTCDateTime | None = None
    """D140: declared end of that period (exclusive); requires a start."""
    tags: tuple[str, ...] = Field(default=(), max_length=TAGS_PER_DOCUMENT_MAX)
    """D156: registered tags added to the lineage in the upload's transaction."""
    allow_forgotten: bool = False
    """D159 §3.6: release the forget records this request matches, in the
    registration transaction, instead of being refused by them."""
    processing: ProcessingLevel | None = None
    """D185: caller-requested processing level, or None when omitted."""
    storage_registration_id: UUID | None = None
    """Internal storage reservation supplied by the trusted host only."""

    @model_validator(mode="after")
    def _period_is_well_formed(self) -> Self:
        _check_period(start=self.effective_from, end=self.effective_until)
        return self


def _check_period(*, start: datetime | None, end: datetime | None) -> None:
    """A declared end needs a start and must come after it."""
    if end is None:
        return
    if start is None:
        raise ValueError("effective_until requires effective_from")
    if end <= start:
        raise ValueError("effective_until must be later than effective_from")


class ConvertSource(BaseModel):
    """Everything the convert stage loads about its claimed document version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    doc_id: UUID
    version_id: UUID
    content_hash: str
    mime: str
    byte_size: int | None = None
    raw_uri: str
    title: str | None
    file_name: str | None = None
    """The file name recorded in the version's D134 metadata (D138 hints)."""
    source_path: str | None = None
    """The source path recorded in the version's D134 metadata."""
    processing: ProcessingLevel | None = None
    """D185: recorded per-version processing level (None for legacy rows)."""


class RepresentationRecord(BaseModel):
    """One conversion run's immutable output row (D65): the reading of a version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    representation_id: UUID
    version_id: UUID
    route: NonEmptyString
    converter_name: NonEmptyString
    converter_version: NonEmptyString
    blockizer_version: NonEmptyString
    markdown_uri: NonEmptyString
    blocks_uri: NonEmptyString
    conversion_uri: NonEmptyString
    meta_uri: NonEmptyString
    markdown_hash: NonEmptyString
    manifest_hash: NonEmptyString


class StructureSource(BaseModel):
    """Everything the structure stage loads about its claimed representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    doc_id: UUID
    version_id: UUID
    representation_id: UUID
    blocks_uri: str
    markdown_uri: str
    conversion_uri: str | None = None
    """The converter manifest; its range labels decide whether structuring
    may call models (D138 §1). None only for legacy rows without one."""
    title: str | None
    source_kind: str


class SyntheticRootRecord(BaseModel):
    """The single full-document root section every document gets (D39).

    The root spans the whole block grid and character range of `document.md`;
    an empty document still gets the row (zero-width span) so E1/E2/P3 always
    have a path and role to read.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    doc_id: UUID
    version_id: UUID
    representation_id: UUID
    block_count: int = Field(ge=0)
    markdown_chars: int = Field(ge=0)
    title: str | None
    structurer_version: NonEmptyString


class DocumentVersionNotFoundError(Exception):
    """A stage referenced a document version the spine does not know."""


class ProcessingLevelConflictError(Exception):
    """Explicit processing level conflicts with an existing duplicate or lineage policy (D185)."""

    status_code = 409
    code = "processing_level_conflict"

    def __init__(
        self,
        *,
        existing_processing: ProcessingLevel | None,
        requested_processing: ProcessingLevel,
        doc_id: UUID,
        version_id: UUID | None = None,
    ) -> None:
        super().__init__(
            f"requested processing={requested_processing!r} conflicts with existing"
            f" level {existing_processing!r} for document {doc_id}"
        )
        self.existing_processing = existing_processing
        self.requested_processing = requested_processing
        self.doc_id = doc_id
        self.version_id = version_id
        self.detail = {
            "code": self.code,
            "message": str(self),
            "existing_processing": existing_processing,
            "requested_processing": requested_processing,
            "doc_id": str(doc_id),
            **({"version_id": str(version_id)} if version_id is not None else {}),
        }


class ProcessingLevelUnavailableError(Exception):
    """Requested processing level is forbidden by deployment ceiling or capability (D185)."""

    status_code = 409

    def __init__(
        self,
        *,
        processing: ProcessingLevel,
        code: str = "processing_level_unavailable",
        message: str | None = None,
    ) -> None:
        text_msg = message or (
            f"processing level {processing!r} is not available on this deployment"
        )
        super().__init__(text_msg)
        self.processing = processing
        self.code = code
        self.detail = {"code": code, "message": text_msg, "processing": processing}


class StorageOnlyAdmissionRequiredError(Exception):
    """Managed files_only upload lacked trusted synchronous storage-only admission (D185)."""

    status_code = 403
    code = "storage_only_admission_required"

    def __init__(self, message: str | None = None) -> None:
        text_msg = message or (
            "managed files_only uploads require trusted synchronous storage-only admission"
        )
        super().__init__(text_msg)
        self.detail = {"code": self.code, "message": text_msg}


class ProcessingLevelAdmissionMismatchError(Exception):
    """Effective file policy disagrees with wrapper admission mode (D185)."""

    status_code = 409
    code = "processing_level_admission_mismatch"

    def __init__(
        self,
        *,
        existing_processing: ProcessingLevel,
        storage_only_admitted: bool,
        doc_id: UUID,
        version_id: UUID | None = None,
    ) -> None:
        admission = "storage_only" if storage_only_admitted else "ai_processing"
        text_msg = (
            f"document {doc_id} uses existing processing={existing_processing!r},"
            f" which conflicts with {admission} admission; retry explicitly with"
            f" processing={existing_processing!r}"
        )
        super().__init__(text_msg)
        self.existing_processing = existing_processing
        self.storage_only_admitted = storage_only_admitted
        self.doc_id = doc_id
        self.version_id = version_id
        self.detail = {
            "code": self.code,
            "message": text_msg,
            "existing_processing": existing_processing,
            "retry_with_processing": existing_processing,
            "doc_id": str(doc_id),
            **({"version_id": str(version_id)} if version_id is not None else {}),
        }


class VersionKeyConflictError(Exception):
    """A version key was used for an observation it cannot name (D140 §2.3).

    A key names exactly one version and is assigned when that version is
    created. Reusing it is accepted only as an idempotent retry of the
    lineage's latest version with the same bytes; any other use is refused
    and names the version that owns the key. ``status_code``, ``code`` and
    ``detail`` let an in-process MCP backend map it like the HTTP 409.
    """

    status_code = 409
    code = "version_key_conflict"

    def __init__(self, *, version_key: str, version_id: UUID) -> None:
        """Record the key and the version it belongs to."""
        super().__init__(
            f"version_key {version_key!r} already names version {version_id}"
        )
        self.version_key = version_key
        self.version_id = version_id
        self.detail = str(self)


class StoredObjectRefusedError(ValueError):
    """``ingest_stored`` refused an object and says whether it deleted it (D147).

    ``refusal`` is the original refusal (a size mismatch, a content-type or
    metering refusal, a forgotten identity, a discarded key).
    ``raw_object_deleted`` is ``True`` when the engine committed a D165
    discard item for the staged object, which the work ledger deletes however
    long the store is unavailable. It is ``False`` when a content keeps the
    key as its raw object.
    """

    def __init__(self, *, refusal: Exception, raw_object_deleted: bool) -> None:
        """Record the refusal and what happened to the object."""
        super().__init__(str(refusal))
        self.refusal = refusal
        self.raw_object_deleted = raw_object_deleted


class RawKeyDiscardedError(Exception):
    """Registration would keep a raw key that has a D165 discard item.

    A discarded key is never made a content's kept object, because its item
    may delete the object at any time. Byte ingest writes a fresh key
    instead; a direct upload is refused.
    """

    def __init__(self, *, key: str) -> None:
        """Record the discarded key."""
        super().__init__("this raw object was discarded; store it under a new key")
        self.key = key


class OriginalNotWrittenError(Exception):
    """Registration must keep the request's key, but the request wrote nothing.

    Byte ingest skips the write when its content already keeps an object; a
    forget that retired the content meanwhile leaves nothing kept, so the
    ingest writes its original and registers again.
    """


class EffectivePeriodConflictError(Exception):
    """A declared start equals a live declaration of another version (D140)."""

    status_code = 409
    code = "effective_period_conflict"

    def __init__(self, *, effective_from: datetime, version_id: UUID) -> None:
        """Record the contested start and the version that holds it."""
        super().__init__(
            f"a period starting {effective_from.isoformat()} is already declared"
            f" for version {version_id}"
        )
        self.effective_from = effective_from
        self.version_id = version_id
        self.detail = str(self)


class EffectiveTimeNotSupportedError(ValueError):
    """Effective periods were declared on a ``living`` lineage (D140 §2.4).

    ``living`` means the newest version is the standing statement; a declared
    period would be a second authority over the same question.
    """

    status_code = 422
    code = "effective_time_requires_snapshot"

    @property
    def detail(self) -> str:
        """The refusal, for callers that map errors by status and detail."""
        return str(self)


class DocumentNotFoundError(LookupError):
    """No live document lineage has this id in the deployment.

    Raised for an id the deployment never held and for a document that is
    already deleted: from a caller's point of view both are absent (D135).
    """


class ChunkNotFoundError(LookupError):
    """No chunk of a live, non-deleted version has this id (D140 §6.2)."""


class UnknownTagError(LookupError):
    """A request named tags the deployment has not registered (D156 §3.3).

    ``tags`` lists every unregistered tag exactly as the caller wrote it; the
    whole request is refused before anything is stored. ``status_code`` 422 is
    for tags given in a request body or query; a route that addresses one tag
    by its id answers 404 with the same code.
    """

    code = "unknown_tag"

    def __init__(self, *, tags: Sequence[str], status_code: int = 422) -> None:
        """Record every unknown tag."""
        super().__init__("unknown tags: " + ", ".join(tags))
        self.tags = tuple(tags)
        self.status_code = status_code
        self.detail = str(self)


class TagConflictError(Exception):
    """A tag with this name, in any letter case, is already registered (D156)."""

    status_code = 409
    code = "conflict"

    def __init__(self, *, name: str) -> None:
        """Record the refused name."""
        super().__init__(f"a tag named {name!r} is already registered")
        self.detail = str(self)


class TagLimitError(Exception):
    """A tag write would exceed a D156 §3.1 limit; nothing was stored."""

    status_code = 409
    code = "tag_limit_exceeded"

    def __init__(self, message: str) -> None:
        """Record which limit."""
        super().__init__(message)
        self.detail = message


class ReferenceBodyError(ValueError):
    """A supplied NDJSON reference set is malformed (D140 §6.3).

    ``line`` is the 1-based physical line that failed; the whole body is
    refused and nothing is recorded.
    """

    status_code = 422
    code = "invalid_reference_set"

    def __init__(self, *, line: int, reason: str) -> None:
        """Record the failing line and why it failed."""
        super().__init__(f"line {line}: {reason}")
        self.line = line
        self.reason = reason
        self.detail = str(self)


class RepresentationNotFoundError(Exception):
    """A stage referenced a document representation the spine does not know."""


class SourceItem(BaseModel):
    """One observation a watched source reports in a poll (lifecycle §2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_ref: NonEmptyString  # connector-native stable id (path, file id)
    revision: NonEmptyString  # revision/etag; unchanged revision = no fetch
    modified_at: UTCDateTime
    deleted: bool = False
    filename: str = ""
    mime: str = "text/markdown"
    source_path: str | None = None  # where the item lives in the source (D134)


class SyncCycleSummary(BaseModel):
    """What one recorded sync cycle did (connector_sync_cycles, D55/F8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cycle_id: UUID
    observed: int
    ingested: tuple[UUID, ...] = ()  # version ids created this cycle
    unchanged: int = 0
    debounced: int = 0
    deletions_observed: tuple[UUID, ...] = ()  # lineage ids tombstoned
    failed: int = 0  # items lost to per-item errors; the cycle is lossy
