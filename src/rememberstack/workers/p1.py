"""The P1 inline writers (D8, retrieval §5): the claims and facts channels.

The claims channel is the needle index — every accepted claim embedded with
its `is_current_testimony` scalar, so the DEFAULT claims search filters to
current testimony without touching Postgres. The facts channel carries the
human-readable labels of relations (deterministic template generation) and
observations (their statements), embedded beside their status scalar.

Label and embed are checkpointed separately so crash/retry does not discard
paid or CPU work (plan/designs/postgres_p1_search_projection_design.md §7).
"""

from contextlib import nullcontext
from typing import Final
from uuid import UUID

from pydantic import Field
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

from rememberstack.core.fact_label import deterministic_fact_label
from rememberstack.model import ClaimedWork
from rememberstack.model import EmbeddingRequest
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import P1ClaimRow
from rememberstack.model import P1FactRow
from rememberstack.model import ProcessingTarget
from rememberstack.model.fact_windows import FactWindow
from rememberstack.model.provider_cost import has_provider_dispatch_scope
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.p1_index import ClaimIndexPort
from rememberstack.ports.p1_index import FactIndexPort
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.profile_refresher import ProfileRefresherPort
from rememberstack.spine.chunk_catalog import ChunkCatalog
from rememberstack.spine.claim_catalog import ClaimCatalog
from rememberstack.spine.fact_catalog import FactCatalog
from rememberstack.spine.provider_cost import has_chargeable_projection
from rememberstack.spine.provider_cost import operator_provider_work
from rememberstack.workers.base import HandlerOutcome
from rememberstack.workers.base import run_profile_refresh

P1_EMBED_CLAIMS_VERSION: Final = "p1-embed-claims-2026.07"
"""The claim-embed stage's component version (the model rides settings)."""

FACT_LABEL_VERSION: Final = "p1-fact-label-2026.09b:clean-temporal"
"""Fact-label generation: deterministic predicate surface templates (S4/S1)."""


def label_relation_component_version(*, embedding_model: str) -> str:
    """Work-ledger component version so embed-model bumps re-enqueue Phase E.

    Label text generation is ``FACT_LABEL_VERSION``; embed generation is
    ``FACT_LABEL_VERSION+{embedding_model}``. The processing_state identity must
    include the embed model or a model-only change never re-runs the stage.
    """
    return f"{FACT_LABEL_VERSION}+{embedding_model}"


_DEFAULT_EMBED_BATCH_SIZE: Final = 64
"""Default texts per embeddings HTTP call (OpenRouter hosts cap input length)."""

_OPENROUTER_EMBED_INPUT_CAP: Final = 1024
"""Hard upper bound observed on OpenRouter embedding hosts (422 above this)."""


class P1Settings(BaseSettings):
    """The P1 writer model bindings (D61/D63/D70)."""

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_P1_")

    embedding_model: str = Field(default="qwen/qwen3-embedding-8b")
    """The deployment's one embedding model: chunks, claims, facts, entities
    and search queries. Setup refuses to change it once vectors exist."""

    embed_batch_size: int = Field(
        default=_DEFAULT_EMBED_BATCH_SIZE, ge=1, le=_OPENROUTER_EMBED_INPUT_CAP
    )
    """Max texts per embeddings request for claims/facts (provider array cap)."""


