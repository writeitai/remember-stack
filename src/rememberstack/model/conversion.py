"""D38/D65 conversion-module values: converter output and its typed failures.

The generalized converter contract (media_design.md §2) is
``convert(bytes, mime) → { document.md, source_map, derived_assets[], manifest }``:
the Markdown reading, character-interval locators back into the source (§4),
the ``media/`` children the route produced, and the route's complete
self-account — component graph, coverage, and total derivation labeling (§5).
"""

from typing import Annotated
from typing import Literal
from typing import Self
from typing import Union

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

from rememberstack.model.document_metadata import DocumentMetadata
from rememberstack.model.documents import NonEmptyString
from rememberstack.model.model_provider import ProviderCallUsage

AssetName = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$")
]
"""A ``media/``-relative asset path: safe segments only, never absolute or ``..``."""


class ConversionResult(BaseModel):
    """What a converter route produced from one raw input.

    `document_md` is the clean Markdown rendering — the immutable coordinate
    system everything downstream references by offset (D57). `source_map`
    connects its character intervals back to source locators (None when the
    route genuinely has no mapping, e.g. identity passthrough), and
    `derived_assets` are the `media/` children captured at convert time.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_md: str
    manifest: "ConverterManifest"
    source_map: tuple["SourceMapEntry", ...] | None = None
    derived_assets: tuple["DerivedAsset", ...] = ()
    warnings: tuple[str, ...] = ()
    usage_events: tuple["ConverterUsageEvent", ...] = ()
    """Provider-reported accounting, one event per billable call the route
    made — the convert worker meters each into the cost ledger under a
    deterministic key. Empty for local routes."""
    metadata: DocumentMetadata | None = None
    """The general metadata the route read from the file (D134): title,
    people, dates, language, thread. None when the route reads none."""
    ocr_page_text: tuple[tuple[int, str], ...] | None = Field(
        default=None, exclude=True, repr=False
    )
    """Private converter text by PDF page, before generated blank-page labels.
    Blank text is evidence for an examined page. An absent page is a gap."""


class FileHints(BaseModel):
    """What a converter may know about the file besides its bytes (D138).

    Read from the version's D134 metadata; a card names the file by them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_name: str | None
    source_path: str | None


class ConverterUsageEvent(BaseModel):
    """One billable provider call a route made while converting."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    call_key: NonEmptyString
    """Deterministic suffix distinguishing this call within the conversion
    (e.g. ``ocr``, ``asr``, ``vlm-page-3``)."""
    usage: ProviderCallUsage


class ConverterManifest(BaseModel):
    """The route's complete self-account (D65): what ran, on what, over what.

    `components` name every model/library stage with its version and where it
    executed (the D61 port record privacy audits need — `library-local` or a
    `provider:<name>` label). `coverage` states the policy applied and whether
    the whole input was represented. `derivation_ranges` label the entire
    output with how mediated each range is (§5): the labeling is total — text
    routes label everything `passthrough`/`source_expression`; a media route
    separates the model's observations from its interpretations.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    components: tuple["ManifestComponent", ...] = Field(min_length=1)
    coverage: "ConversionCoverage"
    derivation_ranges: tuple["DerivationRange", ...]
    page_dimensions: tuple["PageDimensions", ...] = ()
    """Per-page raster geometry for paged sources — what a consumer needs to
    interpret the original pixel coordinates behind normalized locators and
    to render region previews. Empty for pageless sources."""
    tracks: tuple["TimelineTrack", ...] = ()
    """The track table for multi-track media: every ``TimeLocator.track``
    identifier a route emits must be defined here, with the selected track
    marked, so time locators are interpretable (media_design §2/§4). Empty
    for sources without a timeline."""

    @model_validator(mode="after")
    def track_ids_are_unique(self) -> Self:
        """A track table with duplicate ids cannot resolve locator references."""
        identifiers = [track.id for track in self.tracks]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("timeline track ids must be unique")
        return self

    @model_validator(mode="after")
    def ranges_ascend_without_overlap(self) -> Self:
        """Derivation labels are ordered, disjoint intervals — never interleaved."""
        for previous, current in zip(
            self.derivation_ranges, self.derivation_ranges[1:], strict=False
        ):
            if current.start < previous.end:
                raise ValueError(
                    "derivation_ranges must be ascending and non-overlapping"
                )
        return self


