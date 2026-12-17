"""Typed models for the remember memory and issuer account clients.

Dependency-light: standard library and Pydantic only.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import UTC
from enum import StrEnum
from typing import Annotated
from typing import Final
from typing import Literal
from typing import Self
from typing import TypeAlias
from typing import TypedDict
import unicodedata
from uuid import UUID

from pydantic import AfterValidator
from pydantic import AliasChoices
from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import JsonValue
from pydantic import model_validator

from remember._timestamps import UTCInstant

# ---------------------------------------------------------------------------
# Helpers & UTC DateTime
# ---------------------------------------------------------------------------


def _require_utc(value: datetime) -> datetime:
    """Require an aware datetime whose UTC offset is exactly zero."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("datetime must be timezone-aware UTC")
    return value


UTCDateTime: TypeAlias = Annotated[
    datetime, Field(strict=True), AfterValidator(_require_utc)
]


class ProjectCreateResult(TypedDict):
    """Issuer response containing the newly created Project metadata."""

    project: dict[str, object]


class ProjectProvisionResult(TypedDict):
    """Issuer receipt for an authorised wallet-funded setup request."""

    deployment_id: str
    request_id: str


# ---------------------------------------------------------------------------
# Client Data Plane & Readiness Models (D36/D37/D62)
# ---------------------------------------------------------------------------

_SECRET_CONFIGURATION_KEYS = frozenset(
    {
        "accesstoken",
        "apikey",
        "credential",
        "credentials",
        "password",
        "refreshtoken",
        "secret",
        "token",
    }
)


def _find_secret_key(value: object) -> str | None:
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = key.casefold().replace("-", "").replace("_", "")
            if normalized in _SECRET_CONFIGURATION_KEYS:
                return key
            found = _find_secret_key(nested)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for nested in value:
            found = _find_secret_key(nested)
            if found is not None:
                return found
    return None


class ToolDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    description: str
    input_schema: dict[str, object]
    result_schema: dict[str, object]
    result_contract: str = Field(min_length=1)
    output_grain: str | None
    answer_intent: str
    mutates: bool | None = None
    version: int | None = Field(default=None, ge=1)
    implementation_plan_hash: str | None = Field(
        default=None, min_length=64, max_length=64
    )


class PipelineStageReadiness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    stage: str
    component_version: str
    status: Literal[
        "missing", "pending", "running", "succeeded", "failed", "dead_letter", "skipped"
    ]
    finished_at: datetime | None = None
    # Why waiting work waits: `no_route` (no converter for the file's type),
    # `admission` (a metered deployment's conversion waiting for its control
    # plane's approval), `budget` (the spend budget is exhausted), `scheduled`
    # (due later), or `retry_backoff` (a `failed` stage waiting for its next
    # attempt).
    defer_reason: (
        Literal["scheduled", "retry_backoff", "budget", "no_route", "admission"] | None
    ) = None
    blocked_by: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Dead-lettered prerequisite preventing this missing stage from running.",
    )


class PendingProcessingQuote(BaseModel):
    """Reference to the frozen processing quote for the enclosing version."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    quote_id: UUID
    quote_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: AwareDatetime


ProcessingLevel = Literal["files_only", "sources", "full"]
"""D185 per-file processing level: stored original only, searchable sources, or full memory."""

PROCESSING_LEVELS: Final[tuple[ProcessingLevel, ...]] = (
    "files_only",
    "sources",
    "full",
)


class VersionPipelineReadiness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    version_id: UUID
    ready: bool
    stages: tuple[PipelineStageReadiness, ...]
    processing: ProcessingLevel | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    pending_processing_quote: PendingProcessingQuote | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


DocumentStatus = Literal[
    "ingesting", "converting", "structuring", "ready", "failed", "deleted"
]
DocumentStatusFilter = Literal[
    "ingesting", "converting", "structuring", "ready", "failed"
]


class IngestProcessingLevels(BaseModel):
    """Per-file processing levels accepted by this deployment and its default (D185)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    levels: tuple[ProcessingLevel, ...]
    default: ProcessingLevel


class DocumentVersionSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    version_id: UUID
    version_no: int
    status: DocumentStatus
    ingested_at: datetime
    error: str | None = None
    processing: ProcessingLevel | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    pending_processing_quote: PendingProcessingQuote | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class DocumentSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    title: str | None = None
    source_kind: str
    source_uri: str | None = None
    first_seen_at: datetime
    latest: DocumentVersionSummary
    serving: bool
    tags: tuple[str, ...] = ()
    """The names of the registered tags assigned to the document (D156)."""
    archived_at: datetime | None = None
    """When the document was archived (D159); listed only with ``include_archived``."""


class DocumentPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    documents: tuple[DocumentSummary, ...]
    next_cursor: str | None = None


class DocumentArchive(BaseModel):
    """What archiving one document changed in the live memory (D159 §2.1).

    The document stays readable as history. The counts describe this call: a
    repeat answers the same ``archived_at`` with zero counts, and a call that
    finishes an archive another path started reports only what it finished.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    archived_at: datetime
    claims_retired: int = Field(ge=0)
    relations_closed: int = Field(ge=0)
    observations_closed: int = Field(ge=0)


class DocumentUnarchive(BaseModel):
    """What unarchiving one document restored (D159 §2.3).

    Unarchive is the exact undo of the archive: the testimony it ended is
    current again and the facts it closed that have support again are
    reopened. Unarchiving a live document answers zero counts.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    claims_restored: int = Field(ge=0)
    facts_reopened: int = Field(ge=0)


ForgetStatus = Literal["erasing", "waiting_for_redaction", "complete"]
"""A forget's progress (D159 §3.4): ``erasing`` while sweeps run,
``waiting_for_redaction`` while authored knowledge pages still cite the
document, ``complete`` when nothing is left."""


class Forget(BaseModel):
    """One forget record (D159 §3.5): IDs and progress, never content.

    From the request on, the document is gone from every read; ``status``
    says how far erasing what was derived from it has come.
    ``blocking_k_paths`` lists the authored knowledge pages whose owner must
    remove their citation of the document before the forget completes, and
    ``last_error`` the code of the last failed sweep, which is retried.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    forget_id: UUID
    doc_id: UUID
    status: ForgetStatus
    requested_at: datetime
    completed_at: datetime | None = None
    blocking_k_paths: tuple[str, ...] = ()
    last_error: str | None = None


class ForgetList(BaseModel):
    """The deployment's forget records, oldest first."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    forgets: tuple[Forget, ...]


# ---------------------------------------------------------------------------
# Entity identity: merges, unmerge and explicit pair decisions (D166 §10.1)
# ---------------------------------------------------------------------------

IDENTITY_MERGES_DEFAULT_LIMIT: Final = 50
IDENTITY_MERGES_MAX_LIMIT: Final = 200

IdentityPairDecisionKind: TypeAlias = Literal["merge", "keep_apart"]


