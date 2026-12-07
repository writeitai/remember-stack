"""The E1 chain (D58/D80): anchor-stabilized chunking and conventional embeds.

The chunk stage packs the representation's block grid into section-bounded
chunks and records their reuse keys. The embed stage applies the D80
deterministic embedding-input policy (optional location header + body), embeds
in bounded batches, stores **body-only** text in P1, and stamps policy hashes
on the spine.
"""

from datetime import datetime
from functools import lru_cache
import json
from typing import Final
from uuid import UUID
from uuid import uuid4

from pydantic import Field
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

from rememberstack.core import blocks_from_sidecar
from rememberstack.core import CHUNKER_VERSION
from rememberstack.core import chunker_version
from rememberstack.core import ChunkerParams
from rememberstack.core import extraction_input_hash
from rememberstack.core import pack_blocks
from rememberstack.core.blockizer import legacy_block_exactness
from rememberstack.core.blockizer import LEGACY_LINE_GRID_VERSIONS
from rememberstack.core.embedding_input_policy import EMBEDDING_INPUT_POLICY_VERSION
from rememberstack.core.embedding_input_policy import EmbeddingInputRender
from rememberstack.core.embedding_input_policy import location_facts_json
from rememberstack.core.embedding_input_policy import LocationFacts
from rememberstack.core.embedding_input_policy import render_embedding_input
from rememberstack.core.extraction_eligibility import block_eligibility
from rememberstack.core.extraction_eligibility import (
    EXTRACTION_ELIGIBILITY_POLICY_VERSION,
)
from rememberstack.core.hosted_embedding_ceiling import embedding_request_batches
from rememberstack.core.hosted_embedding_ceiling import HOSTED_EMBEDDING_BINDING
from rememberstack.core.hosted_embedding_ceiling import hosted_embedding_fits
from rememberstack.core.oversized_chunks import split_oversized_chunks
from rememberstack.core.source_origins import origin_input_hash
from rememberstack.core.source_origins import SOURCE_ORIGINS_VERSION
from rememberstack.core.text_origin import resolve_text_origin
from rememberstack.core.text_origin import reuse_identity_hash
from rememberstack.model import Block
from rememberstack.model import ChunkForEmbedding
from rememberstack.model import ChunkRecord
from rememberstack.model import ChunkSource
from rememberstack.model import ClaimedWork
from rememberstack.model import DerivationRange
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingUpdate
from rememberstack.model import EnqueueWork
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import ObjectKey
from rememberstack.model import P1ChunkRow
from rememberstack.model import PackedChunk
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingTarget
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.model import TextOriginMatch
from rememberstack.model.model_provider import EmbeddingRejectionCode
from rememberstack.model.model_provider import ProviderEmbeddingInputRejected
from rememberstack.model.occurrence_provenance import (
    parse_persisted_conversion_manifest,
)
from rememberstack.model.occurrence_provenance import PersistedConversionManifest
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.object_store import ObjectStorePort
from rememberstack.ports.p1_index import ChunkIndexPort
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.p1_index import require_p1_vector
from rememberstack.spine.chunk_catalog import ChunkCatalog
from rememberstack.spine.chunk_catalog import EmbeddingReuse
from rememberstack.workers.base import HandlerOutcome
from rememberstack.workers.provenance import read_source_map
from rememberstack.workers.section_orientation import SECTION_ORIENTATION_VERSION

E1_CHUNK_VERSION: Final = CHUNKER_VERSION
"""The chunk stage's component version IS the chunker version (D12/D58)."""

E1_EMBED_VERSION: Final = f"e1-embed-2026.10:{CHUNKER_VERSION}"
"""Delivery generation for the current chunk rows, not a new vector identity.

The chunker base generation is part of delivery identity so its next bump
cannot be blocked by an old completed embed job. The origin-aware generation
needs a fresh embed job even for an already
processed representation. Unchanged D80 inputs reuse their existing vectors;
the embedding policy and model, rather than this work version, key paid reuse.
"""

E1_PREFIXER_VERSION: Final = EMBEDDING_INPUT_POLICY_VERSION
"""Alias: policy generation replaces the retired LLM prefixer version string."""

E2_EXTRACTOR_VERSION: Final = (
    f"e2-extract-2026.09:d119-multi-span-1:d80-location-elements-1:"
    f"token-union-grounding-1:temporal-anchor-4:d107-kind-vocabulary-1:"
    f"{SECTION_ORIENTATION_VERSION}:assertion-clarity-4:d122-source-references-1:"
    f"d131-anaphora-1:d134-selfref-1:{SOURCE_ORIGINS_VERSION}"
)
"""Extractor generation in extraction_input_hash (D56). d119-multi-span-1:
coherent claims cite engine-labeled source passages; occurrence rows store
the complete span list; reuse remaps every span through content-identical
windows whose previous/next slots keep side identity. 08a: D80 typed
location elements replace free-form context_prefix in the bundle/grounding
union. temporal-anchor-4: a resolved relative date is written into
claim_text as its ISO value and grounded by the claim's own valid-time
fields (D41/D32 amendments of 2026-09-11). d134-selfref-1: the header
carries the version's file name and title, and a claim about its own
document names it (the gate records the inserted name's span)."""

