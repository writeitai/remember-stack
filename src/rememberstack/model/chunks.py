"""E1 chunk-layer values: packing inputs/outputs, catalog records, P1 rows (D58).

The base grid packs non-overlapping runs of whole blocks within each section.
D162 can cut a hosted passage inside a block or gap. A whole chunk keeps its
ordered block-hash identity, and a split chunk hashes its ordered fragments.
"""

from typing import Annotated
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from rememberstack.model.claims import ClaimValidPrecision
from rememberstack.model.queue import UTCDateTime

_NonEmpty = Annotated[str, Field(min_length=1)]


class SectionSpan(BaseModel):
    """One section's block range and signals, as the chunker consumes it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    section_id: UUID
    node_path: str
    role: str
    block_start: int = Field(ge=0)
    block_end: int = Field(ge=-1)
    summary: str | None = None
    title: str | None = None


class ChunkSource(BaseModel):
    """Everything the chunk stage loads about its claimed representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    doc_id: UUID
    version_id: UUID
    representation_id: UUID
    markdown_uri: str
    blocks_uri: str
    converter_name: str | None = None
    conversion_uri: _NonEmpty | None = None
    """URI of conversion.json when the representation recorded one.

    Absent (None) only for legacy rows that never stored a manifest; those
    occurrences stay unlabeled. A present URI must be loaded — missing or
    corrupt bytes are a failure, never silent passthrough.
    """
    title: str | None
    file_name: str | None = None
    """The file name recorded for this version (D134 document metadata).

    None for versions ingested before D134 recorded file names."""
    version_title: str | None = None
    """The title declared for this version (D134 document metadata), if any."""
    source_kind: str
    source_modified_at: UTCDateTime | None
    published_at: UTCDateTime | None
    language: str | None
    structurer_version: str
    sections: tuple[SectionSpan, ...]
    blockizer_version: str | None = None
    """The representation's blockizer generation (part of the D140 reuse identity)."""
    # D80 connector packaging (defaults until connectors emit typed metadata).
    source_shape: str = "document"
    channel_ref: str | None = None
    thread_ref: str | None = None
    author_ref: str | None = None
    message_ts: str | None = None

    def header_title(self) -> str | None:
        """The title the extraction header shows for this version (D134).

        A version with a recorded file name shows only the title declared
        for that version, so a renamed file is never labelled with the stem
        of the first version's file name the lineage title falls back to.
        Versions without recorded metadata keep the lineage title.
        """
        if self.file_name is not None:
            return self.version_title
        return self.title