class IdentityMergeGuard(BaseModel):
    """The guard that fired on an automatic merge (D166 §8.2).

    ``kind`` is ``hub`` (independent documents mentioning each side) or
    ``closure`` (members of each side). ``survivor_value`` and
    ``absorbed_value`` are those counts, ``cap`` the guard's limit and ``bar``
    the ``p_same`` a guarded pair needed to merge.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["hub", "closure"]
    survivor_value: int
    absorbed_value: int
    cap: int
    bar: float | None = None


class IdentityMergeReversal(BaseModel):
    """The unmerge that reversed a merge (D166 §8.4)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    reversal_id: UUID
    reversed_at: datetime


class IdentityMerge(BaseModel):
    """One merge of two entities: ids, names, who decided it, and its reversal.

    ``decided_by`` is ``auto`` for the identity job and ``human`` for an
    explicit decision. ``p_same`` and ``guard`` describe an automatic merge
    and are null for an explicit one. ``reversal`` is set once the merge was
    unmerged.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    merge_id: UUID
    survivor_id: UUID
    survivor_name: str
    absorbed_id: UUID
    absorbed_name: str
    decided_by: Literal["auto", "human"]
    decided_at: datetime
    p_same: float | None = None
    guard: IdentityMergeGuard | None = None
    reversal: IdentityMergeReversal | None = None


class IdentityMergePage(BaseModel):
    """One page of merges, newest first; pass ``next_cursor`` for the next."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    merges: tuple[IdentityMerge, ...]
    next_cursor: str | None = None


class IdentityUnmerge(BaseModel):
    """What one unmerge left in place (D166 §8.4).

    ``already_reversed`` is true when the merge had been reversed before; the
    reversal is then the existing one. ``snapshot_erased`` is true when a
    forget had erased the merge's membership snapshot, so mentions decided
    elsewhere after the merge stayed there.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    reversal_id: UUID
    already_reversed: bool
    snapshot_erased: bool


class IdentityPairDecisionRequest(BaseModel):
    """An explicit decision that two entities are, or are not, the same.

    No other field is accepted: an explicit decision carries no free text.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    entity_a: UUID
    entity_b: UUID
    decision: IdentityPairDecisionKind


class IdentityPairDecision(BaseModel):
    """The state a pair decision left: the current roots of the two ids.

    One root after ``merge``, two after ``keep_apart``. ``merge_id`` is the
    merge this call made; null when there was nothing to merge.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    decision: IdentityPairDecisionKind
    roots: tuple[UUID, ...]
    merge_id: UUID | None = None


# ---------------------------------------------------------------------------
# Document tags (D156)
# ---------------------------------------------------------------------------

TAG_NAME_MAX_LEN: Final = 128
TAG_DESCRIPTION_MAX_LEN: Final = 2000
TAGS_PER_DOCUMENT_MAX: Final = 64
"""Most tags one document may carry (a starting point, to be measured)."""
TAGS_PER_DEPLOYMENT_MAX: Final = 10_000
"""Most tags one deployment may register (a starting point, to be measured)."""


def normalize_tag_name(name: str) -> str:
    """The NFC form of a tag name, refused unless it is a valid name (D156 §3.1).

    A name is 1-128 characters with no whitespace or control characters. Its
    spelling is kept; names compare case-insensitively.
    """
    normalized = unicodedata.normalize("NFC", name)
    if not 1 <= len(normalized) <= TAG_NAME_MAX_LEN:
        raise ValueError(f"a tag name is 1 to {TAG_NAME_MAX_LEN} characters")
    if any(
        character.isspace() or unicodedata.category(character) == "Cc"
        for character in normalized
    ):
        raise ValueError("a tag name has no whitespace or control characters")
    return normalized


TAG_REF_MAX_RAW_LEN: Final = 4 * TAG_NAME_MAX_LEN
"""A safety cap on a tag reference as sent, before NFC. The real limit,
:data:`TAG_NAME_MAX_LEN`, applies after NFC, as it does when a tag is created."""


def check_tag_ref(ref: str) -> str:
    """Refuse a tag reference that cannot name a tag; return it as given.

    The length limit applies after NFC, exactly as for a declared name, so
    any spelling that registered a tag can also refer to it.
    """
    if len(ref) > TAG_REF_MAX_RAW_LEN or not (
        1 <= len(unicodedata.normalize("NFC", ref)) <= TAG_NAME_MAX_LEN
    ):
        raise ValueError(
            f"a tag reference is 1 to {TAG_NAME_MAX_LEN} characters after NFC"
        )
    return ref


TagName: TypeAlias = Annotated[str, AfterValidator(normalize_tag_name)]
"""A tag name as declared: NFC, 1-128 characters, no whitespace or controls."""

TagRef: TypeAlias = Annotated[str, AfterValidator(check_tag_ref)]
"""A registered tag, by name (matched case-insensitively) or ``tag_id``."""


class Tag(BaseModel):
    """One registered tag: a name callers and agents use, and what it means."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    tag_id: UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime


class TagList(BaseModel):
    """The deployment's registered tags, by name (``list_tags``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    tags: tuple[Tag, ...]


class TagCreate(BaseModel):
    """Register one tag. A name already registered, in any case, is refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: TagName
    description: str = Field(max_length=TAG_DESCRIPTION_MAX_LEN)


class TagUpdate(BaseModel):
    """Rename or re-describe one tag; its assignments are unaffected."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: TagName | None = None
    description: str | None = Field(default=None, max_length=TAG_DESCRIPTION_MAX_LEN)

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        if self.name is None and self.description is None:
            raise ValueError("give name, description or both")
        return self


class DocumentTagsUpdate(BaseModel):
    """Change one document's tags atomically: ``add``/``remove``, or ``set``.

    ``set`` replaces the whole set and excludes ``add`` and ``remove``; an
    empty ``set`` clears the document's tags. Removing a tag the document
    does not have is not an error.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    add: tuple[TagRef, ...] = Field(default=(), max_length=TAGS_PER_DOCUMENT_MAX)
    remove: tuple[TagRef, ...] = Field(default=(), max_length=TAGS_PER_DOCUMENT_MAX)
    set: tuple[TagRef, ...] | None = Field(
        default=None, max_length=TAGS_PER_DOCUMENT_MAX
    )

    @model_validator(mode="after")
    def _set_excludes_add_and_remove(self) -> Self:
        if self.set is not None and (self.add or self.remove):
            raise ValueError("set replaces the tags; it excludes add and remove")
        return self


class DocumentTags(BaseModel):
    """A document's tag names after a tag write."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    tags: tuple[str, ...]


EFFECTIVE_PERIODS_MAX: Final = 1000
"""Most periods one version may be declared with in one request (a starting
bound, not a measured limit)."""

VERSION_KEY_MAX_LEN: Final = 512
"""Longest caller-chosen version key, the same bound as a source reference."""


class EffectivePeriodInput(BaseModel):
    """One declared period during which a version's text is in force (D140).

    The period is half-open: ``effective_from`` is included and
    ``effective_until`` is not. Without ``effective_until`` the period lasts
    until the next declared start in the document's lineage, so declaring a
    new edition ends its predecessor without touching it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    effective_from: UTCInstant
    effective_until: UTCInstant | None = None

    @model_validator(mode="after")
    def _ends_after_it_starts(self) -> Self:
        if self.effective_until is not None and (
            self.effective_until <= self.effective_from
        ):
            raise ValueError("effective_until must be later than effective_from")
        return self