_EMBED_BATCH_SIZE: Final = 64
"""Default provider batch size for chunk embeddings (capability starting point)."""

_EMBED_REQUEST_TOKENS: Final = 16_384
"""Default total-token budget of one chunk embedding request (D162 amendment).

OpenRouter embedding hosts refuse a whole request above a total token size with
HTTP 429, which the worker cannot tell from throttling."""


class E1Settings(BaseSettings):
    """The E1 batching configuration (D61/D63/D80).

    The embedding model itself is the deployment's one P1 embedding model
    (``REMEMBERSTACK_P1_EMBEDDING_MODEL``), passed to the handler explicitly.
    """

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_E1_")

    embed_batch_size: int = Field(default=_EMBED_BATCH_SIZE, ge=1, le=512)
    embed_request_tokens: int = Field(default=_EMBED_REQUEST_TOKENS, ge=1)


class ChunkHandler:
    """The chunk stage: block grid → section-bounded, anchor-stabilized runs."""

    def __init__(
        self,
        *,
        catalog: ChunkCatalog,
        artifact_store: ObjectStorePort,
        params: ChunkerParams,
        hosted_embedding: bool = False,
    ) -> None:
        """Bind the handler to its catalog, the artifacts bucket, and the params."""
        self._catalog = catalog
        self._artifact_store = artifact_store
        self._params = params
        self._chunker_version = chunker_version(params=params)
        self._hosted_embedding = hosted_embedding
        self._legacy_block_exactness = lru_cache(maxsize=32)(
            self._load_legacy_block_exactness
        )

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Pack one representation into chunks and chain the embed stage.

        Replay before regenerate (D7): rows this chunker generation already
        packed for the version are kept as-is and the stage just re-chains.
        """
        del meter
        source = self._catalog.chunk_source(
            representation_id=_payload_uuid(work=work, field="representation_id")
        )
        if self._catalog.existing_chunk_ids(
            representation_id=source.representation_id,
            chunker_version=self._chunker_version,
        ):
            return _embed_follow_up(work=work, source=source)
        document_md = self._artifact_store.read_bytes(
            key=ObjectKey(source.markdown_uri)
        ).decode("utf-8")
        blocks_doc = json.loads(
            self._artifact_store.read_bytes(key=ObjectKey(source.blocks_uri))
        )
        blocks = blocks_from_sidecar(blocks_doc=blocks_doc, document_md=document_md)
        manifest = self._conversion_manifest(source=source)
        derivation_ranges = manifest.derivation_ranges if manifest is not None else ()
        eligible = block_eligibility(blocks=blocks, ranges=derivation_ranges)
        packed = pack_blocks(
            blocks=blocks,
            sections=source.sections,
            document_md=document_md,
            params=self._params,
            ineligible_ordinals=frozenset(
                block.ordinal
                for block, is_eligible in zip(blocks, eligible, strict=True)
                if not is_eligible
            ),
        )
        if self._hosted_embedding:
            packed = self._fit_packed(
                source=source,
                packed=packed,
                blocks=blocks,
                eligibility=eligible,
                document_md=document_md,
                manifest=manifest,
            )
        identities = tuple(
            _reuse_identity_hash(
                source=source,
                packed=packed,
                index=index,
                derivation_ranges=derivation_ranges,
            )
            for index in range(len(packed))
        )
        version_date = source.source_modified_at or source.published_at
        has_split = any(chunk.span_kind == "split" for chunk in packed)
        inexact_windows: set[int] = set()
        if (
            version_date is not None
            and identities
            and not has_split
            and source.blockizer_version in LEGACY_LINE_GRID_VERSIONS
        ):
            inexact_windows = _inexact_legacy_windows(
                packed=packed,
                exact_blocks=legacy_block_exactness(
                    blocks_doc=blocks_doc, document_md=document_md
                ),
            )

        def build_records(
            matches: dict[str, TextOriginMatch],
        ) -> tuple[ChunkRecord, ...]:
            records = []
            for index, identity in enumerate(identities):
                match = None if index in inexact_windows else matches.get(identity)
                records.append(
                    _chunk_record(
                        source=source,
                        packed=packed,
                        index=index,
                        chunker_version=self._chunker_version,
                        reuse_identity_hash=identity,
                        text_origin_at=resolve_text_origin(
                            matches=() if match is None else (match,),
                            version_date=version_date,
                        ),
                        derivation_ranges=derivation_ranges,
                    )
                )
            return tuple(records)

        self._catalog.save_grid(
            source=source,
            chunker_version=self._chunker_version,
            identities=tuple(
                identity
                for index, identity in enumerate(identities)
                if index not in inexact_windows
            ),
            has_split=has_split,
            build_records=build_records,
            load_legacy_block_exactness=self._legacy_block_exactness,
        )
        return _embed_follow_up(work=work, source=source)

    def _load_legacy_block_exactness(
        self, _representation_id: UUID, markdown_uri: str, blocks_uri: str
    ) -> tuple[bool, ...]:
        """Load immutable artifacts once and retain only per-block comparisons."""
        document_md = self._artifact_store.read_bytes(key=ObjectKey(markdown_uri))
        blocks_doc = json.loads(
            self._artifact_store.read_bytes(key=ObjectKey(blocks_uri))
        )
        return legacy_block_exactness(
            blocks_doc=blocks_doc, document_md=document_md.decode("utf-8")
        )

    def _fit_packed(
        self,
        *,
        source: ChunkSource,
        packed: tuple[PackedChunk, ...],
        blocks: tuple[Block, ...],
        eligibility: tuple[bool, ...],
        document_md: str,
        manifest: PersistedConversionManifest | None,
    ) -> tuple[PackedChunk, ...]:
        sections = {section.section_id: section for section in source.sections}

        def fits(chunk: PackedChunk, count: int) -> bool:
            section = sections[chunk.section_id]
            facts = _source_location_facts(
                source=source,
                # D80's embedding text has no occurrence UUID.
                chunk_id=source.representation_id,
                section_path=section.node_path,
                section_role=section.role,
                section_title=section.title,
                chunk_count=count,
            )
            return hosted_embedding_fits(
                render_embedding_input(
                    facts=facts, body=document_md[chunk.char_start : chunk.char_end]
                )
            )

        oversized = frozenset(
            chunk.ordinal for chunk in packed if not fits(chunk, len(packed))
        )
        if not oversized:
            return packed
        map_ref = manifest.source_map if manifest is not None else None
        return split_oversized_chunks(
            packed=packed,
            oversized=oversized,
            blocks=blocks,
            eligibility=eligibility,
            document_md=document_md,
            ranges=manifest.derivation_ranges if manifest is not None else (),
            source_map=read_source_map(artifact_store=self._artifact_store, ref=map_ref)
            if map_ref is not None
            else (),
            fits=fits,
        )

    def _conversion_manifest(
        self, *, source: ChunkSource
    ) -> PersistedConversionManifest | None:
        """The converter's labelled ranges; legacy rows may have no manifest."""
        if source.conversion_uri is None:
            return None
        return parse_persisted_conversion_manifest(
            payload=self._artifact_store.read_bytes(
                key=ObjectKey(source.conversion_uri)
            ),
            uri=source.conversion_uri,
        )