class ManifestComponent(BaseModel):
    """One stage of the route's component graph: a model or library that ran."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: NonEmptyString
    version: NonEmptyString
    execution: str = Field(pattern=r"^(library-local|provider:[A-Za-z0-9._-]+)$")
    """Where the stage ran: ``library-local`` or ``provider:<name>`` (D61) —
    constrained so the local-versus-provider distinction privacy audits need
    can never be lost to a free-text label."""


class ConversionCoverage(BaseModel):
    """The coverage policy applied and its result — no silent caps (D65)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy: NonEmptyString
    complete: bool
    gaps: tuple[str, ...] = ()
    """Human-readable intervals/regions the route could not represent."""

    @model_validator(mode="after")
    def complete_means_no_gaps(self) -> Self:
        """A result cannot claim completeness while disclosing gaps."""
        if self.complete and self.gaps:
            raise ValueError("a complete coverage result must not list gaps")
        return self


class PageDimensions(BaseModel):
    """One page's raster geometry as the converter read it (paged sources)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page: int = Field(ge=1)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    dpi: float | None = Field(default=None, gt=0)
    unit: NonEmptyString = "px"


class TimelineTrack(BaseModel):
    """One decoded media track: what a ``TimeLocator.track`` id refers to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: NonEmptyString
    kind: Literal["audio", "video", "subtitle"]
    selected: bool
    """Whether the route read this track for the canonical timeline."""
    label: str | None = None


class DerivationRange(BaseModel):
    """One mode-homogeneous labeled interval of `document.md` (§5)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: int = Field(ge=0)
    end: int
    derivation_kind: NonEmptyString
    """The producing route stage: ``passthrough``, ``ocr``, ``asr``, …"""
    evidence_mode: Literal[
        "source_expression", "computed", "model_observation", "model_interpretation"
    ]
    """How mediated the range is: the source's own words, text a
    deterministic library derived from the source (counts, sizes, inferred
    types; D133 §4.3), or a model's observation or interpretation."""
    confidence: float | None = Field(default=None, ge=0, le=1)
    """The producing model's own confidence for this range (OCR/ASR), when it
    reports one — disclosure at whatever grain the route labeled, never a
    verdict. None means the stage does not report confidence."""

    @model_validator(mode="after")
    def interval_is_half_open(self) -> Self:
        """A labeled range covers at least one character: ``[start, end)``."""
        if self.end <= self.start:
            raise ValueError("derivation range end must exceed start")
        return self


class SourceMapEntry(BaseModel):
    """One `document.md` character interval mapped to its source locators (§4).

    A span may map to several locators (a sentence assembled across a page
    break is two); consumers render all of them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: int = Field(ge=0)
    end: int
    locators: tuple["SourceLocator", ...] = Field(min_length=1)
    region_kind: NonEmptyString | None = None
    """How the converter typed the source region it read this interval from
    (``title``, ``aside_text``, ``table``, …) — source disclosure only; block
    identity stays with the engine's own blockizer (D57)."""
    linear_source_offsets: bool = Field(
        default=False, exclude_if=lambda value: not value
    )
    """Each Markdown character has the same relative offset in one exact raw range."""

    @model_validator(mode="after")
    def interval_is_half_open(self) -> Self:
        """A mapped interval covers at least one character: ``[start, end)``."""
        if self.end <= self.start:
            raise ValueError("source map entry end must exceed start")
        if self.linear_source_offsets:
            locator = self.locators[0]
            if (
                len(self.locators) != 1
                or locator.kind != "source_range"
                or locator.precision != "exact"
                or locator.end_offset - locator.start_offset != self.end - self.start
            ):
                raise ValueError(
                    "linear source offsets require one exact equal-length range"
                )
        return self


class DerivedAsset(BaseModel):
    """One `media/` child produced at convert time (keyframe, page image, …)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: AssetName
    kind: NonEmptyString
    """What the asset is: ``page_image``, ``keyframe``, ``thumbnail``, …"""
    media_type: NonEmptyString
    content: bytes = Field(min_length=1)
    locators: tuple["SourceLocator", ...] = ()
    description: str | None = None
    """A converter- or provider-supplied caption/annotation for the asset."""


class NormalizedRegion(BaseModel):
    """An axis-aligned rectangle in `[0, 1]` coordinates, origin top-left (§4)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def rectangle_stays_inside_the_unit_square(self) -> Self:
        """The region never extends past the page/image/frame edge."""
        if self.x + self.w > 1 or self.y + self.h > 1:
            raise ValueError("normalized region must stay inside the unit square")
        return self