class EffectivePeriodsRequest(BaseModel):
    """The complete set of periods one version is in force for (D140).

    It replaces the version's current declarations: periods not listed are
    retracted and new ones are declared, atomically. An empty set is allowed
    and leaves the version with no in-force period; the document keeps its
    declared effective time.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    periods: tuple[EffectivePeriodInput, ...] = Field(max_length=EFFECTIVE_PERIODS_MAX)

    @model_validator(mode="after")
    def _starts_are_distinct(self) -> Self:
        starts = [period.effective_from for period in self.periods]
        if len(set(starts)) != len(starts):
            raise ValueError("two periods start at the same instant")
        return self


class DeclaredEffectivePeriod(BaseModel):
    """One live declaration of a version, exactly as it was declared."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    period_id: UUID
    effective_from: datetime
    effective_until: datetime | None
    """The declared end; ``None`` means until the next declared start."""
    declared_at: datetime
    """When the declaration became known."""


class EffectivePeriodsSet(BaseModel):
    """What replacing one version's declared periods left in force."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    version_id: UUID
    periods: tuple[DeclaredEffectivePeriod, ...]
    """The version's live declarations after the call, by start."""
    declared: int = Field(ge=0)
    """Declarations this call added."""
    retracted: int = Field(ge=0)
    """Declarations this call retracted."""


class EffectiveTimeCleared(BaseModel):
    """What leaving effective time did to one document (D140).

    Every live declaration of the document is retracted and, when it had
    declared effective time, the document returns to "the newest processed
    version is current" for every reader believing after ``cleared_at``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    retracted: int = Field(ge=0)
    cleared_at: datetime | None
    """When the document left effective time; ``None`` when it had none."""


class CurrentReadTime(BaseModel):
    """Text in force now."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["current"] = "current"


class AtReadTime(BaseModel):
    """Text in force at one instant."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["at"] = "at"
    at: UTCInstant


class OverlapReadTime(BaseModel):
    """Text in force at any instant of an inclusive window."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", populate_by_name=True, serialize_by_alias=True
    )
    mode: Literal["overlap"] = "overlap"
    from_: UTCInstant = Field(
        validation_alias=AliasChoices("from", "from_"), serialization_alias="from"
    )
    to: UTCInstant

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.to < self.from_:
            raise ValueError("time.to must be at or after time.from")
        return self


class HistoryReadTime(BaseModel):
    """Every text in force at any instant up to now."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["history"] = "history"


ReadTime = Annotated[
    CurrentReadTime | AtReadTime | OverlapReadTime | HistoryReadTime,
    Field(discriminator="mode"),
]
"""The D140 §3.1 time scope of a text read (the MCP ``time`` argument)."""


class EffectiveInterval(BaseModel):
    """One in-force interval ``[from, until)``; null bounds are open."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", populate_by_name=True, serialize_by_alias=True
    )
    from_: datetime | None = Field(
        validation_alias=AliasChoices("from", "from_"), serialization_alias="from"
    )
    until: datetime | None = None
    until_declared: bool = False
    """True when the end was declared; false when it is derived from the
    next declared start, or open."""


DOCUMENT_SEARCH_MAX_K: Final = 200
DOCUMENT_SEARCH_DEFAULT_K: Final = 20
DOCUMENT_SEARCH_DEFAULT_LIMIT: Final = 50
DOCUMENT_SEARCH_MAX_LIMIT: Final = 200


TAG_FILTER_LIST_MAX: Final = 32
"""Most tags one list of a ``tags`` filter may name (a starting point)."""


class DocumentTagFilter(BaseModel):
    """Caller tags a document must carry (D156 §4.1); every list given must hold.

    ``all``: the document has every listed tag; ``any``: at least one;
    ``none``: none of them. A tag is a registered name (matched ignoring case)
    or a ``tag_id``; an unregistered tag fails the read with ``unknown_tag``
    before anything is searched. Tags are the document's (lineage's) current
    tags, also when a time scope reads an older version. An untagged document
    matches ``none`` and fails ``all`` and ``any``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    all: tuple[TagRef, ...] = Field(default=(), max_length=TAG_FILTER_LIST_MAX)
    any: tuple[TagRef, ...] = Field(default=(), max_length=TAG_FILTER_LIST_MAX)
    none: tuple[TagRef, ...] = Field(default=(), max_length=TAG_FILTER_LIST_MAX)

    @model_validator(mode="after")
    def _one_list_without_duplicates(self) -> Self:
        lists = {"all": self.all, "any": self.any, "none": self.none}
        if not any(lists.values()):
            raise ValueError("tags needs a non-empty all, any or none list")
        for name, tags in lists.items():
            keys = [unicodedata.normalize("NFC", tag).lower() for tag in tags]
            if len(set(keys)) != len(keys):
                raise ValueError(f"tags.{name} names a tag more than once")
        return self


class DocumentSearchFilters(BaseModel):
    """General document metadata filters (D134 §3); every one given must hold.

    ``authors`` and ``recipients`` match a person when any listed term equals
    their normalized address or appears as whole words in their normalized
    name (lower case, accents removed): ``"alice"`` matches "Alice Novák".
    Date ranges are inclusive and exclude documents that do not declare the
    date.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    family: tuple[str, ...] = ()
    authors: tuple[str, ...] = ()
    recipients: tuple[str, ...] = ()
    created_from: UTCInstant | None = None
    created_to: UTCInstant | None = None
    modified_from: UTCInstant | None = None
    modified_to: UTCInstant | None = None
    language: str | None = None
    thread_ref: str | None = None
    doc_ids: tuple[UUID, ...] = ()
    tags: DocumentTagFilter | None = None  # D156 caller tags, on the lineage
    include_archived: bool = False
    """D159: also consider archived documents, which are history and hidden by
    default. Their passages and claims are marked ``archived``; their claims
    are never current fact support."""


class DocumentSearchRequest(BaseModel):
    """One ``search_documents`` call.

    With a ``query`` the results are ranked by name and content matches (top
    ``k``); there is no cursor. Without a query they are every document the
    filters match, newest judged-version ingest time first, paged by
    ``limit`` and ``cursor`` (D154).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    query: str | None = Field(default=None, min_length=1, max_length=4096)
    filters: DocumentSearchFilters = DocumentSearchFilters()
    versions: Literal["current", "all"] = "current"
    time: ReadTime | None = None
    """D140 §3.5: which editions of a document with declared effective periods
    are candidates (default ``current``: the ones in force now). Documents
    without declared periods are judged as without it."""
    k: int = Field(default=DOCUMENT_SEARCH_DEFAULT_K, ge=1, le=DOCUMENT_SEARCH_MAX_K)
    """Ranked top-k when ``query`` is set."""
    limit: int = Field(
        default=DOCUMENT_SEARCH_DEFAULT_LIMIT, ge=1, le=DOCUMENT_SEARCH_MAX_LIMIT
    )
    """Browse page size when ``query`` is omitted."""
    cursor: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def cursor_pages_filters_only(self) -> Self:
        """A ranked query has no stable order to page, so it takes no cursor."""
        if self.query is not None and self.cursor is not None:
            raise ValueError("cursor pages filter-only searches; drop query or cursor")
        return self


class DocumentSearchPerson(BaseModel):
    """One author or recipient as the document declares them."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str | None = None
    address: str | None = None