class EmbedChunksHandler:
    """The embed stage: D80 deterministic input policy + bounded embed batches.

    No per-chunk location LLM. Renders location header (conditional) + body,
    embeds in batches, stores body-only text in P1, stamps policy hashes on PG.
    """

    def __init__(
        self,
        *,
        catalog: ChunkCatalog,
        artifact_store: ObjectStorePort,
        model_provider: ModelProviderPort,
        chunk_index: ChunkIndexPort,
        settings: E1Settings,
        embedding_model: str,
        params: ChunkerParams,
        hosted_embedding: bool = False,
        lexical_only_cards: bool = False,
    ) -> None:
        """Bind the handler to its catalog, stores, provider, and P1 index.

        `params` names the chunker generation whose rows this stage embeds —
        the same parameters the composing profile gave the chunk stage.
        """
        self._catalog = catalog
        self._artifact_store = artifact_store
        self._model_provider = model_provider
        self._chunk_index = chunk_index
        self._settings = settings
        self._embedding_model = embedding_model
        self._chunker_version = chunker_version(params=params)
        self._hosted_embedding = hosted_embedding
        self._lexical_only_cards = lexical_only_cards

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Index prepared chunks and close their embedding stage."""
        source = self._catalog.chunk_source(
            representation_id=_payload_uuid(work=work, field="representation_id")
        )
        chunks = self._catalog.chunks_for_embedding(
            representation_id=source.representation_id,
            chunker_version=self._chunker_version,
        )
        if not chunks:
            return _extract_follow_up(
                work=work,
                source=source,
                chunks=(),
                chunker_version=self._chunker_version,
            )
        document_md = self._artifact_store.read_bytes(
            key=ObjectKey(source.markdown_uri)
        ).decode("utf-8")
        policy_generation = EMBEDDING_INPUT_POLICY_VERSION
        embedder_generation = self._embedding_model
        prepared: list[tuple[ChunkForEmbedding, EmbeddingInputRender]] = []
        for chunk in chunks:
            body = document_md[chunk.char_start : chunk.char_end]
            facts = _location_facts(source=source, chunk=chunk, chunk_count=len(chunks))
            rendered = render_embedding_input(facts=facts, body=body)
            prepared.append((chunk, rendered))

        if self._lexical_only_cards and source.route == "card":
            # Record the body attestation before exposing the keyword result.
            # A retry can repeat both writes if indexing is interrupted.
            self._catalog.record_embeddings(
                updates=tuple(
                    self._embedding_update(
                        source=source,
                        chunk=chunk,
                        chunk_count=len(chunks),
                        rendered=rendered,
                        policy_generation=policy_generation,
                        embedder_generation=embedder_generation,
                    ).model_copy(update={"embedding_ref": "skip:metadata_card"})
                    for chunk, rendered in prepared
                    if rendered.body
                )
            )
            self._chunk_index.upsert_chunks(
                rows=tuple(
                    P1ChunkRow(
                        chunk_id=chunk.chunk_id,
                        deployment_id=work.deployment_id,
                        doc_id=chunk.doc_id,
                        version_id=chunk.version_id,
                        section_role=chunk.section_role,
                        text=rendered.body,
                        vector=None,
                        source_kind=source.source_kind,
                        source_shape=source.source_shape,
                    )
                    for chunk, rendered in prepared
                    if rendered.body
                )
            )
            return _extract_follow_up(
                work=work,
                source=source,
                chunks=chunks,
                chunker_version=self._chunker_version,
            )

        skipped = tuple(
            (chunk, rendered)
            for chunk, rendered in prepared
            if rendered.skip_reason is not None
        )
        if skipped:
            self._stamp_skips(
                batch=skipped,
                policy_generation=policy_generation,
                embedder_generation=embedder_generation,
                source=source,
                chunk_count=len(chunks),
            )

        active = [
            (chunk, rendered)
            for chunk, rendered in prepared
            if rendered.skip_reason is None
        ]
        vectors: dict[UUID, tuple[float, ...]] = {}
        pg_complete: set[UUID] = set()

        # D80 recovery: accept a P1 triple only when stored hash matches prepare.
        active_ids = tuple(str(chunk.chunk_id) for chunk, _ in active)
        if active_ids and hasattr(self._chunk_index, "match_chunk_embeddings"):
            matched = self._chunk_index.match_chunk_embeddings(
                deployment_id=str(work.deployment_id),
                chunk_ids=active_ids,
                policy_generation=policy_generation,
                embedder_generation=embedder_generation,
            )
        else:
            matched = {}
        for chunk, rendered in active:
            key = str(chunk.chunk_id)
            if key not in matched:
                continue
            vector, stored_hash = matched[key]
            if stored_hash == rendered.embedding_text_hash:
                if self._hosted_embedding:
                    try:
                        require_p1_vector(vector)
                    except ValueError:
                        continue
                vectors[chunk.chunk_id] = vector

        # PG stamp may already exist for this generation — only counts if P1 exists.
        for chunk, rendered in active:
            if (
                chunk.embedding_ref is not None
                and not str(chunk.embedding_ref).startswith("skip:")
                and chunk.embedding_text_hash == rendered.embedding_text_hash
                and chunk.policy_generation == policy_generation
                and chunk.embedding_version == embedder_generation
                and chunk.chunk_id in vectors
            ):
                pg_complete.add(chunk.chunk_id)

        # Stamp already-written vectors that lack a matching PG stamp.
        recovered_pairs = tuple(
            (chunk, rendered)
            for chunk, rendered in active
            if chunk.chunk_id in vectors and chunk.chunk_id not in pg_complete
        )
        if recovered_pairs:
            self._commit_batch(
                work=work,
                source=source,
                chunk_count=len(chunks),
                batch=recovered_pairs,
                vectors=vectors,
                policy_generation=policy_generation,
                embedder_generation=embedder_generation,
            )
            pg_complete.update(chunk.chunk_id for chunk, _ in recovered_pairs)

        need_embed = tuple(
            (chunk, rendered)
            for chunk, rendered in active
            if chunk.chunk_id not in vectors
        )
        for batch_start in range(0, len(need_embed), self._settings.embed_batch_size):
            batch = need_embed[
                batch_start : batch_start + self._settings.embed_batch_size
            ]
            if self._hosted_embedding:
                for chunk, rendered in batch:
                    if not hosted_embedding_fits(rendered):
                        raise TerminalEmbeddingInputError(
                            code="embedding.input_too_large",
                            chunk=chunk,
                            rendered=rendered,
                        )
            completed = self._catalog.replay_or_copy_embeddings(
                source=source,
                require_nonzero=self._hosted_embedding,
                candidates=tuple(
                    EmbeddingReuse(
                        chunk_content_hash=chunk.chunk_content_hash,
                        body=rendered.body,
                        update=self._embedding_update(
                            source=source,
                            chunk=chunk,
                            chunk_count=len(chunks),
                            rendered=rendered,
                            policy_generation=policy_generation,
                            embedder_generation=embedder_generation,
                        ),
                    )
                    for chunk, rendered in batch
                ),
            )
            pg_complete.update(completed)
        need_embed = tuple(
            pair for pair in need_embed if pair[0].chunk_id not in pg_complete
        )
        poison_skips: list[tuple[ChunkForEmbedding, EmbeddingInputRender]] = []
        # Providers also cap a request's total tokens, so bound both.
        provider_batches = embedding_request_batches(
            need_embed,
            max_items=self._settings.embed_batch_size,
            max_tokens=self._settings.embed_request_tokens,
            text=lambda pair: pair[1].embedding_text,
        )
        for batch in provider_batches:
            self._embed_batch_with_poison_split(
                work=work,
                source=source,
                chunk_count=len(chunks),
                batch=batch,
                vectors=vectors,
                policy_generation=policy_generation,
                embedder_generation=embedder_generation,
                meter=meter,
                poison_skips=poison_skips,
            )

        if poison_skips:
            self._stamp_skips(
                batch=tuple(poison_skips),
                policy_generation=policy_generation,
                embedder_generation=embedder_generation,
                source=source,
                chunk_count=len(chunks),
                skip_code="poison_chunk",
            )

        # Readiness: every non-skipped chunk has a vector under the active pair
        # (or a closed typed skip, including poison_chunk).
        closed_skips = {
            chunk.chunk_id for chunk, rendered in prepared if rendered.skip_reason
        } | {chunk.chunk_id for chunk, _ in poison_skips}
        missing = [
            chunk.chunk_id
            for chunk, _rendered in active
            if chunk.chunk_id not in vectors
            and chunk.chunk_id not in pg_complete
            and chunk.chunk_id not in closed_skips
        ]
        if missing:
            raise RuntimeError(
                "embed_chunk readiness incomplete; missing vectors for "
                f"{len(missing)} chunk(s)"
            )
        return _extract_follow_up(
            work=work,
            source=source,
            chunks=chunks,
            chunker_version=self._chunker_version,
        )

    def _embed_batch_with_poison_split(
        self,
        *,
        work: ClaimedWork,
        source: ChunkSource,
        chunk_count: int,
        batch: tuple[tuple[ChunkForEmbedding, EmbeddingInputRender], ...],
        vectors: dict[UUID, tuple[float, ...]],
        policy_generation: str,
        embedder_generation: str,
        meter: CostMeterPort,
        poison_skips: list[tuple[ChunkForEmbedding, EmbeddingInputRender]],
    ) -> None:
        """Embed one batch; on failure, halve until size-1 poison is typed-skip."""
        if not batch:
            return
        first_id = str(min(chunk.chunk_id for chunk, _ in batch))
        call_key = f"embed_chunks:{first_id}:{len(batch)}"
        try:
            response = self._model_provider.embed(
                request=EmbeddingRequest(
                    model=embedder_generation,
                    texts=tuple(rendered.embedding_text for _, rendered in batch),
                    dimensions=P1_VECTOR_DIMENSIONS,
                    hosted_passage=self._hosted_embedding,
                )
            )
        except Exception as exc:
            classified = isinstance(exc, ProviderEmbeddingInputRejected)
            if self._hosted_embedding:
                if not classified:
                    raise
                if len(batch) == 1:
                    chunk, rendered = batch[0]
                    raise TerminalEmbeddingInputError(
                        code=exc.code, chunk=chunk, rendered=rendered
                    ) from None
            else:
                # Keep the historical response-isolation path for other bindings.
                if _is_provider_outage(exc=exc):
                    raise
                if len(batch) == 1:
                    poison_skips.append(batch[0])
                    return
            mid = len(batch) // 2
            for half in (batch[:mid], batch[mid:]):
                self._embed_batch_with_poison_split(
                    work=work,
                    source=source,
                    chunk_count=chunk_count,
                    batch=half,
                    vectors=vectors,
                    policy_generation=policy_generation,
                    embedder_generation=embedder_generation,
                    meter=meter,
                    poison_skips=poison_skips,
                )
            return
        meter.record(call_key=call_key, tier="embedding", usage=response.usage)
        if self._hosted_embedding:
            try:
                if len(batch) != len(response.vectors):
                    raise ValueError("embedding batch length differs from request")
                for vector in response.vectors:
                    require_p1_vector(vector)
            except ValueError as error:
                raise ProviderInvalidResponseError(str(error)) from error
        for (chunk, _rendered), vector in zip(batch, response.vectors, strict=True):
            vectors[chunk.chunk_id] = vector
        self._commit_batch(
            work=work,
            source=source,
            chunk_count=chunk_count,
            batch=batch,
            vectors=vectors,
            policy_generation=policy_generation,
            embedder_generation=embedder_generation,
        )

    def _commit_batch(
        self,
        *,
        work: ClaimedWork,
        source: ChunkSource,
        chunk_count: int,
        batch: tuple[tuple[ChunkForEmbedding, EmbeddingInputRender], ...]
        | list[tuple[ChunkForEmbedding, EmbeddingInputRender]],
        vectors: dict[UUID, tuple[float, ...]],
        policy_generation: str,
        embedder_generation: str,
    ) -> None:
        """Upsert P1 then stamp PG for one batch (cross-store order)."""
        p1_rows: list[P1ChunkRow] = []
        updates: list[EmbeddingUpdate] = []
        for chunk, rendered in batch:
            if chunk.chunk_id not in vectors:
                continue
            if not rendered.body:
                continue
            p1_rows.append(
                P1ChunkRow(
                    chunk_id=chunk.chunk_id,
                    deployment_id=work.deployment_id,
                    doc_id=chunk.doc_id,
                    version_id=chunk.version_id,
                    section_role=chunk.section_role,
                    text=rendered.body,
                    vector=vectors[chunk.chunk_id],
                    policy_generation=policy_generation,
                    embedder_generation=embedder_generation,
                    embedding_text_hash=rendered.embedding_text_hash,
                    source_kind=source.source_kind,
                    source_shape=source.source_shape,
                )
            )
            updates.append(
                self._embedding_update(
                    source=source,
                    chunk=chunk,
                    chunk_count=chunk_count,
                    rendered=rendered,
                    policy_generation=policy_generation,
                    embedder_generation=embedder_generation,
                )
            )
        if p1_rows:
            self._chunk_index.upsert_chunks(rows=tuple(p1_rows))
        if updates:
            self._catalog.record_embeddings(updates=tuple(updates))

    def _embedding_update(
        self,
        *,
        source: ChunkSource,
        chunk: ChunkForEmbedding,
        chunk_count: int,
        rendered: EmbeddingInputRender,
        policy_generation: str,
        embedder_generation: str,
    ) -> EmbeddingUpdate:
        facts = _location_facts(source=source, chunk=chunk, chunk_count=chunk_count)
        return EmbeddingUpdate(
            chunk_id=chunk.chunk_id,
            embedding_ref=str(chunk.chunk_id),
            embedding_version=embedder_generation,
            location_header=rendered.location_header,
            embedding_text_hash=rendered.embedding_text_hash,
            embedding_input_policy_version=policy_generation,
            policy_generation=policy_generation,
            location_facts_json=location_facts_json(
                facts=facts, elements=rendered.location_elements
            ),
            context_prefix=rendered.location_header,
            prefixer_version=policy_generation,
        )

    def _stamp_skips(
        self,
        *,
        batch: tuple[tuple[ChunkForEmbedding, EmbeddingInputRender], ...],
        policy_generation: str,
        embedder_generation: str,
        source: ChunkSource,
        chunk_count: int,
        skip_code: str | None = None,
    ) -> None:
        """Persist typed skip codes on PG so readiness can close without P1 rows."""
        updates: list[EmbeddingUpdate] = []
        for chunk, rendered in batch:
            code = skip_code or rendered.skip_reason or "skip"
            facts = _location_facts(source=source, chunk=chunk, chunk_count=chunk_count)
            facts_json = location_facts_json(
                facts=facts, elements=rendered.location_elements
            )
            updates.append(
                EmbeddingUpdate(
                    chunk_id=chunk.chunk_id,
                    embedding_ref=f"skip:{code}",
                    embedding_version=embedder_generation,
                    location_header=None,
                    embedding_text_hash=rendered.embedding_text_hash,
                    embedding_input_policy_version=policy_generation,
                    policy_generation=policy_generation,
                    location_facts_json=facts_json,
                    context_prefix=None,
                    prefixer_version=policy_generation,
                )
            )
        if updates:
            self._catalog.record_embeddings(updates=tuple(updates))


class TerminalEmbeddingInputError(NonRetryableHandlerError):
    """D162 terminal input failure recorded by the existing work ledger."""

    def __init__(
        self,
        *,
        code: EmbeddingRejectionCode,
        chunk: ChunkForEmbedding,
        rendered: EmbeddingInputRender,
    ) -> None:
        self.code = code
        self.chunk_id = chunk.chunk_id
        self.embedding_text_hash = rendered.embedding_text_hash
        self.binding = HOSTED_EMBEDDING_BINDING
        super().__init__(
            f"{code} chunk_id={self.chunk_id}"
            f" embedding_text_hash={self.embedding_text_hash} binding={self.binding}"
        )


def _is_provider_outage(*, exc: BaseException) -> bool:
    """Whether a provider failure is a total outage (retry) vs content poison.

    Only ``ProviderInvalidResponseError`` is treated as chunk-attributable
    poison eligible for size-1 typed skip. Transport failures, generic
    ``ProviderCallError``, timeouts, and OS-level connection errors re-raise
    so readiness never closes on an empty all-poison set.
    """
    if isinstance(exc, ProviderInvalidResponseError):
        return False
    if isinstance(exc, ProviderCallError):
        return True
    if isinstance(exc, (TimeoutError, OSError, ConnectionError)):
        return True
    # Unknown exceptions: fail closed as outage (retry), not silent skip.
    return True


def _location_facts(
    *, source: ChunkSource, chunk: ChunkForEmbedding, chunk_count: int
) -> LocationFacts:
    """Build structured location facts from spine + connector packaging fields."""
    section_title = chunk.section_title
    if section_title is None:
        for section in source.sections:
            if section.section_id == chunk.section_id:
                section_title = section.title
                break
    return _source_location_facts(
        source=source,
        chunk_id=chunk.chunk_id,
        section_title=section_title,
        section_path=chunk.section_path,
        section_role=chunk.section_role,
        chunk_count=chunk_count,
    )


def _source_location_facts(
    *,
    source: ChunkSource,
    chunk_id: UUID,
    section_title: str | None,
    section_path: str,
    section_role: str,
    chunk_count: int,
) -> LocationFacts:
    return LocationFacts(
        chunk_id=chunk_id,
        doc_id=source.doc_id,
        version_id=source.version_id,
        title=source.title,
        source_kind=source.source_kind,
        source_shape=source.source_shape,
        section_title=section_title,
        section_path=section_path,
        section_role=section_role,
        chunk_count=chunk_count,
        channel_ref=source.channel_ref,
        thread_ref=source.thread_ref,
        author_ref=source.author_ref,
        message_ts=source.message_ts,
    )


def _reuse_identity_hash(
    *,
    source: ChunkSource,
    packed: tuple[PackedChunk, ...],
    index: int,
    derivation_ranges: tuple[DerivationRange, ...] = (),
) -> str:
    """The chunk's date-free identity: the D56 key inputs minus any date (D140 §5)."""
    chunk = packed[index]
    return reuse_identity_hash(
        own_block_hashes=(chunk.chunk_content_hash,),
        neighbor_block_hashes=_neighbor_hashes(packed=packed, index=index),
        header_facts=_undated_header_facts(source=source, chunk=chunk),
        blockizer_version=source.blockizer_version or "",
        structurer_version=source.structurer_version,
        extractor_version=E2_EXTRACTOR_VERSION,
        provenance_hashes=_consumed_origin_hashes(
            packed=packed, index=index, ranges=derivation_ranges
        ),
    )