class PageLocator(BaseModel):
    """Evidence at a 1-based page, optionally narrowed to a region."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["page"] = "page"
    page: int = Field(ge=1)
    bbox: NormalizedRegion | None = None
    precision: Literal["page", "region"]

    @model_validator(mode="after")
    def region_precision_requires_a_bbox(self) -> Self:
        """A pointer claiming region precision must actually carry the region."""
        if self.precision == "region" and self.bbox is None:
            raise ValueError("precision 'region' requires a bbox")
        return self


class SourceRangeLocator(BaseModel):
    """Evidence at a character interval of a pageless source (HTML, email, text)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["source_range"] = "source_range"
    start_offset: int = Field(ge=0)
    end_offset: int
    precision: Literal["exact", "approximate"]

    @model_validator(mode="after")
    def interval_is_half_open(self) -> Self:
        """A source interval covers at least one unit: ``[start, end)``."""
        if self.end_offset <= self.start_offset:
            raise ValueError("source range end_offset must exceed start_offset")
        return self


class ImageRegionLocator(BaseModel):
    """Evidence at a region of a standalone image."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["image_region"] = "image_region"
    region: NormalizedRegion
    precision: Literal["image", "region"]


class TimeLocator(BaseModel):
    """Evidence at a half-open `[start_ms, end_ms)` interval of a media timeline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["time"] = "time"
    start_ms: int = Field(ge=0)
    end_ms: int
    track: str | None = None
    precision: Literal["word", "segment", "shot"]

    @model_validator(mode="after")
    def interval_is_half_open(self) -> Self:
        """A time interval covers at least one millisecond: ``[start, end)``."""
        if self.end_ms <= self.start_ms:
            raise ValueError("time locator end_ms must exceed start_ms")
        return self


class VideoRegionLocator(BaseModel):
    """Evidence at a time interval of video, optionally narrowed to a region."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["video_region"] = "video_region"
    start_ms: int = Field(ge=0)
    end_ms: int
    region: NormalizedRegion | None = None
    keyframe_asset_id: str | None = None
    precision: Literal["segment", "shot", "frame"]

    @model_validator(mode="after")
    def interval_is_half_open(self) -> Self:
        """A time interval covers at least one millisecond: ``[start, end)``."""
        if self.end_ms <= self.start_ms:
            raise ValueError("video region end_ms must exceed start_ms")
        return self


SourceLocator = Annotated[
    Union[
        PageLocator,
        SourceRangeLocator,
        ImageRegionLocator,
        TimeLocator,
        VideoRegionLocator,
    ],
    Field(discriminator="kind"),
]
"""The typed locator union (§4): every variant is precision-honest."""


class ConversionError(Exception):
    """A converter could not produce Markdown from the input bytes.

    Deterministic for given bytes, so retrying cannot help — handlers treat
    this as non-retryable and dead-letter the work with the cause chained.
    """


class ConverterLaneError(Exception):
    """A required conversion lane failed after zero or more billed attempts.

    Successful sibling lanes may already be checkpointed. `usage_events`
    carries every billed call from this invocation so the convert worker can
    meter them before retrying. A crash between the provider response and
    checkpoint persistence can repeat a call; this is not exactly-once.
    """

    def __init__(
        self,
        message: str,
        *,
        usage_events: tuple[ConverterUsageEvent, ...] = (),
        failed_call_keys: tuple[str, ...] = (),
        retryable: bool = True,
    ) -> None:
        """Retain billed attempts so the worker can attribute spend honestly."""
        super().__init__(message)
        self.usage_events = usage_events
        self.failed_call_keys = failed_call_keys
        self.retryable = retryable


class UnroutableMimeError(Exception):
    """No configured conversion route accepts the input's MIME type (D38).

    The router raises this on an exact MIME lookup miss. Convert handles it
    as configuration parking (D117), before reading raw bytes or calling a
    provider.
    """


class UnknownConverterError(Exception):
    """A configured route names a converter adapter this build does not ship."""


ConversionResult.model_rebuild()
ConverterManifest.model_rebuild()
ConversionResult.model_rebuild()
SourceMapEntry.model_rebuild()
TimelineTrack.model_rebuild()
DerivedAsset.model_rebuild()