class MatchingEdition(BaseModel):
    """One candidate edition of a periodised document that matched (D140 §3.5).

    ``version_id`` with ``representation_id`` is the ``source_open`` handle
    that opens exactly this edition.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    version_id: UUID
    version_no: int
    version_key: str | None = None
    representation_id: UUID | None = None
    effective: tuple[EffectiveInterval, ...] = ()


class DocumentSearchResult(BaseModel):
    """One matching document, described by the version it was judged by."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    version_id: UUID
    version_no: int
    status: DocumentStatus
    lineage_title: str | None = None
    tags: tuple[str, ...] = ()
    """The names of the registered tags assigned to the document (D156)."""
    file_name: str | None = None
    title: str | None = None
    source_path: str | None = None
    p3_path: str | None = Field(
        default=None,
        description=(
            "Relative corpus folder only for the served selected version with a "
            "matching nullable publication marker. Null for historical, raw-only, "
            "unpublished, updating or failed publications. Type/topic/title changes "
            "move it: re-resolve by doc_id; only the folder suffix is stable. "
            "Retain version_id and representation_id for exact source identity."
        ),
    )
    served_version: bool = Field(
        default=True,
        description="Whether version_id is served, independently of corpus publication.",
    )
    representation_id: UUID | None = None
    """The judged version's current reading; with ``version_id`` it opens
    exactly the version described."""
    effective: tuple[EffectiveInterval, ...] = ()
    """The judged version's in-force intervals, when the document declares
    effective periods."""
    matching_editions: tuple[MatchingEdition, ...] = ()
    """Every candidate edition that matched, by effective start, for a
    document with declared effective periods."""
    family: str
    created_at: datetime | None = None
    modified_at: datetime | None = None
    language: str | None = None
    thread_ref: str | None = None
    authors: tuple[DocumentSearchPerson, ...] = ()
    recipients: tuple[DocumentSearchPerson, ...] = ()
    extra: dict[str, JsonValue] = Field(default_factory=dict)
    overview: str | None = None
    other_matching_version_ids: tuple[UUID, ...] = ()
    matched_by: tuple[Literal["name", "content"], ...] = ()
    score: float | None = None
    archived_at: datetime | None = None
    """When the document was archived (D159); returned only with
    ``filters.include_archived``."""


class DocumentPeopleMatch(BaseModel):
    """One distinct person an authors/recipients filter matched."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    role: Literal["author", "recipient"]
    name: str | None = None
    address: str | None = None
    documents: int = Field(ge=0)


class DocumentSearchPage(BaseModel):
    """A page of ``search_documents`` results."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    documents: tuple[DocumentSearchResult, ...]
    next_cursor: str | None = None
    """Browse mode only; null at the end. Ranked mode always leaves this null."""
    truncated: bool = False
    """Ranked mode: true when more than ``k`` documents matched."""
    as_of: datetime
    people_matched: tuple[DocumentPeopleMatch, ...] = ()
    scope_pending: ScopePending | None = None
    """D140 §3.7: examined documents whose edition in force for ``time`` is
    still processing, so "nothing in force" can be told from "not ready"."""


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=4096)
    k: int = Field(default=10, ge=1, le=400)
    channel: Literal["semantic", "bm25"] = "semantic"
    documents: DocumentSearchFilters | None = None
    """D134: only results found in a document version matching these
    general-metadata filters (the ``search_documents`` filters), applied before
    the top-k; returned claims still cite their origin."""
    time: ReadTime | None = None
    """D140 §3.1: only text in force for this scope (default ``current``).
    Documents without declared effective periods read their served version
    under every mode; a claim of a document with declared periods returns its
    occurrence in each selected version."""


ADJACENT_CHUNKS_MIN_WINDOW: Final = 1
ADJACENT_CHUNKS_MAX_WINDOW: Final = 2


class AdjacentChunksRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_id: UUID
    window: int = Field(
        default=1, ge=ADJACENT_CHUNKS_MIN_WINDOW, le=ADJACENT_CHUNKS_MAX_WINDOW
    )


SECTION_HISTORY_DEFAULT_LIMIT: Final = 50
SECTION_HISTORY_MAX_LIMIT: Final = 200
SECTION_KEY_MAX_LEN: Final = 200


class SectionHistoryRequest(BaseModel):
    """One ``section_history`` call (D140 §6.2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    section_key: str = Field(
        min_length=1, max_length=SECTION_KEY_MAX_LEN, pattern=r"^[A-Za-z0-9_.:/-]+$"
    )
    time: ReadTime = HistoryReadTime()
    limit: int = Field(
        default=SECTION_HISTORY_DEFAULT_LIMIT, ge=1, le=SECTION_HISTORY_MAX_LIMIT
    )
    cursor: str | None = Field(default=None, min_length=1)


class SectionHistorySection(BaseModel):
    """The keyed section as one version holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    section_id: UUID
    node_path: str
    title: str | None = None
    own_content_hash: str
    subtree_content_hash: str
    changed: bool | None = None
    """Subtree hash differs from the previous row that held the key; null
    when no earlier row held it."""
    own_changed: bool | None = None
    """Own-block hash differs from the previous row that held the key."""
    first_chunk_ids: tuple[UUID, ...] = ()
    """Chunks of the version's current representation holding the section's
    first block."""


class SectionHistoryRow(BaseModel):
    """One selected version of the lineage and what it holds under the key.

    ``status``: ``present`` (``section`` is set), ``absent`` (the version is
    indexed and lacks the key — a removed section), ``not_indexed`` (its
    sections predate section keys and are not backfilled yet, so absence
    cannot be told) or ``processing`` (the version is not readable yet).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    version_id: UUID
    version_no: int
    version_key: str | None = None
    effective: tuple[EffectiveInterval, ...] = ()
    status: Literal["present", "absent", "not_indexed", "processing"]
    section: SectionHistorySection | None = None


class SectionAmendment(BaseModel):
    """One live ``amends`` reference that targets the keyed section."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    crossref_id: UUID
    from_doc_id: UUID
    from_version_id: UUID
    from_section_key: str | None = None
    source_label: str | None = None
    binding: Literal["floating", "pinned"]
    to_version_key: str | None = None
    change_effective_from: datetime | None = None
    change_date_known: bool