def _chunk_record(
    *,
    source: ChunkSource,
    packed: tuple[PackedChunk, ...],
    index: int,
    chunker_version: str,
    reuse_identity_hash: str,
    text_origin_at: datetime | None,
    derivation_ranges: tuple[DerivationRange, ...] = (),
) -> ChunkRecord:
    """Build one chunk row, deriving its D56 reuse key from stable inputs only.

    The only date in the key is the chunk's text origin time (D140 §5): an
    unchanged chunk of a newly dated version keeps the key of the chunk it
    inherited its origin from, so E2 reuses that extraction.
    """
    chunk = packed[index]
    undated = _undated_header_facts(source=source, chunk=chunk)
    # The single date sits where the version dates did: after title and kind.
    header_facts = (
        *undated[:2],
        _isoformat_or_empty(value=text_origin_at),
        *undated[2:],
    )
    return ChunkRecord(
        chunk_id=uuid4(),
        deployment_id=source.deployment_id,
        doc_id=source.doc_id,
        version_id=source.version_id,
        representation_id=source.representation_id,
        section_id=chunk.section_id,
        ordinal=chunk.ordinal,
        block_start=chunk.block_start,
        block_end=chunk.block_end,
        chunk_content_hash=chunk.chunk_content_hash,
        extraction_input_hash=extraction_input_hash(
            own_block_hashes=(chunk.chunk_content_hash,),
            neighbor_block_hashes=_neighbor_hashes(packed=packed, index=index),
            header_facts=header_facts,
            extractor_version=E2_EXTRACTOR_VERSION,
            structurer_version=source.structurer_version,
            provenance_hashes=_consumed_origin_hashes(
                packed=packed, index=index, ranges=derivation_ranges
            ),
        ),
        char_start=chunk.char_start,
        char_end=chunk.char_end,
        token_count=chunk.token_count,
        chunker_version=chunker_version,
        span_kind=chunk.span_kind,
        extraction_eligible=chunk.extraction_eligible,
        extraction_eligibility_version=EXTRACTION_ELIGIBILITY_POLICY_VERSION,
        reuse_identity_hash=reuse_identity_hash,
        text_origin_at=text_origin_at,
    )