class EmbedClaimsHandler:
    """The claim-embed stage: one version's claims into the P1 claims channel."""

    def __init__(
        self,
        *,
        claim_catalog: ClaimCatalog,
        chunk_catalog: ChunkCatalog,
        model_provider: ModelProviderPort,
        claim_index: ClaimIndexPort,
        settings: P1Settings,
        chunker_version: str,
    ) -> None:
        """Bind the handler to its catalogs, provider, index, and generation."""
        self._claim_catalog = claim_catalog
        self._chunk_catalog = chunk_catalog
        self._model_provider = model_provider
        self._claim_index = claim_index
        self._settings = settings
        self._chunker_version = chunker_version

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Embed not-yet-embedded claims in provider-safe batches with stamps."""
        source = self._chunk_catalog.chunk_source(
            representation_id=_payload_uuid(work=work, field="representation_id")
        )
        chunks = self._chunk_catalog.chunks_for_embedding(
            representation_id=source.representation_id,
            chunker_version=self._chunker_version,
        )
        claims = self._claim_catalog.claims_for_embedding(
            chunk_ids=tuple(chunk.chunk_id for chunk in chunks),
            embedding_model=self._settings.embedding_model,
        )
        if not claims:
            return HandlerOutcome()  # replay: refs already stamped (D7)
        batch_size = self._settings.embed_batch_size
        for batch_start in range(0, len(claims), batch_size):
            batch = claims[batch_start : batch_start + batch_size]
            response = self._model_provider.embed(
                request=EmbeddingRequest(
                    model=self._settings.embedding_model,
                    texts=tuple(claim.claim_text for claim in batch),
                    dimensions=P1_VECTOR_DIMENSIONS,
                )
            )
            meter.record(
                call_key=f"embed_claims:{batch_start}",
                tier="embedding",
                usage=response.usage,
            )
            self._claim_index.upsert_claims(
                rows=tuple(
                    P1ClaimRow(
                        claim_id=claim.claim_id,
                        deployment_id=work.deployment_id,
                        doc_id=claim.doc_id,
                        chunk_id=claim.chunk_id,
                        text=claim.claim_text,
                        is_current_testimony=claim.is_current_testimony,
                        is_attributed=claim.is_attributed,
                        vector=vector,
                    )
                    for claim, vector in zip(batch, response.vectors, strict=True)
                )
            )
        return HandlerOutcome()


class LabelFactsHandler:
    """The fact-label stage: deterministic relation labels + fact embeds (D8).

    Phase L stamps each relation label immediately (CPU, resumable). Phase E
    embeds labeled relations and observations in batches. PostgreSQL vector
    attestation is the durable checkpoint written by the index adapter. The
    entity-profile refresh that follows treats contention as E3 does
    (:func:`run_profile_refresh`): the profile stays fail-closed and the stage
    completes. A single-fact repair kept its stored profiles, so it retries a
    busy profile lock instead.
    """

    def __init__(
        self,
        *,
        facts: FactCatalog,
        model_provider: ModelProviderPort,
        fact_index: FactIndexPort,
        settings: P1Settings,
        profile_refresher: ProfileRefresherPort | None = None,
    ) -> None:
        """Bind the handler to the fact catalog, provider, and facts index."""
        self._facts = facts
        self._model_provider = model_provider
        self._fact_index = fact_index
        self._settings = settings
        self._profile_refresher = profile_refresher

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Label (checkpointed) then embed facts still lacking this generation."""
        managed_application = (
            work.target_kind is ProcessingTarget.FACT_APPLICATION
            and has_provider_dispatch_scope()
        )
        relation_ids: tuple[UUID, ...] = ()
        observation_ids: tuple[UUID, ...] = ()
        if work.target_kind is ProcessingTarget.FACT_APPLICATION:
            if self._profile_refresher is None:
                raise NonRetryableHandlerError(
                    "application projection repair requires a profile refresher"
                )
            relation_ids, observation_ids = self._facts.application_changes(
                deployment_id=work.deployment_id, application_id=work.target_id
            )
            if not relation_ids and not observation_ids:
                return HandlerOutcome()
            doc_id = None
        elif work.target_kind in (
            ProcessingTarget.RELATION,
            ProcessingTarget.OBSERVATION,
        ):
            # A single-fact change (a D140 window review) relabels that fact.
            if self._profile_refresher is None:
                raise NonRetryableHandlerError(
                    "fact projection repair requires a profile refresher"
                )
            if work.target_kind is ProcessingTarget.RELATION:
                relation_ids = (_payload_uuid(work=work, field="relation_id"),)
            else:
                observation_ids = (_payload_uuid(work=work, field="observation_id"),)
            doc_id = None
        else:
            doc_id = _payload_uuid(work=work, field="doc_id")
        pending_relations = {
            row.relation_id
            for row in self._facts.relations_for_labeling(
                deployment_id=work.deployment_id,
                doc_id=doc_id,
                label_version=FACT_LABEL_VERSION,
                fact_ids=relation_ids,
            )
        }
        pending_relations.update(
            row.relation_id
            for row in self._facts.relations_for_embedding(
                deployment_id=work.deployment_id,
                doc_id=doc_id,
                label_version=FACT_LABEL_VERSION,
                embedding_model=self._settings.embedding_model,
                fact_ids=relation_ids,
            )
        )
        pending_observations = {
            row.observation_id
            for row in self._facts.observations_for_embedding(
                deployment_id=work.deployment_id,
                doc_id=doc_id,
                embedding_model=self._settings.embedding_model,
                fact_ids=observation_ids,
            )
        }
        pending = sorted(
            [("relation", item) for item in pending_relations]
            + [("observation", item) for item in pending_observations]
        )
        batch_size = self._settings.embed_batch_size
        for batch_start in range(0, len(pending), batch_size):
            batch = pending[batch_start : batch_start + batch_size]
            batch_relations = tuple(item for kind, item in batch if kind == "relation")
            batch_observations = tuple(
                item for kind, item in batch if kind == "observation"
            )
            with self._facts.label_lock(
                deployment_id=work.deployment_id,
                relation_ids=batch_relations,
                observation_ids=batch_observations,
            ):
                batch_relations, batch_observations = self._facts.projection_batch(
                    deployment_id=work.deployment_id,
                    application_id=work.target_id
                    if work.target_kind is ProcessingTarget.FACT_APPLICATION
                    else None,
                    owned_only=managed_application,
                    relation_ids=batch_relations,
                    observation_ids=batch_observations,
                )
                if batch_relations or batch_observations:
                    custody = (
                        nullcontext()
                        if managed_application and has_chargeable_projection()
                        else operator_provider_work()
                    )
                    with custody:
                        self._project_batch(
                            deployment_id=work.deployment_id,
                            relation_ids=batch_relations,
                            observation_ids=batch_observations,
                            meter=meter,
                            call_offset=batch_start,
                        )
        refresher = self._profile_refresher
        if refresher is not None:
            if doc_id is not None:
                relation_ids, observation_ids = self._facts.document_fact_ids(
                    deployment_id=work.deployment_id, doc_id=doc_id
                )
            profile_call_key = f"profile:application:{work.target_id}"
            with operator_provider_work():
                run_profile_refresh(
                    action=lambda: refresher.refresh_for_facts(
                        deployment_id=work.deployment_id,
                        relation_ids=relation_ids,
                        observation_ids=observation_ids,
                        meter=meter,
                        call_key=profile_call_key,
                    ),
                    call_key=profile_call_key,
                    # A single-fact repair (the D140 window-review form) kept
                    # the stored profiles.
                    profiles_kept=work.target_kind
                    in (ProcessingTarget.RELATION, ProcessingTarget.OBSERVATION),
                )
        return HandlerOutcome()

    def _project_batch(
        self,
        *,
        deployment_id: UUID,
        relation_ids: tuple[UUID, ...],
        observation_ids: tuple[UUID, ...],
        meter: CostMeterPort,
        call_offset: int,
    ) -> None:
        """Recheck and durably project one reserved batch of fact IDs."""
        label_generation = FACT_LABEL_VERSION
        # Phase L — deterministic labels, durable per relation.
        for relation in self._facts.relations_for_labeling(
            deployment_id=deployment_id,
            doc_id=None,
            label_version=label_generation,
            fact_ids=relation_ids,
        ):
            label = deterministic_fact_label(
                subject=relation.subject_name,
                predicate=relation.predicate,
                object_name=relation.object_name,
            )
            window = FactWindow(
                valid_from=relation.valid_from,
                valid_until=relation.valid_until,
                valid_precision=relation.valid_precision,
            )
            self._facts.record_fact_label(
                relation_id=relation.relation_id,
                label=label,
                label_version=label_generation,
                window=window,
            )

        # Phase E — embed rows missing this embed generation.
        rows: list[P1FactRow] = [
            P1FactRow(
                fact_id=relation.relation_id,
                deployment_id=deployment_id,
                kind="relation",
                label=relation.fact_label,
                status=relation.status,
                valid_from=relation.valid_from,
                valid_until=relation.valid_until,
                valid_precision=relation.valid_precision,
                ingested_at=relation.ingested_at,
                invalidated_at=relation.invalidated_at,
                vector=(0.0,),
            )
            for relation in self._facts.relations_for_embedding(
                deployment_id=deployment_id,
                doc_id=None,
                label_version=label_generation,
                fact_ids=relation_ids,
                embedding_model=self._settings.embedding_model,
            )
        ]
        for observation in self._facts.observations_for_embedding(
            deployment_id=deployment_id,
            doc_id=None,
            fact_ids=observation_ids,
            embedding_model=self._settings.embedding_model,
        ):
            window = FactWindow(
                valid_from=observation.valid_from,
                valid_until=observation.valid_until,
                valid_precision=observation.valid_precision,
            )
            label = observation.obs_label.strip()
            self._facts.record_observation_label(
                observation_id=observation.observation_id,
                statement=label,
                label=label,
                window=window,
            )
            rows.append(
                P1FactRow(
                    fact_id=observation.observation_id,
                    deployment_id=deployment_id,
                    kind="observation",
                    label=label,
                    status=observation.status,
                    valid_from=observation.valid_from,
                    valid_until=observation.valid_until,
                    valid_precision=observation.valid_precision,
                    ingested_at=observation.ingested_at,
                    invalidated_at=observation.invalidated_at,
                    vector=(0.0,),
                )
            )
        batch_size = self._settings.embed_batch_size
        for batch_start in range(0, len(rows), batch_size):
            batch = rows[batch_start : batch_start + batch_size]
            response = self._model_provider.embed(
                request=EmbeddingRequest(
                    model=self._settings.embedding_model,
                    texts=tuple(row.label for row in batch),
                    dimensions=P1_VECTOR_DIMENSIONS,
                )
            )
            meter.record(
                call_key=f"embed_facts:{call_offset + batch_start}",
                tier="embedding",
                usage=response.usage,
            )
            embedded = tuple(
                row.model_copy(update={"vector": vector})
                for row, vector in zip(batch, response.vectors, strict=True)
            )
            self._fact_index.upsert_facts(rows=embedded)


def _payload_uuid(*, work: ClaimedWork, field: str) -> UUID:
    """Read a required UUID from the claimed payload; absence is non-retryable."""
    value = (work.payload or {}).get(field)
    if not isinstance(value, str):
        raise NonRetryableHandlerError(
            f"stage {work.stage} work {work.processing_id} carries no {field!r} payload"
        )
    return UUID(value)