class SectionHistoryPage(BaseModel):
    """A page of ``section_history`` rows.

    Rows are ordered by effective start for a lineage with declared effective
    periods (``periodised``) and by ``version_no`` otherwise. ``amendments``
    is filled on the first page only. ``next_cursor`` pins ``evaluated_at``
    and ``believed_at`` for the following pages; null exactly at the end.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    section_key: str
    periodised: bool
    rows: tuple[SectionHistoryRow, ...]
    amendments: tuple[SectionAmendment, ...] = ()
    next_cursor: str | None = None
    evaluated_at: datetime
    believed_at: datetime


# ---------------------------------------------------------------------------
# Section-level references (D140 §6)
# ---------------------------------------------------------------------------

REFERENCES_BODY_MAX_BYTES: Final = 64 * 1024 * 1024
"""Largest NDJSON reference set one PUT accepts (D140 §6.3): about 15 times
the largest version measured on the motivating corpus. Larger is ``413``."""

REFERENCE_CONTEXT_MAX_LEN: Final = 2000
REFERENCE_SOURCE_LABEL_MAX_LEN: Final = 200
REFERENCE_ERRORS_MAX: Final = 100
"""Most ``{item, field, reason}`` errors a rejected generation records."""

DOCUMENT_REFERENCES_DEFAULT_LIMIT: Final = 50
DOCUMENT_REFERENCES_MAX_LIMIT: Final = 200
DOCUMENT_REFERENCES_MAX_DESCENDANT_KEYS: Final = 1000
"""Most section keys one ``document_references`` call resolves a section to
(the section and its descendants); beyond it the call is ``too_broad``."""

ReferenceKind: TypeAlias = Literal[
    "cites", "links_to", "attaches", "replies_to", "refers_to", "amends", "implements"
]
ReferenceBinding: TypeAlias = Literal["floating", "pinned"]
ReferenceOrigin: TypeAlias = Literal["supplied", "extracted"]
SectionKey: TypeAlias = Annotated[
    str,
    Field(min_length=1, max_length=SECTION_KEY_MAX_LEN, pattern=r"^[A-Za-z0-9_.:/-]+$"),
]


class ReferenceTarget(BaseModel):
    """The document a supplied reference points at, named by its source identity.

    ``source_kind``/``source_ref`` are the target lineage's identity (the
    values it was or will be ingested with), so a reference may name a
    document that is not ingested yet. ``version_key`` pins one version
    (with ``binding = pinned``); ``section_key`` names a section, else the
    whole document.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    source_kind: str = Field(min_length=1, max_length=128)
    source_ref: str = Field(min_length=1, max_length=512)
    version_key: str | None = Field(default=None, min_length=1, max_length=512)
    section_key: SectionKey | None = None


class ReferenceInput(BaseModel):
    """One line of a supplied NDJSON reference set (D140 §6.3).

    ``from_section_key`` is the section of the source version the reference
    is made from (omitted: the whole document). A ``pinned`` reference names
    the target's ``version_key``. ``amends`` must say whether its date is
    known: ``change_date_known = true`` with ``change_effective_from``, or
    ``false`` without it; other kinds carry neither.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: ReferenceKind
    from_section_key: SectionKey | None = None
    target: ReferenceTarget
    binding: ReferenceBinding = "floating"
    change_effective_from: UTCInstant | None = None
    change_date_known: bool | None = None
    source_label: str | None = Field(
        default=None, min_length=1, max_length=REFERENCE_SOURCE_LABEL_MAX_LEN
    )
    context: str | None = Field(
        default=None, min_length=1, max_length=REFERENCE_CONTEXT_MAX_LEN
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.binding == "pinned" and self.target.version_key is None:
            raise ValueError("a pinned reference requires target.version_key")
        if self.kind == "amends":
            if self.change_date_known is None:
                raise ValueError("an amends reference requires change_date_known")
            if self.change_date_known and self.change_effective_from is None:
                raise ValueError(
                    "change_date_known=true requires change_effective_from"
                )
            if not self.change_date_known and self.change_effective_from is not None:
                raise ValueError(
                    "change_date_known=false forbids change_effective_from"
                )
        elif (
            self.change_date_known is not None or self.change_effective_from is not None
        ):
            raise ValueError(
                "change_date_known and change_effective_from apply only to amends"
            )
        return self


class ReferenceItemError(BaseModel):
    """Why one item of a reference set was rejected."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    item: int = Field(ge=1)
    """The item's 1-based position in the set."""
    field: str
    reason: str


ReferenceGenerationStatus: TypeAlias = Literal[
    "pending", "active", "rejected", "superseded"
]


class ReferenceGeneration(BaseModel):
    """One production of a version's references (D140 §6.1).

    Rows of a generation are visible only while it is ``active``; a version
    has at most one active generation per origin. A supplied generation is
    ``pending`` until the E0 crossref worker validates and activates it,
    ``rejected`` (with ``errors``) when it names an unknown source section,
    and ``superseded`` once a later PUT or generation replaced it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    generation_id: UUID
    doc_id: UUID
    version_id: UUID
    origin: ReferenceOrigin
    status: ReferenceGenerationStatus
    request_seq: int | None = None
    input_hash: str
    item_count: int | None = None
    representation_id: UUID | None = None
    crossref_version: str | None = None
    errors: tuple[ReferenceItemError, ...] = ()
    created_at: datetime
    activated_at: datetime | None = None


class ReferencesSet(BaseModel):
    """What one ``PUT …/references`` did.

    ``outcome``: ``created`` — a new generation was recorded (``pending``,
    or ``rejected`` when the version's structure already showed an unknown
    source section); ``unchanged`` — the body equals the version's current
    intent (a retry); ``pending_cancelled`` — the body equals the active
    set, so the newer pending generation was cancelled. ``generation`` is
    the generation the caller's intent now names.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    version_id: UUID
    outcome: Literal["created", "unchanged", "pending_cancelled"]
    generation: ReferenceGeneration


class ReferenceGenerations(BaseModel):
    """A version's reference generations, newest first."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    version_id: UUID
    generations: tuple[ReferenceGeneration, ...]


class DocumentReferencesRequest(BaseModel):
    """One ``document_references`` call (D140 §6.2).

    Exactly one of ``chunk_id`` (the chunk's version and section are the
    source) or ``doc_id`` (with an optional ``section_key``). ``time``
    selects source versions; omitted, it is ``current`` — except with a
    ``chunk_id``, where it is the chunk version's in-force time up to now.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    chunk_id: UUID | None = None
    doc_id: UUID | None = None
    section_key: SectionKey | None = None
    direction: Literal["outgoing", "incoming", "both"] = "both"
    kinds: tuple[ReferenceKind, ...] | None = Field(
        default=None, min_length=1, max_length=7
    )
    time: ReadTime | None = None
    limit: int = Field(
        default=DOCUMENT_REFERENCES_DEFAULT_LIMIT,
        ge=1,
        le=DOCUMENT_REFERENCES_MAX_LIMIT,
    )
    cursor: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.chunk_id is None) == (self.doc_id is None):
            raise ValueError("give exactly one of chunk_id or doc_id")
        if self.section_key is not None and self.doc_id is None:
            raise ValueError("section_key requires doc_id")
        return self