def _same_section_neighbors(
    *, packed: tuple[PackedChunk, ...], index: int
) -> tuple[int | None, int | None]:
    """Positions of the immediately adjacent chunks in the target's section."""
    chunk = packed[index]
    return (
        index - 1
        if index > 0 and packed[index - 1].section_id == chunk.section_id
        else None,
        index + 1
        if index + 1 < len(packed) and packed[index + 1].section_id == chunk.section_id
        else None,
    )


def _inexact_legacy_windows(
    *, packed: tuple[PackedChunk, ...], exact_blocks: tuple[bool, ...]
) -> set[int]:
    """Exclude each inexact chunk and the neighbors that consume its blocks."""
    inexact = {
        index
        for index, chunk in enumerate(packed)
        if chunk.block_end >= len(exact_blocks)
        or not all(exact_blocks[chunk.block_start : chunk.block_end + 1])
    }
    return inexact | {
        neighbor
        for index in inexact
        for neighbor in _same_section_neighbors(packed=packed, index=index)
        if neighbor is not None
    }


def _neighbor_hashes(*, packed: tuple[PackedChunk, ...], index: int) -> tuple[str, str]:
    """Previous and next same-section chunk hashes; "" where there is none."""
    previous, following = _same_section_neighbors(packed=packed, index=index)
    return (
        packed[previous].chunk_content_hash if previous is not None else "",
        packed[following].chunk_content_hash if following is not None else "",
    )