class PackedChunk(BaseModel):
    """One section-bounded span from the base packer or the D162 splitter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ordinal: int = Field(ge=0)
    section_id: UUID
    block_start: int = Field(ge=0)
    block_end: int = Field(ge=0)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    chunk_content_hash: _NonEmpty
    token_count: int = Field(ge=0)
    extraction_eligible: bool = True
    span_kind: Literal["whole", "split"] = Field(
        default="whole", exclude_if=lambda kind: kind == "whole"
    )
    """Whether E2 runs Selection on the chunk (D133 §4.5 eligibility policy)."""


class ChunkRecord(BaseModel):
    """One chunk row for the spine ledger (text and vectors live elsewhere, D37/D8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: UUID
    deployment_id: UUID
    doc_id: UUID
    version_id: UUID
    representation_id: UUID
    section_id: UUID
    ordinal: int = Field(ge=0)
    block_start: int = Field(ge=0)
    block_end: int = Field(ge=0)
    chunk_content_hash: _NonEmpty
    extraction_input_hash: _NonEmpty
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    token_count: int = Field(ge=0)
    chunker_version: _NonEmpty
    span_kind: Literal["whole", "split"] = "whole"
    extraction_eligible: bool = True
    extraction_eligibility_version: str | None = None
    """The eligibility policy version that decided ``extraction_eligible``."""
    reuse_identity_hash: _NonEmpty
    """The date-free identity that finds the chunk's text origin (D140 §5)."""
    text_origin_at: UTCDateTime | None
    """When the chunk's words were first written in the lineage (D140 §5).

    Recorded once at creation and never recomputed; None when neither an
    eligible earlier chunk nor the version's own date is known."""


class ChunkForEmbedding(BaseModel):
    """One chunk row as the embed stage loads it (spans + signals, no body)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: UUID
    doc_id: UUID
    version_id: UUID
    ordinal: int = Field(ge=0)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    chunk_content_hash: str
    extraction_input_hash: str
    section_role: str
    section_path: str
    section_id: UUID | None = None
    """The section row the chunk was cut under — the cross-generation guard
    input for summary orientation (optional: legacy constructors omit it and
    the guard simply does not arm)."""
    section_title: str | None = None
    span_kind: Literal["whole", "split"] = "whole"
    context_prefix: str | None = None
    """Legacy free-form prefix and/or D80 location_header stamp."""
    prefixer_version: str | None = None
    location_header: str | None = None
    embedding_text_hash: str | None = None
    embedding_input_policy_version: str | None = None
    policy_generation: str | None = None
    embedding_ref: str | None = None
    embedding_version: str | None = None
    location_facts_json: str | None = None
    extraction_eligible: bool = True
    """False when the eligibility policy excludes the chunk from Selection."""
    text_origin_at: UTCDateTime | None = None
    """The recorded text origin time (D140 §5). None for a chunk whose version
    has no date and for chunks created before D140; E2 then uses the
    version's own date, exactly as before."""


class TextOriginMatch(BaseModel):
    """An earlier chunk of the lineage with the same reuse identity (D140 §5)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reuse_identity_hash: _NonEmpty
    text_origin_at: UTCDateTime
    version_no: int
    ordinal: int = Field(ge=0)


class CarryForwardSource(BaseModel):
    """A prior version's chunk whose embedding identity can be reused (D80).

    Reuse requires matching embedding_text_hash, policy_generation, and
    embedder generation — not content hash alone when location participates.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: UUID
    location_header: str | None = None
    embedding_text_hash: str
    policy_generation: str
    context_prefix: str | None = None
    """Legacy alias for location_header when migrating older rows."""


class EmbeddingUpdate(BaseModel):
    """The embed stage's write-back onto one chunk row (D80 stamps)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: UUID
    embedding_ref: _NonEmpty
    embedding_version: _NonEmpty
    location_header: str | None = None
    embedding_text_hash: _NonEmpty
    embedding_input_policy_version: _NonEmpty
    policy_generation: _NonEmpty
    location_facts_json: str | None = None
    # Legacy columns kept for transition / older readers.
    context_prefix: str | None = None
    prefixer_version: str | None = None


class ContextPrefix(BaseModel):
    """Legacy structured response of the E1 context-prefix LLM call (retired default)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prefix: _NonEmpty


class P1ChunkRow(BaseModel):
    """One P1 chunk row: lexical text and an optional semantic vector (D8/D80).

    Generation-safe key is ``(chunk_id, policy_generation, embedder_generation)``.
    Legacy constructors may omit D80 fields; production E1 always stamps them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: UUID
    deployment_id: UUID
    doc_id: UUID
    version_id: UUID
    section_role: str
    text: _NonEmpty
    vector: Annotated[tuple[float, ...], Field(min_length=1)] | None
    policy_generation: str = "legacy"
    embedder_generation: str = "legacy"
    embedding_text_hash: str = ""
    source_kind: str = "unknown"
    source_shape: str = "document"


class P1ChunkText(BaseModel):
    """The text-bearing part of one nominated P1 chunk row.

    The query engine confirms the UUID and source coordinate against Postgres
    before this projection text can enter an evidence envelope (D48).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: UUID
    section_role: str | None
    indexed_text: _NonEmpty


class ChunkSourceNotFoundError(Exception):
    """The chunk stage referenced a representation the spine does not know."""


class P1ClaimRow(BaseModel):
    """One row of the P1 claims channel: the needle index (D8/D58).

    `is_current_testimony` is the scalar the DEFAULT claims channel filters
    on (retrieval §5): current-testimony-only unless an explicit historical
    query asks otherwise.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: UUID
    deployment_id: UUID
    doc_id: UUID
    chunk_id: UUID
    text: Annotated[str, Field(min_length=1)]
    is_current_testimony: bool
    is_attributed: bool
    vector: Annotated[tuple[float, ...], Field(min_length=1)]


class P1FactRow(BaseModel):
    """One fact label plus rebuildable D87 pre-ranking eligibility metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact_id: UUID
    deployment_id: UUID
    kind: Annotated[str, Field(min_length=1)]  # relation | observation
    label: Annotated[str, Field(min_length=1)]
    status: Annotated[str, Field(min_length=1)]  # active | invalidated
    valid_from: UTCDateTime | None
    valid_until: UTCDateTime | None
    valid_precision: ClaimValidPrecision = ClaimValidPrecision.UNKNOWN
    ingested_at: UTCDateTime
    invalidated_at: UTCDateTime | None
    vector: Annotated[tuple[float, ...], Field(min_length=1)]