class ReferenceWindow(BaseModel):
    """A time window: from ``from`` (inclusive; null = unbounded) to ``until``.

    ``until`` is exclusive unless ``until_inclusive`` (an instant window has
    ``from == until`` and ``until_inclusive = true``); null is unbounded.
    """

    model_config = ConfigDict(
        frozen=True, extra="forbid", populate_by_name=True, serialize_by_alias=True
    )
    from_: datetime | None = Field(
        validation_alias=AliasChoices("from", "from_"), serialization_alias="from"
    )
    until: datetime | None = None
    until_inclusive: bool = False


class NamedReferenceTarget(BaseModel):
    """The target exactly as the source names it (source content)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    source_kind: str | None = None
    source_ref: str | None = None
    version_key: str | None = None
    section_key: str | None = None


class DocumentReferenceSource(BaseModel):
    """The source side of one reference row."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    version_id: UUID
    version_key: str | None = None
    section_key: str | None = None
    section_title: str | None = None
    window: ReferenceWindow
    """The source window: the source version's in-force time inside the
    query window."""


class DocumentReferenceTarget(BaseModel):
    """The resolved target side of one reference row.

    Only what the row's status allows is set: the lineage for
    ``target_not_in_force`` and ``pinned_version_unavailable``; the version
    and ``applies_during`` for ``target_processing``; the section and its
    first chunks for ``resolved``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    version_id: UUID | None = None
    version_key: str | None = None
    representation_id: UUID | None = None
    section_key: str | None = None
    section_title: str | None = None
    first_chunk_ids: tuple[UUID, ...] = ()
    effective: tuple[EffectiveInterval, ...] = ()
    """The target version's own in-force intervals."""
    applies_during: ReferenceWindow | None = None
    concurrent: bool = False
    """Another target version of this reference applies during an
    overlapping window (overlapping declarations, or a point query that
    found two versions in force)."""


DocumentReferenceStatus: TypeAlias = Literal[
    "resolved",
    "target_processing",
    "target_unavailable",
    "target_not_in_force",
    "section_not_in_version",
    "section_not_indexed",
    "pinned_version_unavailable",
]


class DocumentReference(BaseModel):
    """One reference, resolved against one source window and target version."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    direction: Literal["outgoing", "incoming"]
    crossref_id: UUID
    kind: ReferenceKind
    origin: ReferenceOrigin
    binding: ReferenceBinding
    source_label: str | None = None
    context: str | None = None
    change_effective_from: datetime | None = None
    change_date_known: bool | None = None
    source: DocumentReferenceSource
    named_target: NamedReferenceTarget
    status: DocumentReferenceStatus
    target: DocumentReferenceTarget | None = None


class DocumentReferencesTooBroad(BaseModel):
    """The section resolves to more descendant keys than one call follows."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    reason: Literal["too_broad"] = "too_broad"
    descendant_keys: int
    limit: int = DOCUMENT_REFERENCES_MAX_DESCENDANT_KEYS
    explanation: str


class DocumentReferencesPage(BaseModel):
    """A page of ``document_references`` rows.

    Ordered by direction (outgoing first), source document, source version,
    reference, window start and target version. ``next_cursor`` pins
    ``evaluated_at`` and ``believed_at``; a page may be short when the scan
    bound was reached and still carry a non-null ``next_cursor``. Null means
    the end. ``too_broad`` is set (and ``rows`` empty) when the section has
    too many descendant keys.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    rows: tuple[DocumentReference, ...]
    next_cursor: str | None = None
    evaluated_at: datetime
    believed_at: datetime
    too_broad: DocumentReferencesTooBroad | None = None


class ReadinessRequirements(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    pipeline: bool
    p1: bool
    live_graph: bool
    p3: bool


class CapabilityReadiness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    required: bool
    ready: bool
    checked_at: datetime
    reason: str
    version: str | None = Field(
        default=None,
        description="For p3, the export digest of one ready requested version; null for multiple versions or incomplete publication.",
    )
    built_at: datetime | None = Field(
        default=None,
        description="Null for p3: the live corpus has no global build time.",
    )
    published_at: datetime | None = Field(
        default=None,
        description="Null for p3: the live corpus has no global publication time.",
    )


class PipelineReadinessReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ready: bool
    versions: tuple[VersionPipelineReadiness, ...]
    capabilities: dict[
        Literal["pipeline", "p1", "live_graph", "p3"], CapabilityReadiness
    ]
    document_binding_generation: str | None = Field(default=None)
    model_bindings: dict[str, str] = Field(default_factory=dict)
    build_revision: str = Field(default="")


class ProcessingLayer(StrEnum):
    """The three processing layers a request may read (D143).

    ``sources`` (documents, sections, chunks) is always processed; ``claims``
    and ``facts`` can be switched off per deployment.
    """

    SOURCES = "sources"
    CLAIMS = "claims"
    FACTS = "facts"


ProcessingLayerState: TypeAlias = Literal["enabled", "backfilling", "disabled"]


class ProcessingLayerStates(BaseModel):
    """What ``GET /processing-layers`` reports for the two switchable layers.

    ``backfilling`` means the layer is enabled but some versions processed
    while it was off have not been processed by it yet.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    claims: ProcessingLayerState
    facts: ProcessingLayerState


class DeploymentBuildInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    build_revision: str = Field(default="")
    model_bindings: dict[str, str] = Field(default_factory=dict)
    document_binding_generation: str | None = Field(default=None)
    # Catalogue tool name -> tool_version for every memory tool this deployment
    # serves (D136). A host renders a tool only at an equal version.
    tools: dict[str, int] = Field(default_factory=dict)


class ConnectorCreate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: str = Field(min_length=1)
    name: str = Field(min_length=1)
    configuration: dict[str, JsonValue] = Field(default_factory=dict)
    credential_ref: str | None = None

    @model_validator(mode="after")
    def _credentials_are_references(self) -> Self:
        secret_key = _find_secret_key(self.configuration)
        if secret_key is not None:
            raise ValueError(
                f"configuration field {secret_key!r} looks like a credential;"
                " store it deployment-side and use credential_ref"
            )
        return self


class ConnectorDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    connector_id: UUID
    kind: str
    name: str
    status: Literal["active", "paused", "error"]
    configuration: dict[str, JsonValue] = Field(default_factory=dict)
    credential_ref: str | None = None
    message: str | None = None


class IngestedVersion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    deployment_id: UUID
    doc_id: UUID
    version_id: UUID
    content_hash: str
    created: bool
    # The engine always sets these three. They default to None only so this
    # client still parses receipts from released engines that predate them
    # (the client-vs-engine compatibility matrix).
    mime: str | None = None
    """The MIME type recorded for these bytes, which conversion uses."""
    title: str | None = None
    """The document's title. Set by the first ingest of the lineage."""
    versioning_mode: Literal["snapshot", "living"] | None = None
    """The lineage's versioning mode. Set by the first ingest of the lineage."""
    parked: Literal["no_route"] | None = None
    """``no_route`` when conversion is parked waiting for a route for this MIME type.

    The original is stored, but it is not converted, searched or extracted
    until an operator adds a conversion route and releases the parked work.
    ``None`` means only that it is not parked for ``no_route``; processing
    state comes from readiness."""
    version_key: str | None = None
    """The version's caller-chosen key (D140), ``None`` when it has none."""
    processing: ProcessingLevel | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """Effective D185 per-file processing level (None for legacy pre-D185 rows)."""
    processing_admission: Literal["not_required", "pending"] = Field(
        default="not_required", exclude=True
    )
    byte_size: int | None = Field(default=None, exclude=True)
    opaque_lineage_id: str | None = Field(default=None, exclude=True)
    opaque_source_version_id: str | None = Field(default=None, exclude=True)
    storage_registration_id: UUID | None = Field(default=None, exclude=True)
    registered_at: datetime | None = Field(default=None, exclude=True)