def _consumed_origin_hashes(
    *, packed: tuple[PackedChunk, ...], index: int, ranges: tuple[DerivationRange, ...]
) -> tuple[str, ...]:
    """Origins for exactly the target and same-section neighbors E2 consumes."""
    previous, following = _same_section_neighbors(packed=packed, index=index)
    return tuple(
        origin_input_hash(
            start=packed[position].char_start,
            end=packed[position].char_end,
            ranges=ranges,
        )
        if position is not None
        else ""
        for position in (previous, index, following)
    )


def _undated_header_facts(
    *, source: ChunkSource, chunk: PackedChunk
) -> tuple[str, ...]:
    """The stable header facts without any date: title, kind, language, file name.

    D134: the file name is a header fact — a self-referencing claim names
    the file, so a renamed version must never reuse claims naming the old one.
    """
    header_facts = (
        source.header_title() or "",
        source.source_kind,
        source.language or "",
        source.file_name or "",
    )
    if not chunk.extraction_eligible:
        # D133 §4.5: the policy version joins the reuse basis of ineligible
        # chunks, so they never share a Selection result with an eligible
        # chunk and a policy change re-keys exactly them. Eligible chunks keep
        # their key, so the policy never re-extracts prose.
        header_facts = (
            *header_facts,
            f"ineligible:{EXTRACTION_ELIGIBILITY_POLICY_VERSION}",
        )
    return header_facts


def _embed_follow_up(*, work: ClaimedWork, source: ChunkSource) -> HandlerOutcome:
    """Chain the embed stage for one (version, representation)."""
    return HandlerOutcome(
        follow_up=(
            EnqueueWork(
                deployment_id=work.deployment_id,
                target_kind=work.target_kind,
                target_id=work.target_id,
                stage=PipelineStage.EMBED_CHUNK,
                component_version=E1_EMBED_VERSION,
                content_hash=work.content_hash,
                lane=work.lane,
                payload={
                    "version_id": str(source.version_id),
                    "representation_id": str(source.representation_id),
                },
            ),
        )
    )


def _extract_follow_up(
    *,
    work: ClaimedWork,
    source: ChunkSource,
    chunks: tuple[ChunkForEmbedding, ...],
    chunker_version: str,
) -> HandlerOutcome:
    """D84: fan out one extract_claims job per chunk (or normalize if none).

    The outcome carries the D143 claims boundary: the ledger runs these
    follow-ups unchanged for an unconfigured deployment and decides by the
    lineage order for a configured one.
    """
    from rememberstack.workers.base import ClaimsBoundary
    from rememberstack.workers.base import EmptyObsFlushComplete
    from rememberstack.workers.e3 import E3_NORMALIZER_VERSION

    boundary = ClaimsBoundary(
        deployment_id=work.deployment_id, version_id=source.version_id, lane=work.lane
    )
    if not chunks:
        # D90: no claims ⇒ durable empty_complete + supersession + embed_claim.
        # Never insert a document_version adjudicate_observations row at the
        # entity-fanout component version (§5.7 / §5.8).
        return HandlerOutcome(
            follow_up=(),
            claims_boundary=boundary,
            empty_obs_flush=EmptyObsFlushComplete(
                deployment_id=work.deployment_id,
                version_id=source.version_id,
                representation_id=source.representation_id,
                doc_id=source.doc_id,
                normalizer_version=E3_NORMALIZER_VERSION,
                chunker_version=chunker_version,
                extractor_version=E2_EXTRACTOR_VERSION,
                content_hash=work.content_hash,
                lane=work.lane,
            ),
        )
    return HandlerOutcome(
        claims_boundary=boundary,
        follow_up=tuple(
            EnqueueWork(
                deployment_id=work.deployment_id,
                target_kind=ProcessingTarget.CHUNK,
                target_id=chunk.chunk_id,
                stage=PipelineStage.EXTRACT_CLAIMS,
                component_version=E2_EXTRACTOR_VERSION,
                content_hash=work.content_hash,
                lane=work.lane,
                payload={
                    "version_id": str(source.version_id),
                    "representation_id": str(source.representation_id),
                    "chunk_id": str(chunk.chunk_id),
                },
            )
            for chunk in chunks
        ),
    )


def _isoformat_or_empty(*, value: datetime | None) -> str:
    """Render an optional datetime deterministically for the reuse key."""
    return "" if value is None else value.isoformat()


def _payload_uuid(*, work: ClaimedWork, field: str) -> UUID:
    """Read a required UUID from the claimed payload; absence is non-retryable."""
    value = (work.payload or {}).get(field)
    if not isinstance(value, str):
        raise NonRetryableHandlerError(
            f"stage {work.stage} work {work.processing_id} carries no {field!r} payload"
        )
    return UUID(value)