# ---------------------------------------------------------------------------
# Envelope & Retrieval Models (D48/D49/D54)
# ---------------------------------------------------------------------------


class Grain(StrEnum):
    FACT = "fact"
    EVIDENCE = "evidence"
    COMPILED = "compiled"
    COMPOSITE = "composite"


class NegativeKind(StrEnum):
    UNKNOWN_ENTITY = "unknown_entity"
    KNOWN_EMPTY = "known_empty"
    BOUNDARY = "boundary"


class IdentityRegime(StrEnum):
    CURRENT = "current"
    AS_OF = "as_of"


class CurrentTemporalScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["current"] = "current"
    evaluated_at: UTCDateTime
    believed_at: UTCDateTime
    identity_regime: IdentityRegime = IdentityRegime.CURRENT


class AtTemporalScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["at"] = "at"
    at: UTCDateTime
    evaluated_at: UTCDateTime
    believed_at: UTCDateTime
    identity_regime: IdentityRegime = IdentityRegime.CURRENT


class OverlapTemporalScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["overlap"] = "overlap"
    from_: UTCDateTime = Field(alias="from")
    to: UTCDateTime
    evaluated_at: UTCDateTime
    believed_at: UTCDateTime
    identity_regime: IdentityRegime = IdentityRegime.CURRENT

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.to < self.from_:
            raise ValueError("temporal scope 'to' must be at or after 'from'")
        return self


class HistoryTemporalScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["history"] = "history"
    evaluated_at: UTCDateTime
    believed_at: UTCDateTime
    identity_regime: IdentityRegime = IdentityRegime.CURRENT


class AsOfTemporalScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["as_of"] = "as_of"
    valid_at: UTCDateTime
    evaluated_at: UTCDateTime
    believed_at: UTCDateTime
    identity_regime: IdentityRegime = IdentityRegime.CURRENT


TemporalScope = Annotated[
    CurrentTemporalScope
    | AtTemporalScope
    | OverlapTemporalScope
    | HistoryTemporalScope
    | AsOfTemporalScope,
    Field(discriminator="mode"),
]


def current_temporal_scope(
    *, evaluated_at: datetime | None = None
) -> CurrentTemporalScope:
    instant = evaluated_at or datetime.now(UTC)
    return CurrentTemporalScope(evaluated_at=instant, believed_at=instant)


class FactSupport(StrEnum):
    CURRENT = "current"
    WITHDRAWN = "withdrawn"


class ClaimValidPrecision(StrEnum):
    """How narrow an author's stated validity window was (D48)."""

    UNKNOWN = "unknown"
    INSTANT = "instant"
    DAY = "day"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"
    OPEN = "open"


class TemporalMatch(StrEnum):
    """Whether a fact definitely or possibly overlapped the query window."""

    CONFIRMED = "confirmed"
    POSSIBLE = "possible"


class Negative(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: NegativeKind
    explanation: Annotated[str, Field(min_length=1)]
    workaround: str | None = None


class Validity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    valid_from: UTCDateTime | None
    valid_until: UTCDateTime | None
    valid_precision: ClaimValidPrecision = ClaimValidPrecision.UNKNOWN
    ingested_at: UTCDateTime
    invalidated_at: UTCDateTime | None


class KFreshness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    compiled_at: UTCDateTime | None = None
    stale: bool = False
    open_flags: int = Field(default=0, ge=0)


SCOPE_PENDING_MAX_DOC_IDS: Final = 50


class ScopePending(BaseModel):
    """Documents whose in-force text for the scope is still processing (D140 §3.7)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_ids: tuple[UUID, ...] = Field(max_length=SCOPE_PENDING_MAX_DOC_IDS)
    count: int = Field(ge=0)
    #: D142 §8.6: false when a probe nomination stopped on a work bound; the
    #: count is then a lower bound.
    complete: bool = True


class Freshness(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    pg_live_ts: UTCDateTime
    p1_written_inline: bool = True
    p1_believed_at_horizon: UTCDateTime | None = None
    k: KFreshness | None = None
    scope_pending: ScopePending | None = None


class EntityCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    entity_id: UUID
    canonical_name: str
    tier: str
    context_hits: int = 0


class CoMember(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    fact_id: UUID
    label: str
    evidence_count: int
    validity: Validity
    in_documents_filter: bool | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """Under a ``documents`` filter only (D156 §4.4)."""


class Contradiction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    group_id: UUID
    co_members: tuple[CoMember, ...] = ()
    returned: int = Field(ge=0)
    total: int = Field(ge=0)


class FactResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    fact_id: UUID
    kind: str
    label: str
    evidence_count: int
    validity: Validity
    temporal_match: TemporalMatch = TemporalMatch.POSSIBLE
    contradiction_group: UUID | None = None
    contradiction: Contradiction | None = None
    support: FactSupport = FactSupport.CURRENT


class EvidenceSpan(BaseModel):
    """One half-open supporting range on the selected occurrence (D119)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)

    @model_validator(mode="after")
    def _end_after_start(self) -> Self:
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be greater than char_start")
        return self


class ClaimOccurrence(BaseModel):
    """Where a claim occurs in one selected version (D140 §3.4)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    chunk_id: UUID
    version_id: UUID
    representation_id: UUID
    char_start: int
    char_end: int
    evidence_spans: tuple[EvidenceSpan, ...] = ()
    source_locators: JsonValue = None
    effective: tuple[EffectiveInterval, ...] = ()
    served_version: bool = True


class EvidenceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    claim_id: UUID
    doc_id: UUID
    chunk_id: UUID
    claim_text: str
    source_span: str
    char_start: int
    char_end: int
    evidence_spans: tuple[EvidenceSpan, ...] = ()
    is_attributed: bool
    is_current_testimony: bool
    asserted_at: UTCDateTime | None = None
    claim_valid_from: UTCDateTime | None = None
    claim_valid_until: UTCDateTime | None = None
    claim_valid_precision: str = "unknown"
    claim_valid_kind: str | None = None
    document_title: str | None = None
    source_kind: str | None = None
    corroboration_count: int | None = Field(default=None, ge=1)
    grouped_claim_ids: tuple[UUID, ...] = ()
    version_id: UUID | None = None
    """For a document with declared effective periods read under a time
    scope: the selected version the coordinates above belong to."""
    representation_id: UUID | None = None
    effective: tuple[EffectiveInterval, ...] = ()
    occurrences: tuple[ClaimOccurrence, ...] = ()
    """One occurrence per selected version, by effective start; the first
    is the one the top-level coordinates describe."""
    archived: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    """True for a claim or passage of an archived document (D159), which only
    ``documents.include_archived`` returns; absent otherwise."""


class FactEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    fact_kind: Literal["relation", "observation"]
    fact_id: UUID
    claim_id: UUID
    stance: Literal["supports", "contradicts"]
    in_documents_filter: bool | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """Under a ``documents`` filter only: whether the claim's document matches
    it (D156 §4.4)."""


class EvidenceTotal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    fact_kind: Literal["relation", "observation"]
    fact_id: UUID
    stance: Literal["supports", "contradicts"]
    returned: int = Field(ge=0)
    total: int = Field(ge=0)
    in_documents_filter_total: int | None = Field(
        default=None, ge=0, exclude_if=lambda value: value is None
    )
    """Under a ``documents`` filter only: lineages matching it (D156 §4.4)."""

    @model_validator(mode="after")
    def _returned_does_not_exceed_total(self) -> Self:
        if self.returned > self.total:
            raise ValueError("returned evidence cannot exceed its exact total")
        if (
            self.in_documents_filter_total is not None
            and self.in_documents_filter_total > self.total
        ):
            raise ValueError("matching evidence cannot exceed its exact total")
        return self


class ChunkEvidenceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    chunk_id: UUID
    doc_id: UUID
    version_id: UUID
    representation_id: UUID
    chunk_text: str
    context_prefix: str | None = None
    char_start: int
    char_end: int
    section_role: str | None
    document_title: str | None = None
    source_kind: str
    source_modified_at: UTCDateTime | None = None
    published_at: UTCDateTime | None = None
    effective: tuple[EffectiveInterval, ...] = ()
    """The version's in-force intervals, when its document declares
    effective periods (D140 §3.7)."""
    served_version: bool = True
    """Whether the chunk's version is its document's served version."""
    archived: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    """True for a claim or passage of an archived document (D159), which only
    ``documents.include_archived`` returns; absent otherwise."""


class SourceRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: UUID
    title: str | None
    source_kind: str
    markdown_uri: str | None
    mention_count: int | None = Field(default=None, ge=0)
    first_mentioned_at: UTCDateTime | None = None
    last_mentioned_at: UTCDateTime | None = None


class TranscriptEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    subject_kind: str
    outcome: str
    method: str
    confidence: float | None
    related_id: UUID | None
    decided_by: str
    decided_at: UTCDateTime
    features: dict[str, object] | None


class GraphNode(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    entity_id: UUID
    name: str
    hops: int = Field(ge=0)


class GraphEdge(BaseModel):
    """One traversed relation; on a citation path, a document reference.

    ``bindings`` and ``source_labels`` are the distinct, sorted ``binding`` and
    non-null ``source_label`` values of the references a citation edge stands
    for. Both are empty on entity edges.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    relation_id: UUID
    subject_id: UUID
    object_id: UUID
    predicate: str
    fact: str | None
    evidence_count: int
    valid_from: UTCDateTime | None
    valid_until: UTCDateTime | None
    valid_precision: ClaimValidPrecision = ClaimValidPrecision.UNKNOWN
    ingested_at: UTCDateTime | None
    invalidated_at: UTCDateTime | None
    support: FactSupport = FactSupport.CURRENT
    bindings: tuple[ReferenceBinding, ...] = ()
    source_labels: tuple[str, ...] = ()


class GraphPath(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    length: int = Field(ge=1)
    nodes: tuple[GraphNode, ...] = Field(min_length=2)
    edges: tuple[GraphEdge, ...] = Field(min_length=1)


class RankedItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    item_id: UUID
    score: float
    signals: dict[str, float] = Field(default_factory=dict)


class ChangeRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: str
    change: str
    id: UUID
    label: str | None
    at: UTCDateTime


class AggregateBucket(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    key: str | None
    count: int = Field(ge=0)
    entity_id: UUID | None = None


class AggregateReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    form: str
    buckets: tuple[AggregateBucket, ...] = ()
    total: int = Field(ge=0)
    bounded_by: str | None = None


class PageRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    artifact_id: UUID
    page_kind: str
    git_path: str | None
    page_summary: str | None
    last_compiled_at: UTCDateTime | None
    status: str
    stale: bool = False
    open_review_flags: int = Field(default=0, ge=0)
    redaction_required: bool = False


class ScanRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: str
    id: UUID
    label: str | None
    at: UTCDateTime | None = None


class Truncation(BaseModel):
    """Disclosure that a ranked or safety cap applied (D154)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    truncated: bool
    returned: int = Field(ge=0)
    estimated_total: int = Field(ge=0)
    total_is_exact: bool = True
    reason: str | None = None


class Envelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    grain: Grain
    temporal_scope: TemporalScope
    entities: tuple[EntityCandidate, ...] = ()
    facts: tuple[FactResult, ...] = ()
    evidence: tuple[EvidenceResult, ...] = ()
    fact_evidence: tuple[FactEvidence, ...] = ()
    evidence_totals: tuple[EvidenceTotal, ...] = ()
    chunks: tuple[ChunkEvidenceResult, ...] = ()
    sources: tuple[SourceRecord, ...] = ()
    transcript: tuple[TranscriptEntry, ...] = ()
    nodes: tuple[GraphNode, ...] = ()
    paths: tuple[GraphPath, ...] = ()
    edges: tuple[GraphEdge, ...] = ()
    ranking: tuple[RankedItem, ...] = ()
    changes: tuple[ChangeRecord, ...] = ()
    aggregate: AggregateReport | None = None
    pages: tuple[PageRef, ...] = ()
    freshness: Freshness
    truncation: Truncation | None = None
    next_cursor: str | None = None
    """Browse / graph paging token; null exactly at the end (D154)."""
    dropped_by_hydration: int = 0
    excluded_unstamped: int = Field(default=0, ge=0)
    negative: Negative | None = None


class ContextBundleV2(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    contract: Literal["ContextBundle/v2"] = "ContextBundle/v2"
    claims_and_sources: Envelope
    facts: Envelope

    @model_validator(mode="after")
    def _child_grains_are_exact(self) -> Self:
        if self.claims_and_sources.grain is not Grain.EVIDENCE:
            raise ValueError("ContextBundle claims_and_sources must be evidence grain")
        if self.facts.grain is not Grain.FACT:
            raise ValueError("ContextBundle facts must be fact grain")
        return self


# ---------------------------------------------------------------------------
# Query Result Wrapper
# ---------------------------------------------------------------------------


class QueryResultDict(dict[str, object]):
    """Dictionary result wrapper providing attribute access (.rows, .columns, .truncated)."""

    @property
    def rows(self) -> list[dict[str, object]]:
        val = self.get("rows", [])
        return val if isinstance(val, list) else []  # type: ignore

    @property
    def columns(self) -> list[str]:
        val = self.get("columns", [])
        return val if isinstance(val, list) else []  # type: ignore

    @property
    def truncated(self) -> bool:
        return bool(self.get("truncated", False))
