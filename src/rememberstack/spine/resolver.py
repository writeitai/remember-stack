"""Entity recognition by document and name, with T0–T4 for a first decision.

Block-loose / decide-tight: T0 (exact), T1 (trigram), and T2
(Daitch-Mokotoff phonetic) only GENERATE candidates. Recognition is
conservative (D167, split early, merge late): with no candidate, or with no
candidate that carries profile evidence, it mints without any provider call;
otherwise T3 accepts a sole candidate whose current profile embedding is
close enough, or one System One Jev ``Choice`` (the candidates with profile
evidence, ``NEW`` and ``UNSURE``) matches only at or above the calibrated
``t4_match_accept``. In the ordinary cascade every other answer mints an
ordinary entity that D166's convergence may merge later. Every verdict lands
append-only in ``resolution_decisions`` with one ``recognition_basis``, its
tier, scores and the resolver version whose thresholds were in force.
For an exact canonical lemma within a document, the resolver replays a sole
bound entity or chooses among several without minting (D171).
"""

from collections.abc import Iterator
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from typing import Final
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from sqlalchemy import bindparam
from sqlalchemy import JSON
from sqlalchemy import RowMapping
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.core.entity_profile_input import mention_profile_embedding_input
from rememberstack.core.source_provenance import Provenance
from rememberstack.model import ClaimForNormalization
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EntityRef
from rememberstack.model import ProviderAccountingError
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.model import RecognitionCoordinate
from rememberstack.model import RecognitionJevRefusedError
from rememberstack.model import RecognitionJevUnavailableError
from rememberstack.model import ResolutionCandidate
from rememberstack.model import ResolvedEntity
from rememberstack.model import ResolverConfig
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine.document_bindings import ANCHOR_BASES
from rememberstack.spine.document_bindings import COUNTED_CONTRACTS
from rememberstack.spine.document_bindings import DOCUMENT_BINDING_GENERATION
from rememberstack.spine.entity_eligibility import surface_appears_in_claim
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.identity_convergence import CLOSURE_MEMBERS_SQL
from rememberstack.spine.identity_convergence import jev_model_unknown
from rememberstack.spine.identity_convergence import jev_unavailable
from rememberstack.spine.live_carriage import LIVE_CARRIAGE_SQL
from rememberstack.spine.profile_refresher import load_entity_profile_evidence_many
from rememberstack.spine.profile_refresher import (
    profile_summary as build_profile_summary,
)
from rememberstack.spine.profile_refresher import SalientFact
from rememberstack.spine.recognition_question import ALIASES_PER_CANDIDATE
from rememberstack.spine.recognition_question import recognition_basis
from rememberstack.spine.recognition_question import recognition_question
from rememberstack.spine.recognition_question import RECOGNITION_QUESTION_VERSION
from rememberstack.spine.recognition_question import recognition_request
from rememberstack.spine.recognition_question import RecognitionAnswer
from rememberstack.spine.recognition_question import RecognitionCandidate
from rememberstack.spine.recognition_question import t3_accepts
from rememberstack.spine.recognition_question import validate_recognition_answer
from rememberstack.spine.source_provenance import recognition_sources


class ResolverVersionConflictError(Exception):
    """A resolver version re-registered with a different definition (D22)."""


class ResolutionContendedError(RuntimeError):
    """Document entities, candidate membership or target liveness kept changing."""


RESOLVER_VERSION: Final = "resolver-2026.12c"
"""The cascade generation whose thresholds stamp every decision (D17/D22).
12c adds bounded document provenance to T4 (D174).
12b implements D171: a document and exact name use the live roots of their
counted bindings. A sole entity replays without a valid anchor, subject to
explicit separation. Several entities never mint: a confident T4 match
selects one, otherwise ``document_default`` records the default with zero
confidence. An unlocked outcome commits only against an unchanged set of
document entities, binding generation and explicit separation.
12a introduced D167's conservative recognition: T4 is one System One Jev Choice over
the bounded candidates (selectable when they carry profile evidence), NEW and
UNSURE, matching only when the chosen candidate's probability reaches
``t4_match_accept`` against the pinned ``t4_release``; candidates without
profile evidence mint without a provider; provider-free decisions commit in
the first lemma-locked transaction; recognition writes no cannot-link; every
decision stamps the ``document-t0-v2`` binding contract and one
``recognition_basis``.
11a commits matches against their audited input snapshot after checking the
current canonical target. Only structural candidate/document membership
changes repeat a new-entity decision; profile/alias enrichment does not.
08h-08e were D100's generative, match-biased T4 generations; 08d preserves
D99 uncertainty and revalidates around unlocked provider calls. 08c makes
exact T0 candidate-only. 08b makes T3 profile-only and gives T4 current
profile evidence. 08a cuts threshold provenance from per-type maps to one
global set. D22 curves measured under different generations are not
comparable."""

RESOLUTION_MAX_ATTEMPTS: Final = 3
T4_TIER: Final = "T4_small"
"""Method and metering tier of every Jev T4 decision; call keys end in ``:jev``."""

_RECOGNITION_MENTION_NAMESPACE: Final = UUID("6f1d9a52-3c1e-5b5e-9d43-d167a1c0de01")
"""UUIDv5 namespace of deterministic recognition mention ids (§3.3.4)."""


@dataclass(frozen=True)
class _CandidateState:
    """One candidate plus the deterministic gate on its profile evidence."""

    candidate: ResolutionCandidate
    profile_gate: str
    salient_rows: tuple[SalientFact, ...]


@dataclass(frozen=True)
class _CandidateSnapshot:
    """The bounded identity evidence supplied to one inference attempt."""

    states: tuple[_CandidateState, ...]
    search_complete: bool

    @property
    def candidates(self) -> tuple[ResolutionCandidate, ...]:
        """Expose the public candidate values in their deterministic order."""
        return tuple(state.candidate for state in self.states)


@dataclass(frozen=True)
class _DocumentAnchor:
    """A current, live-carried anchor from a counted binding row."""

    decision_id: UUID
    decided_at: datetime
    confidence: float


@dataclass(frozen=True)
class _DocumentEntity:
    """A live root and the most recent valid anchor among its counted rows."""

    entity_id: UUID
    anchor: _DocumentAnchor | None

    @property
    def source_features(self) -> dict[str, object]:
        """Cite the source decision when this entity has a valid anchor."""
        if self.anchor is None:
            return {}
        return {"source_decision_id": str(self.anchor.decision_id)}


@dataclass(frozen=True)
class _DocumentPair:
    """The live roots bound to a document and exact name, ordered by entity id."""

    generation: str | None
    entities: tuple[_DocumentEntity, ...]
    separated: bool

    @property
    def entity_ids(self) -> frozenset[UUID]:
        """Return the membership that an unlocked outcome must commit against."""
        return frozenset(entity.entity_id for entity in self.entities)

    @property
    def default(self) -> _DocumentEntity:
        """Choose the newest valid anchor, or the lowest id in a nonempty pair."""
        latest = max(
            (
                (entity.anchor.decided_at, entity.anchor.decision_id, entity)
                for entity in self.entities
                if entity.anchor is not None
            ),
            key=lambda anchored: (anchored[0], anchored[1]),
            default=None,
        )
        return self.entities[0] if latest is None else latest[2]


@dataclass(frozen=True)
class _ResolutionSnapshot:
    """The decision's candidate evidence and document membership at preparation."""

    candidates: _CandidateSnapshot
    document_pair: _DocumentPair


@dataclass(frozen=True)
class _T3Score:
    """One T3 candidate score and its fixed-vocabulary gate outcome."""

    candidate: ResolutionCandidate
    score: float | None
    gate: str


@dataclass(frozen=True)
class _T4Answer:
    """One validated Jev T4 answer and the outcome it commits (§3.2)."""

    basis: str
    selected: ResolutionCandidate | None
    probability: float
    audit: dict[str, object]


@dataclass(frozen=True)
class _DecisionOutcome:
    """One unlocked provider pass and the authority it may commit."""

    basis: str
    accepted: ResolutionCandidate | None
    method: str
    confidence: float
    decision_features: dict[str, object]


@dataclass(frozen=True)
class PairJudgement:
    """How the production cascade decides one golden pair (§3.4).

    ``tier`` is where the decision fell: ``blocking`` (unreachable, two ids),
    ``names_only`` (no evidence-bearing candidate, a mint with no call),
    ``T3`` (accepted) or ``T4_small`` (one Jev answer, kept as probabilities).
    """

    tier: str
    t3_score: float | None = None
    answer: RecognitionAnswer | None = None
    served_model: str | None = None

    def matched(self, *, t4_match_accept: float) -> bool:
        """Whether production would match: T3 accepted, or a T4 candidate at the bar."""
        if self.tier == "T3":
            return True
        return (
            self.answer is not None
            and recognition_basis(answer=self.answer, t4_match_accept=t4_match_accept)
            == "t4_match"
        )


class CascadeResolver:
    """Resolve document-local names and use T0–T4 for ordinary recognition."""

    def __init__(
        self,
        *,
        engine: Engine,
        model_provider: ModelProviderPort,
        systemone: SystemOnePort,
        wire_model: str,
        config: ResolverConfig,
        embedding_model: str,
    ) -> None:
        """Bind the cascade to the registry, its T3 embedder and its Jev client.

        ``systemone`` must be the primary Jev client only: the availability
        backup's probabilities are not calibrated against ``t4_match_accept``
        (§3.2). ``wire_model`` is the id the client's route serves
        ``config.t4_release`` under; the release itself is what the resolver
        generation registers.
        """
        self._engine = engine
        self._model_provider = model_provider
        self._systemone = systemone
        self._wire_model = wire_model
        self._config = config
        self._embedding_model = embedding_model
        self._registered = False

    def resolve(
        self,
        *,
        deployment_id: UUID,
        reference: EntityRef,
        claim: ClaimForNormalization,
        meter: CostMeterPort | None = None,
        call_key: str = "resolve",
        coordinate: RecognitionCoordinate | None = None,
    ) -> ResolvedEntity:
        """Resolve one reference, committing provider-free outcomes immediately.

        Read the document's entities under the lemma lock. Replay a sole
        non-separated entity, and limit a conflict to its own entities.
        T3/T4 run outside the transaction. Before committing any such outcome,
        recheck the document's entity set, its binding generation and a sole
        entity's explicit separation, then check the canonical target or
        candidate membership for the ordinary cascade
        (D151/D171). With a recognition ``coordinate`` both transactions first
        return any already-committed decision for the reference (§3.3.4).
        """
        self._ensure_registered(deployment_id=deployment_id)
        lemma = normalized_lemma(surface=reference.name)
        mention_id = (
            recognition_mention_id(
                deployment_id=deployment_id,
                claim_id=claim.claim_id,
                coordinate=coordinate,
            )
            if coordinate is not None
            else None
        )
        for attempt in range(1, RESOLUTION_MAX_ATTEMPTS + 1):
            with self._resolution_transaction(
                deployment_id=deployment_id, doc_id=claim.doc_id, lemma=lemma
            ) as connection:
                committed = self._committed(
                    connection=connection,
                    deployment_id=deployment_id,
                    mention_id=mention_id,
                    coordinate=coordinate,
                )
                if committed is not None:
                    return committed
                pair = self._document_pair(
                    connection=connection,
                    deployment_id=deployment_id,
                    doc_id=claim.doc_id,
                    lemma=lemma,
                )
                if len(pair.entities) == 1 and not pair.separated:
                    entity = pair.entities[0]
                    return self._record(
                        connection=connection,
                        decision_id=uuid4(),
                        mention_id=mention_id,
                        deployment_id=deployment_id,
                        reference=reference,
                        claim=claim,
                        lemma=lemma,
                        entity_id=entity.entity_id,
                        method="T0",
                        confidence=(
                            entity.anchor.confidence
                            if entity.anchor is not None
                            else 1.0
                        ),
                        features={
                            "recognition_basis": "document_replay",
                            **entity.source_features,
                        },
                        created=False,
                    )
                several = len(pair.entities) > 1
                if several:
                    default = pair.default
                    candidates = self._document_candidates(
                        connection=connection,
                        deployment_id=deployment_id,
                        pair=pair,
                        default_id=default.entity_id,
                    )
                    if not any(
                        state.candidate.has_profile_evidence
                        for state in candidates.states[1:]
                    ):
                        return self._record_document_default(
                            connection=connection,
                            mention_id=mention_id,
                            deployment_id=deployment_id,
                            reference=reference,
                            claim=claim,
                            lemma=lemma,
                            entity=default,
                            features=_provider_free_candidate_features(
                                snapshot=candidates
                            ),
                        )
                else:
                    candidates = self._candidate_snapshot(
                        connection=connection, deployment_id=deployment_id, lemma=lemma
                    )
                    if not any(
                        state.candidate.has_profile_evidence
                        for state in candidates.states
                    ):
                        basis = (
                            "mint_names_only"
                            if candidates.states
                            else "mint_no_candidates"
                        )
                        return self._mint(
                            connection=connection,
                            decision_id=uuid4(),
                            mention_id=mention_id,
                            deployment_id=deployment_id,
                            reference=reference,
                            claim=claim,
                            lemma=lemma,
                            method="T0",
                            confidence=1.0,
                            features={
                                "recognition_basis": basis,
                                **_provider_free_candidate_features(
                                    snapshot=candidates
                                ),
                            },
                        )
                snapshot = _ResolutionSnapshot(
                    candidates=candidates, document_pair=pair
                )
            outcome = self._decide(
                deployment_id=deployment_id,
                reference=reference,
                claim=claim,
                snapshot=snapshot.candidates,
                meter=meter,
                call_key=f"{call_key}:optimistic:{attempt}",
            )
            with self._resolution_transaction(
                deployment_id=deployment_id, doc_id=claim.doc_id, lemma=lemma
            ) as connection:
                committed = self._committed(
                    connection=connection,
                    deployment_id=deployment_id,
                    mention_id=mention_id,
                    coordinate=coordinate,
                )
                if committed is not None:
                    return committed
                current_pair = self._document_pair(
                    connection=connection,
                    deployment_id=deployment_id,
                    doc_id=claim.doc_id,
                    lemma=lemma,
                )
                if (
                    current_pair.generation != pair.generation
                    or current_pair.entity_ids != pair.entity_ids
                    or current_pair.separated != pair.separated
                ):
                    continue
                decision_features = {
                    **outcome.decision_features,
                    "commit_policy": "document-pair-v1",
                    "input_snapshot_sha256": _snapshot_digest(snapshot=snapshot),
                }
                if outcome.accepted is not None:
                    selected_id = outcome.accepted.entity_id
                    canonical_id = selected_id
                    if not several:
                        canonical_id = connection.execute(
                            _ACTIVE_CANONICAL_ENTITY,
                            {"deployment_id": deployment_id, "entity_id": selected_id},
                        ).scalar_one_or_none()
                        if canonical_id is None:
                            continue
                    return self._record(
                        connection=connection,
                        decision_id=uuid4(),
                        mention_id=mention_id,
                        deployment_id=deployment_id,
                        reference=reference,
                        claim=claim,
                        lemma=lemma,
                        entity_id=canonical_id,
                        method=outcome.method,
                        confidence=outcome.confidence,
                        features={
                            **decision_features,
                            "recognition_basis": outcome.basis,
                            "selected_entity_id": str(selected_id),
                            "committed_entity_id": str(canonical_id),
                        },
                        created=False,
                    )
                if several:
                    return self._record_document_default(
                        connection=connection,
                        mention_id=mention_id,
                        deployment_id=deployment_id,
                        reference=reference,
                        claim=claim,
                        lemma=lemma,
                        entity=current_pair.default,
                        features={**decision_features, "model_basis": outcome.basis},
                    )
                if not self._candidate_membership_unchanged(
                    connection=connection,
                    deployment_id=deployment_id,
                    lemma=lemma,
                    snapshot=snapshot.candidates,
                ):
                    continue
                return self._mint(
                    connection=connection,
                    decision_id=uuid4(),
                    mention_id=mention_id,
                    deployment_id=deployment_id,
                    reference=reference,
                    claim=claim,
                    lemma=lemma,
                    method=outcome.method,
                    confidence=outcome.confidence,
                    features={
                        **decision_features,
                        "recognition_basis": outcome.basis,
                        "considered": [
                            str(candidate.entity_id)
                            for candidate in snapshot.candidates.candidates
                        ],
                    },
                )
        raise ResolutionContendedError(
            f"document entities, candidate membership or target for {lemma!r} "
            f"changed during {RESOLUTION_MAX_ATTEMPTS} resolver attempts"
        )

    @contextmanager
    def _resolution_transaction(
        self, *, deployment_id: UUID, doc_id: UUID, lemma: str
    ) -> Iterator[Connection]:
        """Fence source deletion/forget and identity changes in global lock order.

        Always READ COMMITTED, whatever the engine's default: every statement
        after the lemma lock then sees each decision committed before the lock
        was granted, which replay and the committed-decision lookup rely on
        (§3.3.4). A snapshot taken before the lock wait would miss them.
        """
        with (
            self._engine.connect().execution_options(
                isolation_level="READ COMMITTED"
            ) as connection,
            connection.begin(),
        ):
            present = connection.execute(
                _LIVE_SOURCE, {"deployment_id": deployment_id, "doc_id": doc_id}
            ).scalar_one_or_none()
            if present is None:
                raise LookupError("resolution source is deleted or missing")
            connection.execute(
                _LOCK_IDENTITY_SHARED, {"key": f"{deployment_id}:identity-epoch"}
            )
            connection.execute(_LOCK_LEMMA, {"key": f"{deployment_id}:lemma:{lemma}"})
            yield connection

    def _committed(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        mention_id: UUID | None,
        coordinate: RecognitionCoordinate | None,
    ) -> ResolvedEntity | None:
        """The live decision an earlier attempt committed for this reference.

        Bounded by ``decided_at >= normalized_at`` so PostgreSQL prunes every
        older monthly partition; only called under the lemma lock.
        """
        if mention_id is None or coordinate is None:
            return None
        row = (
            connection.execute(
                _COMMITTED_DECISION,
                {
                    "deployment_id": deployment_id,
                    "mention_id": mention_id,
                    "normalized_at": coordinate.normalized_at,
                },
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        return ResolvedEntity(
            entity_id=row["entity_id"],
            created=bool(row["is_new_entity"]),
            decision_id=row["decision_id"],
        )

    def _candidate_membership_unchanged(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        lemma: str,
        snapshot: _CandidateSnapshot,
    ) -> bool:
        """Check the ordinary cascade's bounded candidate IDs before minting."""
        parameters = {
            "deployment_id": deployment_id,
            "lemma": lemma,
            "floor": self._config.trigram_floor,
            "limit": self._config.blocking_limit + 1,
        }
        rows = connection.execute(_T0_CANDIDATES, parameters).mappings().all()
        if not rows:
            rows = connection.execute(_T1_T2_BLOCK, parameters).mappings().all()
        current_ids = frozenset(
            row["entity_id"] for row in rows[: self._config.blocking_limit]
        )
        previous_ids = frozenset(
            candidate.entity_id for candidate in snapshot.candidates
        )
        return current_ids == previous_ids

    def _document_pair(
        self, *, connection: Connection, deployment_id: UUID, doc_id: UUID, lemma: str
    ) -> _DocumentPair:
        """Read all counted live roots, then check explicit separation for a sole root."""
        rows = tuple(
            connection.execute(
                _DOCUMENT_PAIR_ENTITIES,
                {
                    "deployment_id": deployment_id,
                    "doc_id": doc_id,
                    "lemma": lemma,
                    "contract": DOCUMENT_BINDING_GENERATION,
                    "counted": list(COUNTED_CONTRACTS),
                    "anchor_bases": sorted(ANCHOR_BASES),
                },
            ).mappings()
        )
        generation = rows[0]["document_binding_generation"]
        entities = tuple(
            _DocumentEntity(
                entity_id=row["entity_id"],
                anchor=(
                    _DocumentAnchor(
                        decision_id=row["anchor_decision_id"],
                        decided_at=row["anchor_decided_at"],
                        confidence=float(row["anchor_confidence"]),
                    )
                    if row["anchor_decision_id"] is not None
                    else None
                ),
            )
            for row in rows
            if row["entity_id"] is not None
        )
        separated = False
        if len(entities) == 1:
            separated = bool(
                connection.execute(
                    _EXPLICITLY_SEPARATED,
                    {
                        "deployment_id": deployment_id,
                        "doc_id": doc_id,
                        "lemma": lemma,
                        "anchored": entities[0].entity_id,
                    },
                ).scalar_one()
            )
        return _DocumentPair(
            generation=generation, entities=entities, separated=separated
        )

    def _ensure_registered(self, *, deployment_id: UUID) -> None:
        """Verify the in-force config IS the registered resolver version.

        Registers on first use; a version whose stored definition differs
        from this config is a hard error — thresholds are immutable per
        version (D22): change the numbers, mint a new version string.
        """
        if self._registered:
            return
        seed_resolver_version(
            engine=self._engine, deployment_id=deployment_id, config=self._config
        )
        self._registered = True

    def judge_pair(
        self,
        *,
        surface_a: str,
        surface_b: str,
        context_a: str | None,
        context_b: str | None,
        system_one: SystemOnePort,
        t4_model: str,
        mention_source: Provenance | None = None,
        sources: tuple[Provenance, ...] = (),
    ) -> PairJudgement:
        """Decide one golden pair the way production ``_decide`` would (§3.4).

        ``surface_a`` with ``context_a`` stands for a registered candidate
        whose only salient fact is that context; ``surface_b`` with
        ``context_b`` is the incoming mention and its claim. The routing is
        production's: blocking reachability (lemma equality only makes the
        candidate reachable, never a verdict), the names-only rule (a
        candidate without profile evidence mints with no provider call), T3
        accept for the sole candidate with evidence, otherwise one Jev T4
        call through ``system_one`` with the shared recognition question. A
        low T3 cosine rejects nothing: production never rejects on it, and
        the hardest negatives and topic-diverse positives have low cosine.
        The T4 answer is returned as probabilities; whether it is a match
        depends on ``t4_match_accept`` (:meth:`PairJudgement.matched`).
        """
        lemma_a = normalized_lemma(surface=surface_a)
        lemma_b = normalized_lemma(surface=surface_b)
        if lemma_a != lemma_b:
            with self._engine.connect() as connection:
                reachable = connection.execute(
                    _PAIR_REACHABLE,
                    {"a": lemma_a, "b": lemma_b, "floor": self._config.trigram_floor},
                ).scalar_one()
            if not reachable:
                return PairJudgement(tier="blocking")
        facts = (
            (context_a.strip(),) if context_a is not None and context_a.strip() else ()
        )
        if not facts:
            return PairJudgement(tier="names_only")
        summary = build_profile_summary(salient_facts=facts)
        claim = context_b.strip() if context_b is not None else ""
        score: float | None = None
        gate = "mention_context_missing"
        if claim:
            vectors = self._model_provider.embed(
                request=EmbeddingRequest(
                    model=self._embedding_model,
                    texts=(
                        entity_profile_embedding_input(
                            canonical_name=surface_a,
                            profile_summary=summary,
                            salient_facts=facts,
                        ),
                        mention_profile_embedding_input(
                            name=surface_b, claim_context=claim
                        ),
                    ),
                    dimensions=P1_VECTOR_DIMENSIONS,
                )
            ).vectors
            score = _cosine(vectors[0], vectors[1])
            if t3_accepts(scores=[score], t3_accept=self._config.thresholds.t3_accept):
                return PairJudgement(tier="T3", t3_score=score)
            gate = "scored"
        request = recognition_request(
            mention=surface_b,
            claim=claim,
            mention_source=mention_source,
            candidates=(
                RecognitionCandidate(
                    key="candidate",
                    canonical_name=surface_a,
                    aliases=(surface_a,),
                    profile=summary,
                    facts=facts,
                    t3_score=score,
                    t3_gate=gate,
                    sources=sources,
                ),
            ),
        )
        answers, usage = system_one.evaluate(
            model=t4_model,
            state=request.state,
            questions=recognition_question(options=request.options),
        )
        return PairJudgement(
            tier="T4_small",
            t3_score=score,
            answer=validate_recognition_answer(
                answers=answers, options=request.options
            ),
            served_model=usage.model_name,
        )

    def _candidate_snapshot(
        self, *, connection: Connection, deployment_id: UUID, lemma: str
    ) -> _CandidateSnapshot:
        """Load the exact tier when non-empty, otherwise the loose blockers."""
        exact = self._exact_snapshot(
            connection=connection, deployment_id=deployment_id, lemma=lemma
        )
        if exact.states:
            return exact
        return self._blocked_snapshot(
            connection=connection, deployment_id=deployment_id, lemma=lemma
        )

    def _document_candidates(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        pair: _DocumentPair,
        default_id: UUID,
    ) -> _CandidateSnapshot:
        """Load the pair's evidence before bounding it by default, evidence and id."""
        rows = (
            connection.execute(
                _DOCUMENT_PAIR_CANDIDATES,
                {"deployment_id": deployment_id, "entity_ids": list(pair.entity_ids)},
            )
            .mappings()
            .all()
        )
        snapshot = self._snapshot_from_rows(
            connection=connection,
            deployment_id=deployment_id,
            rows=rows,
            search_complete=True,
        )
        ordered = sorted(
            snapshot.states,
            key=lambda state: (
                state.candidate.entity_id != default_id,
                not state.candidate.has_profile_evidence,
                state.candidate.entity_id,
            ),
        )
        limit = max(self._config.blocking_limit, 2)
        return _CandidateSnapshot(
            states=tuple(ordered[:limit]), search_complete=len(ordered) <= limit
        )

    def _exact_snapshot(
        self, *, connection: Connection, deployment_id: UUID, lemma: str
    ) -> _CandidateSnapshot:
        """Load a bounded exact tier and say whether its result was truncated."""
        rows = (
            connection.execute(
                _T0_CANDIDATES,
                {
                    "deployment_id": deployment_id,
                    "lemma": lemma,
                    "limit": self._config.blocking_limit + 1,
                },
            )
            .mappings()
            .all()
        )
        return self._snapshot_from_rows(
            connection=connection,
            deployment_id=deployment_id,
            rows=rows[: self._config.blocking_limit],
            search_complete=len(rows) <= self._config.blocking_limit,
        )

    def _blocked_snapshot(
        self, *, connection: Connection, deployment_id: UUID, lemma: str
    ) -> _CandidateSnapshot:
        """Load loose blockers and report limit truncation without overclaiming recall."""
        rows = (
            connection.execute(
                _T1_T2_BLOCK,
                {
                    "deployment_id": deployment_id,
                    "lemma": lemma,
                    "floor": self._config.trigram_floor,
                    "limit": self._config.blocking_limit + 1,
                },
            )
            .mappings()
            .all()
        )
        return self._snapshot_from_rows(
            connection=connection,
            deployment_id=deployment_id,
            rows=rows[: self._config.blocking_limit],
            search_complete=len(rows) <= self._config.blocking_limit,
        )

    def _snapshot_from_rows(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        rows: Sequence[RowMapping],
        search_complete: bool,
    ) -> _CandidateSnapshot:
        """Attach current profile evidence and aliases to the supplied rows."""
        entity_ids = tuple(row["entity_id"] for row in rows)
        profiles = load_entity_profile_evidence_many(
            connection=connection, deployment_id=deployment_id, entity_ids=entity_ids
        )
        aliases_by_entity: dict[UUID, list[str]] = {
            entity_id: [] for entity_id in entity_ids
        }
        if entity_ids:
            for alias_row in connection.execute(
                _CANDIDATE_ALIASES,
                {
                    "deployment_id": deployment_id,
                    "entity_ids": list(entity_ids),
                    # the canonical name may be one; T4 shows the others
                    "limit": ALIASES_PER_CANDIDATE + 1,
                },
            ).mappings():
                aliases_by_entity[alias_row["entity_id"]].append(
                    alias_row["alias_text"]
                )
        states: list[_CandidateState] = []
        for row in rows:
            entity_id = row["entity_id"]
            profile = profiles.get(entity_id)
            facts = profile.salient_facts if profile is not None else ()
            current_summary = (
                build_profile_summary(salient_facts=facts) if facts else None
            )
            cached_summary = profile.profile_summary if profile is not None else None
            if not facts:
                profile_gate = (
                    "profile_stale" if cached_summary is not None else "profile_missing"
                )
            elif cached_summary != current_summary:
                profile_gate = "profile_stale"
            else:
                profile_gate = "current"
            states.append(
                _CandidateState(
                    profile_gate=profile_gate,
                    salient_rows=profile.salient_rows if profile is not None else (),
                    candidate=ResolutionCandidate(
                        entity_id=entity_id,
                        canonical_name=row["canonical_name"],
                        aliases=tuple(aliases_by_entity[entity_id]),
                        blocking_tier=row["blocking_tier"],
                        trigram_score=row["trigram_score"],
                        profile_summary=(
                            cached_summary
                            if cached_summary == current_summary
                            else None
                        ),
                        salient_facts=facts,
                    ),
                )
            )
        return _CandidateSnapshot(states=tuple(states), search_complete=search_complete)

    def _decide(
        self,
        *,
        deployment_id: UUID,
        reference: EntityRef,
        claim: ClaimForNormalization,
        snapshot: _CandidateSnapshot,
        meter: CostMeterPort | None,
        call_key: str,
    ) -> _DecisionOutcome:
        """Accept a sole profiled candidate by T3, or make one Jev T4 call."""
        candidates = snapshot.candidates
        scored = self._t3_scores(
            deployment_id=deployment_id,
            reference=reference,
            claim=claim,
            states=snapshot.states,
            meter=meter,
            call_key=f"{call_key}:t3",
        )
        ordered = tuple(
            sorted(
                scored,
                key=lambda item: item.score if item.score is not None else -2.0,
                reverse=True,
            )
        )
        candidate_audits = [
            {
                "entity_id": str(item.candidate.entity_id),
                "blocking_tier": item.candidate.blocking_tier,
                "embedding_score": item.score,
                "t3_gate": item.gate,
                "selectable": item.candidate.has_profile_evidence,
            }
            for item in ordered
        ]
        base_features: dict[str, object] = {
            "search_complete": snapshot.search_complete,
            "candidate_count": len(candidates),
            "candidates": candidate_audits,
        }
        only = ordered[0]
        if (
            t3_accepts(
                scores=[item.score for item in scored],
                t3_accept=self._config.thresholds.t3_accept,
            )
            and only.score is not None  # implied; narrows the type
        ):
            return _DecisionOutcome(
                basis="t3_match",
                accepted=only.candidate,
                method="T3",
                confidence=only.score,
                decision_features={
                    **base_features,
                    "t3_outcome": "accepted",
                    "blocking_tier": only.candidate.blocking_tier,
                    "embedding_score": only.score,
                },
            )
        with self._engine.connect() as connection:
            mention_source, sources = recognition_sources(
                connection=connection,
                deployment_id=deployment_id,
                mention_claim_id=claim.claim_id,
                salient={
                    state.candidate.entity_id: state.salient_rows
                    for state in snapshot.states
                    if state.candidate.has_profile_evidence
                },
            )
        answer = self._t4(
            mention=reference.name,
            context=claim.claim_text,
            scored=ordered,
            mention_source=mention_source,
            sources=sources,
            meter=meter,
            call_key=f"{call_key}:t4",
        )
        return _DecisionOutcome(
            basis=answer.basis,
            accepted=answer.selected,
            method=T4_TIER,
            confidence=answer.probability,
            decision_features={
                **base_features,
                "t3_outcome": _t3_outcome(scored=scored),
                "t4": answer.audit,
            },
        )

    def _t3_scores(
        self,
        *,
        deployment_id: UUID,
        reference: EntityRef,
        claim: ClaimForNormalization,
        states: tuple[_CandidateState, ...],
        meter: CostMeterPort | None,
        call_key: str,
    ) -> tuple[_T3Score, ...]:
        """Score current profiles and retain fixed diagnostic gates for others."""
        if not any(state.profile_gate == "current" for state in states):
            return tuple(
                _T3Score(candidate=state.candidate, score=None, gate=state.profile_gate)
                for state in states
            )
        query_vector = self._embed(
            surface=mention_profile_embedding_input(
                name=reference.name, claim_context=claim.claim_text
            ),
            meter=meter,
            call_key=call_key,
        )
        with self._engine.connect() as connection:
            by_id = {
                row["entity_id"]: row
                for row in connection.execute(
                    _ENTITY_VECTOR_SCORES,
                    {
                        "deployment_id": deployment_id,
                        "entity_ids": [state.candidate.entity_id for state in states],
                        "embedding_model": self._embedding_model,
                        "input_policy": ENTITY_INPUT_POLICY,
                        "query_vector": _vector_literal(query_vector),
                    },
                ).mappings()
            }
        scored: list[_T3Score] = []
        for state in states:
            candidate = state.candidate
            if state.profile_gate != "current":
                scored.append(
                    _T3Score(candidate=candidate, score=None, gate=state.profile_gate)
                )
                continue
            stored = by_id.get(candidate.entity_id)
            if (
                stored is None
                or stored["embedding_missing"]
                or stored["embedding_model"] != self._embedding_model
                or stored["embedding_input_policy_version"] != ENTITY_INPUT_POLICY
            ):
                scored.append(
                    _T3Score(
                        candidate=candidate,
                        score=None,
                        gate="embedding_missing_or_wrong_generation",
                    )
                )
                continue
            assert candidate.profile_summary is not None
            expected_hash = embedding_text_hash(
                entity_profile_embedding_input(
                    canonical_name=candidate.canonical_name,
                    profile_summary=candidate.profile_summary,
                    salient_facts=candidate.salient_facts,
                )
            )
            if stored["embedding_text_hash"] != expected_hash:
                scored.append(
                    _T3Score(
                        candidate=candidate, score=None, gate="embedding_hash_mismatch"
                    )
                )
                continue
            scored.append(
                _T3Score(
                    candidate=candidate, score=float(stored["score"]), gate="scored"
                )
            )
        return tuple(scored)

    def _t4(
        self,
        *,
        mention: str,
        context: str,
        scored: tuple[_T3Score, ...],
        mention_source: Provenance | None,
        sources: dict[UUID, tuple[Provenance, ...]],
        meter: CostMeterPort | None,
        call_key: str,
    ) -> _T4Answer:
        """Ask the shared recognition question once and apply §3.2's rule.

        The state, options, question and answer validation come from
        ``spine/recognition_question.py``, the exact contract
        ``t4_match_accept`` is calibrated against.
        """
        by_key = {str(item.candidate.entity_id): item.candidate for item in scored}
        request = recognition_request(
            mention=mention,
            claim=context,
            mention_source=mention_source,
            candidates=tuple(
                RecognitionCandidate(
                    key=str(item.candidate.entity_id),
                    canonical_name=item.candidate.canonical_name,
                    aliases=item.candidate.aliases,
                    profile=item.candidate.profile_summary,
                    facts=item.candidate.salient_facts,
                    t3_score=item.score,
                    t3_gate=item.gate,
                    sources=sources.get(item.candidate.entity_id, ()),
                )
                for item in scored
            ),
        )
        receipt_key = f"{call_key}:jev"
        try:
            answers, usage = self._systemone.evaluate(
                model=self._wire_model,
                state=request.state,
                questions=recognition_question(options=request.options),
            )
        except (ProviderAccountingError, ProviderInvalidResponseError):
            raise
        except ProviderCallError as error:
            cause = error.__cause__
            if isinstance(
                cause, (ProviderAccountingError, ProviderCostEvidenceRejected)
            ):
                # A possibly billed error response whose cost could not be
                # recorded: accounting first, terminal, never retried as an
                # outage (§3.2). Unlinked first, so the chain stays acyclic.
                error.__cause__ = None
                raise cause  # noqa: B904 — the wrapper becomes its context
            raise _classified_jev_failure(
                error=error, meter=meter, receipt_key=receipt_key
            ) from error
        try:
            answer = validate_recognition_answer(
                answers=answers, options=request.options
            )
        except ProviderInvalidResponseError as error:
            # the worker meters a retryable failure from the usage it carries
            raise ProviderInvalidResponseError(str(error), usage=usage) from error
        if meter is not None:
            meter.record(call_key=receipt_key, tier=T4_TIER, usage=usage)
        threshold = self._config.thresholds.t4_match_accept
        basis = recognition_basis(answer=answer, t4_match_accept=threshold)
        return _T4Answer(
            basis=basis,
            selected=(
                by_key[request.handles[answer.choice]] if basis == "t4_match" else None
            ),
            probability=answer.probability,
            audit={
                "engine": "jev",
                "release": self._config.t4_release,
                "question_version": RECOGNITION_QUESTION_VERSION,
                "served_model": usage.model_name,
                "handles": dict(request.handles),
                "selectable": [
                    option for option in request.options if option in request.handles
                ],
                "choice": answer.choice,
                "probabilities": answer.probabilities,
                "threshold": threshold,
            },
        )

    def _record_document_default(
        self,
        *,
        connection: Connection,
        mention_id: UUID | None,
        deployment_id: UUID,
        reference: EntityRef,
        claim: ClaimForNormalization,
        lemma: str,
        entity: _DocumentEntity,
        features: dict[str, object],
    ) -> ResolvedEntity:
        """Assign a mention to the document's default with zero confidence."""
        return self._record(
            connection=connection,
            decision_id=uuid4(),
            mention_id=mention_id,
            deployment_id=deployment_id,
            reference=reference,
            claim=claim,
            lemma=lemma,
            entity_id=entity.entity_id,
            method="T0",
            confidence=0.0,
            features={
                **features,
                "recognition_basis": "document_default",
                **entity.source_features,
            },
            created=False,
        )

    def _mint(
        self,
        *,
        connection: Connection,
        decision_id: UUID,
        mention_id: UUID | None,
        deployment_id: UUID,
        reference: EntityRef,
        claim: ClaimForNormalization,
        lemma: str,
        method: str,
        confidence: float,
        features: dict[str, object],
    ) -> ResolvedEntity:
        """Create an ordinary canonical entity + alias with no name-only vector."""
        entity_id = uuid4()
        connection.execute(
            _INSERT_ENTITY,
            {
                "entity_id": entity_id,
                "deployment_id": deployment_id,
                "canonical_name": reference.name,
                "normalized_name": lemma,
            },
        )
        return self._record(
            connection=connection,
            decision_id=decision_id,
            mention_id=mention_id,
            deployment_id=deployment_id,
            reference=reference,
            claim=claim,
            lemma=lemma,
            entity_id=entity_id,
            method=method,
            confidence=confidence,
            features={**features, "lemma": lemma, "novelty": True},
            created=True,
        )

    def _record(
        self,
        *,
        connection: Connection,
        decision_id: UUID,
        mention_id: UUID | None,
        deployment_id: UUID,
        reference: EntityRef,
        claim: ClaimForNormalization,
        lemma: str,
        entity_id: UUID,
        method: str,
        confidence: float,
        features: dict[str, object],
        created: bool,
    ) -> ResolvedEntity:
        """Write the mention + append-only verdict; return the resolution."""
        emitted = reference.mention_surface()
        if surface_appears_in_claim(surface=emitted, claim_text=claim.claim_text):
            source_text = emitted
        elif surface_appears_in_claim(
            surface=reference.name, claim_text=claim.claim_text
        ):
            source_text = reference.name
        else:
            source_text = None
        surface = source_text if source_text is not None else reference.name
        surface_lemma = normalized_lemma(surface=surface)
        mention_id = mention_id if mention_id is not None else uuid4()
        connection.execute(
            _INSERT_MENTION,
            {
                "mention_id": mention_id,
                "deployment_id": deployment_id,
                "surface_form": surface,
                "lemma": surface_lemma,
                "canonical_name_form": reference.name,
                "claim_id": claim.claim_id,
                "chunk_id": claim.chunk_id,
                "doc_id": claim.doc_id,
            },
        )
        self._upsert_alias(
            connection=connection,
            deployment_id=deployment_id,
            entity_id=entity_id,
            alias_text=reference.name,
            lemma=lemma,
            provenance="llm_canonical",
        )
        if source_text is not None:
            self._upsert_alias(
                connection=connection,
                deployment_id=deployment_id,
                entity_id=entity_id,
                alias_text=source_text,
                lemma=normalized_lemma(surface=source_text),
                provenance="source",
            )
        connection.execute(
            _INSERT_DECISION,
            {
                "decision_id": decision_id,
                "deployment_id": deployment_id,
                "mention_id": mention_id,
                "entity_id": entity_id,
                "method": method,
                "confidence": confidence,
                "is_new_entity": created,
                "features": {
                    **features,
                    "document_t0": {
                        "contract": DOCUMENT_BINDING_GENERATION,
                        "doc_id": str(claim.doc_id),
                        "canonical_lemma": lemma,
                    },
                },
                "resolver_version": self._config.resolver_version,
            },
        )
        connection.execute(  # keep the blast-radius input warm (registries §6)
            _BUMP_MENTION_COUNT,
            {"deployment_id": deployment_id, "entity_id": entity_id},
        )
        return ResolvedEntity(
            entity_id=entity_id, created=created, decision_id=decision_id
        )

    def _upsert_alias(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        entity_id: UUID,
        alias_text: str,
        lemma: str,
        provenance: str,
    ) -> None:
        """Insert or refresh one alias row (source or llm_canonical)."""
        connection.execute(
            _UPSERT_ALIAS,
            {
                "alias_id": uuid4(),
                "deployment_id": deployment_id,
                "entity_id": entity_id,
                "alias_text": alias_text,
                "lemma": lemma,
                "provenance": provenance,
            },
        )

    def _embed(
        self, *, surface: str, meter: CostMeterPort | None, call_key: str
    ) -> tuple[float, ...]:
        """One profile/query embedding through the configured port (D63)."""
        response = self._model_provider.embed(
            request=EmbeddingRequest(
                model=self._embedding_model,
                texts=(surface,),
                dimensions=P1_VECTOR_DIMENSIONS,
            )
        )
        if meter is not None:
            meter.record(call_key=call_key, tier="T3", usage=response.usage)
        return response.vectors[0]


def recognition_mention_id(
    *, deployment_id: UUID, claim_id: UUID, coordinate: RecognitionCoordinate
) -> UUID:
    """The deterministic mention id of one recognized reference (§3.3.4)."""
    return uuid5(
        _RECOGNITION_MENTION_NAMESPACE,
        json.dumps(
            [
                str(deployment_id),
                str(claim_id),
                coordinate.normalizer_version,
                coordinate.output_coordinate,
            ],
            separators=(",", ":"),
        ),
    )


def _classified_jev_failure(
    *, error: ProviderCallError, meter: CostMeterPort | None, receipt_key: str
) -> ProviderCallError:
    """Classify a failed T4 call in D166's order (§3.2 Failures).

    An unknown model, then any other outage, becomes a dependency-unavailable
    error that keeps the call's usage (the worker boundary meters it). A
    400/413/422 refusal is non-retryable; its usage, if any, is metered here
    because the worker does not meter non-retryable failures, and the error
    keeps it only when there is no meter, so nothing meters it twice.
    """
    if jev_model_unknown(error=error):
        return RecognitionJevUnavailableError(
            "recognition_jev_model_unknown: the Jev route does not serve the pinned"
            f" recognition release: {error}",
            code="recognition_jev_model_unknown",
            usage=error.usage,
            status_code=error.status_code,
        )
    if jev_unavailable(error=error):
        return RecognitionJevUnavailableError(
            f"recognition_jev_unavailable: Jev is unavailable: {error}",
            code="recognition_jev_unavailable",
            usage=error.usage,
            status_code=error.status_code,
        )
    if meter is not None and error.usage is not None:
        meter.record(
            call_key=f"{receipt_key}:failure",
            tier=T4_TIER,
            usage=error.usage,
            outcome="provider_error",
        )
    return RecognitionJevRefusedError(
        f"recognition_jev_refused: Jev refused this request: {error}",
        usage=error.usage if meter is None else None,
        status_code=error.status_code,
    )


def seed_resolver_version(
    *, engine: Engine, deployment_id: UUID, config: ResolverConfig
) -> None:
    """Register the cascade configuration once (immutable per version, D22).

    Re-seeding an identical definition is a no-op; a DIFFERENT definition
    under the same version string is a hard error — change the numbers, mint
    a new version. Thresholds are starting points until curves exist.
    """
    definition = _config_definition(config=config)
    stored = _stored_config(
        engine=engine,
        deployment_id=deployment_id,
        resolver_version=config.resolver_version,
    )
    if stored is not None:
        if stored != definition:
            raise ResolverVersionConflictError(
                f"resolver version {config.resolver_version!r} already registered "
                "with a different definition; mint a new version string"
            )
        return
    with engine.begin() as connection:
        connection.execute(
            _SEED_RESOLVER_VERSION,
            {
                "deployment_id": deployment_id,
                "resolver_version": config.resolver_version,
                **definition,
            },
        )


def _stored_config(
    *, engine: Engine, deployment_id: UUID, resolver_version: str
) -> dict[str, object] | None:
    """The registered definition for a version, or None if unregistered."""
    with engine.connect() as connection:
        row = (
            connection.execute(
                _SELECT_RESOLVER_VERSION,
                {"deployment_id": deployment_id, "resolver_version": resolver_version},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        return None
    return {"tier_config": row["tier_config"], "thresholds": row["thresholds"]}


def _config_definition(*, config: ResolverConfig) -> dict[str, object]:
    """The comparable stored form of one in-memory config.

    The route-independent ``t4_release`` is part of the definition; the
    route's wire id is not, so switching routes never changes it (§3.2).
    """
    return {
        "tier_config": {
            "order": ["T0", "T1", "T2", "T3", T4_TIER],
            "trigram_floor": config.trigram_floor,
            "blocking_limit": config.blocking_limit,
            "t4_engine": "jev",
            "t4_release": config.t4_release,
            "t4_question_version": RECOGNITION_QUESTION_VERSION,
        },
        "thresholds": config.thresholds.model_dump(),
    }


def _t3_outcome(*, scored: tuple[_T3Score, ...]) -> str:
    """Collapse candidate gates to one deterministic aggregate outcome."""
    if not scored:
        raise ValueError("T3 outcome requires at least one candidate")
    if len(scored) > 1:
        return "multiple_candidates"
    only = next(iter(scored))
    if only.gate != "scored":
        return only.gate
    return "below_threshold"


def _provider_free_candidate_features(
    *, snapshot: _CandidateSnapshot
) -> dict[str, object]:
    """Audit the candidate evidence on a decision made without T3 or T4."""
    scored = tuple(
        _T3Score(candidate=state.candidate, score=None, gate=state.profile_gate)
        for state in snapshot.states
    )
    return {
        "search_complete": snapshot.search_complete,
        "candidate_count": len(scored),
        "t3_outcome": _t3_outcome(scored=scored) if scored else "profile_missing",
        "candidates": [
            {
                "entity_id": str(item.candidate.entity_id),
                "blocking_tier": item.candidate.blocking_tier,
                "t3_gate": item.gate,
                "selectable": item.candidate.has_profile_evidence,
            }
            for item in scored
        ],
    }


def _cosine(a: tuple[float, ...], b: tuple[float, ...] | None) -> float:
    """Cosine similarity; a candidate without a profile vector scores 0."""
    if b is None or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _snapshot_digest(*, snapshot: _ResolutionSnapshot) -> str:
    """Attest bounded decision inputs without duplicating erasable profile prose."""
    payload = {
        "search_complete": snapshot.candidates.search_complete,
        "candidates": [
            {
                **state.candidate.model_dump(mode="json"),
                "profile_gate": state.profile_gate,
            }
            for state in snapshot.candidates.states
        ],
        "document_binding_generation": snapshot.document_pair.generation,
        "document_binding_separated": snapshot.document_pair.separated,
        "document_entities": [
            {
                "entity_id": str(entity.entity_id),
                "anchor_decision_id": (
                    str(entity.anchor.decision_id)
                    if entity.anchor is not None
                    else None
                ),
                "anchor_confidence": (
                    entity.anchor.confidence if entity.anchor is not None else None
                ),
            }
            for entity in snapshot.document_pair.entities
        ],
    }
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _vector_literal(vector: tuple[float, ...]) -> str:
    """Serialize the fixed D94 vector for PostgreSQL's vector input type."""
    if len(vector) != P1_VECTOR_DIMENSIONS:
        raise ValueError(
            f"P1 vector has {len(vector)} dimensions; expected {P1_VECTOR_DIMENSIONS}"
        )
    return "[" + ",".join(repr(value) for value in vector) + "]"


_LOCK_LEMMA = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")

_LOCK_IDENTITY_SHARED = text(
    "SELECT pg_advisory_xact_lock_shared(hashtextextended(:key, 0))"
)

_LIVE_SOURCE = text(
    """
    SELECT doc_id FROM documents
    WHERE deployment_id = :deployment_id AND doc_id = :doc_id
      AND deleted_at IS NULL
    FOR SHARE
    """
)

_COMMITTED_DECISION = text(
    """
    SELECT decision_id, entity_id, is_new_entity
    FROM resolution_decisions
    WHERE deployment_id = :deployment_id
      AND mention_id = :mention_id
      AND superseded_by IS NULL
      AND decided_at >= :normalized_at
    ORDER BY decided_at DESC, decision_id
    LIMIT 1
    """
)
"""A reference's live decision since its normalization (``ix_resdec_live``).

``decided_at >= normalized_at`` prunes every partition older than the
publication; only these partitions are probed, even for a late replay."""

_ACTIVE_CANONICAL_ENTITY = text(
    """
    WITH RECURSIVE chain AS (
      SELECT entity_id, merged_into, status, ARRAY[entity_id] AS path
      FROM entities
      WHERE deployment_id = :deployment_id AND entity_id = :entity_id
      UNION ALL
      SELECT entity.entity_id, entity.merged_into, entity.status,
             chain.path || entity.entity_id
      FROM entities entity JOIN chain ON entity.entity_id = chain.merged_into
      WHERE entity.deployment_id = :deployment_id
        AND chain.status = 'merged' AND NOT entity.entity_id = ANY(chain.path)
    )
    SELECT entity_id FROM chain WHERE status = 'active' AND merged_into IS NULL
    """
)

_DOCUMENT_PAIR_ENTITIES: Final = text(
    f"""
    WITH RECURSIVE deployment AS MATERIALIZED (
      SELECT document_binding_generation
      FROM deployments
      WHERE deployment_id = :deployment_id
    ), counted_bindings AS MATERIALIZED (
      SELECT binding.entity_id, binding.anchor_decision_id, binding.anchor_decided_at
      FROM document_entity_bindings binding
      JOIN deployment
        ON deployment.document_binding_generation = :contract
      WHERE binding.deployment_id = :deployment_id
        AND binding.doc_id = :doc_id
        AND binding.canonical_lemma = :lemma
        AND binding.recorded_contract = ANY(CAST(:counted AS text[]))
    ), chain AS (
      SELECT binding.entity_id AS bound_entity_id,
             entity.entity_id, entity.merged_into, entity.status,
             ARRAY[entity.entity_id] AS path
      FROM counted_bindings binding
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = binding.entity_id
      UNION ALL
      SELECT chain.bound_entity_id, entity.entity_id, entity.merged_into,
             entity.status, chain.path || entity.entity_id
      FROM entities entity JOIN chain ON entity.entity_id = chain.merged_into
      WHERE entity.deployment_id = :deployment_id
        AND chain.status = 'merged' AND NOT entity.entity_id = ANY(chain.path)
    ), pair_entities AS (
      SELECT DISTINCT ON (chain.entity_id)
             chain.entity_id, source.decision_id AS anchor_decision_id,
             source.decided_at AS anchor_decided_at,
             source.confidence AS anchor_confidence
      FROM chain
      JOIN counted_bindings binding ON binding.entity_id = chain.bound_entity_id
      LEFT JOIN resolution_decisions source
        ON source.deployment_id = :deployment_id
       AND source.decision_id = binding.anchor_decision_id
       AND source.decided_at = binding.anchor_decided_at
       AND source.superseded_by IS NULL
       AND source.decided_by = 'auto'
       AND source.entity_id = binding.entity_id
       AND source.features ->> 'recognition_basis' = ANY(CAST(:anchor_bases AS text[]))
       AND source.features -> 'document_t0' ->> 'contract' = :contract
       AND source.features -> 'document_t0' ->> 'doc_id' = CAST(:doc_id AS text)
       AND source.features -> 'document_t0' ->> 'canonical_lemma' = :lemma
       AND EXISTS (
         SELECT 1
         FROM mentions mention
         JOIN claims cl
           ON cl.deployment_id = mention.deployment_id
          AND cl.claim_id = mention.claim_id
         WHERE mention.deployment_id = source.deployment_id
           AND mention.mention_id = source.mention_id
           AND {LIVE_CARRIAGE_SQL}
       )
      WHERE chain.status = 'active' AND chain.merged_into IS NULL
      ORDER BY chain.entity_id, source.decided_at DESC NULLS LAST,
               source.decision_id DESC NULLS LAST
    )
    SELECT deployment.document_binding_generation,
           pair_entities.entity_id, pair_entities.anchor_decision_id,
           pair_entities.anchor_decided_at, pair_entities.anchor_confidence
    FROM deployment
    LEFT JOIN pair_entities ON true
    ORDER BY pair_entities.entity_id
    """
)
"""Live roots of counted bindings and each root's newest valid anchor (§3.1.2).

The shared identity epoch stabilizes merge redirects, and the lineage lock
serializes the read with changes to the document's live carriage."""

_EXPLICITLY_SEPARATED = text(
    """
    WITH RECURSIVE others AS MATERIALIZED (
      SELECT DISTINCT binding.entity_id
      FROM document_entity_bindings binding
      WHERE binding.deployment_id = :deployment_id
        AND binding.doc_id = :doc_id
        AND binding.canonical_lemma = :lemma
        AND binding.entity_id <> :anchored
    ), up(entity_id, merged_into, status, path) AS (   -- each one's live root
      SELECT entity.entity_id, entity.merged_into, entity.status,
             ARRAY[entity.entity_id]
      FROM others
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = others.entity_id
      UNION ALL
      SELECT entity.entity_id, entity.merged_into, entity.status,
             up.path || entity.entity_id
      FROM up
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = up.merged_into
      WHERE up.status = 'merged' AND NOT entity.entity_id = ANY(up.path)
    ), other_roots AS MATERIALIZED (
      SELECT DISTINCT entity_id AS root_id
      FROM up
      WHERE status = 'active' AND merged_into IS NULL
        AND entity_id <> :anchored
    ),"""
    + CLOSURE_MEMBERS_SQL.format(
        # No other bound root: nothing to separate, so no closure is walked.
        roots=(
            "SELECT CAST(:anchored AS uuid) WHERE EXISTS (SELECT 1 FROM other_roots)"
            " UNION SELECT root_id FROM other_roots"
        )
    )
    + """
    SELECT EXISTS (   -- by endpoint, in both orientations: never closure x closure
      SELECT 1
      FROM members anchored_member
      JOIN resolution_exclusions x
        ON x.deployment_id = :deployment_id
       AND x.entity_id_low = anchored_member.entity_id
      JOIN members other_member
        ON other_member.entity_id = x.entity_id_high
       AND other_member.root_id <> :anchored
      WHERE anchored_member.root_id = :anchored
        AND x.basis = 'human'
        AND x.is_effective
      UNION ALL
      SELECT 1
      FROM members anchored_member
      JOIN resolution_exclusions x
        ON x.deployment_id = :deployment_id
       AND x.entity_id_high = anchored_member.entity_id
      JOIN members other_member
        ON other_member.entity_id = x.entity_id_low
       AND other_member.root_id <> :anchored
      WHERE anchored_member.root_id = :anchored
        AND x.basis = 'human'
        AND x.is_effective
    )
    """
)
"""Explicit separation (§3.1.2): a cannot-link between any member of the
sole root's closure and any member of the closure of another entity bound to the
document and lemma, under any contract. D166's cross-closure lookup restricted
to its explicit arm; the identity epoch held shared keeps closures still."""

_PAIR_REACHABLE = text(
    """
    SELECT similarity(:a, :b) >= :floor
        OR daitch_mokotoff(:a) && daitch_mokotoff(:b)
    """
)

_T0_CANDIDATES = text(
    """
    WITH exact AS MATERIALIZED (
        SELECT aliases.entity_id, min(aliases.first_seen) AS first_seen
        FROM aliases
        WHERE aliases.deployment_id = :deployment_id
          AND aliases.normalized_lemma = :lemma
        GROUP BY aliases.entity_id
    )
    SELECT entities.entity_id, entities.canonical_name,
           1.0::double precision AS trigram_score,
           'T0'::text AS blocking_tier
    FROM exact
    JOIN entities ON entities.deployment_id = :deployment_id
                 AND entities.entity_id = exact.entity_id
    WHERE entities.deployment_id = :deployment_id
      AND entities.status = 'active'
    ORDER BY exact.first_seen, entities.entity_id
    LIMIT :limit
    """
)

_DOCUMENT_PAIR_CANDIDATES: Final = text(
    """
    SELECT entity_id, canonical_name, 1.0::double precision AS trigram_score,
           'T0'::text AS blocking_tier
    FROM entities
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
    """
)

_CANDIDATE_ALIASES = text(
    """
    WITH ranked AS (
        SELECT entity_id, alias_text,
               row_number() OVER (
                   PARTITION BY entity_id ORDER BY min(first_seen), alias_text
               ) AS position
        FROM aliases
        WHERE deployment_id = :deployment_id
          AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
        GROUP BY entity_id, alias_text
    )
    SELECT entity_id, alias_text
    FROM ranked
    WHERE position <= :limit
    ORDER BY entity_id, position
    """
)

_T1_T2_BLOCK = text(
    """
    WITH t1 AS (
        SELECT DISTINCT ON (aliases.entity_id)
               aliases.entity_id,
               similarity(aliases.normalized_lemma, :lemma) AS score
        FROM aliases
        WHERE aliases.deployment_id = :deployment_id
          AND similarity(aliases.normalized_lemma, :lemma) >= :floor
        ORDER BY aliases.entity_id, score DESC
    ),
    t2 AS (
        SELECT DISTINCT aliases.entity_id
        FROM aliases
        WHERE aliases.deployment_id = :deployment_id
          AND daitch_mokotoff(aliases.normalized_lemma)
              && daitch_mokotoff(:lemma)
    )
    SELECT entities.entity_id, entities.canonical_name,
           coalesce(t1.score, 0.0) AS trigram_score,
           CASE WHEN t1.entity_id IS NOT NULL THEN 'T1' ELSE 'T2' END
               AS blocking_tier
    FROM entities
    LEFT JOIN t1 ON t1.entity_id = entities.entity_id
    LEFT JOIN t2 ON t2.entity_id = entities.entity_id
    WHERE entities.deployment_id = :deployment_id
      AND entities.status = 'active'
      AND (t1.entity_id IS NOT NULL OR t2.entity_id IS NOT NULL)
    ORDER BY coalesce(t1.score, 0.0) DESC,
             similarity(entities.normalized_name, :lemma) DESC,
             entities.created_at,
             entities.entity_id
    LIMIT :limit
    """
)

_ENTITY_VECTOR_SCORES = text(
    """
    SELECT entity_id, embedding IS NULL AS embedding_missing, embedding_model,
           embedding_input_policy_version, embedding_text_hash,
           CASE
             WHEN embedding IS NOT NULL
              AND embedding_model = :embedding_model
              AND embedding_input_policy_version = :input_policy
             THEN 1.0 - (embedding <=> CAST(:query_vector AS vector))
             ELSE NULL
           END AS score
    FROM entities
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
    """
)

_INSERT_ENTITY = text(
    """
    INSERT INTO entities (
        entity_id, deployment_id, canonical_name, normalized_name
    ) VALUES (
        :entity_id, :deployment_id, :canonical_name, :normalized_name
    )
    """
)

_UPSERT_ALIAS = text(
    """
    INSERT INTO aliases (
        alias_id, deployment_id, entity_id, alias_text, normalized_lemma, provenance
    ) VALUES (
        :alias_id, :deployment_id, :entity_id, :alias_text, :lemma, :provenance
    )
    ON CONFLICT (deployment_id, entity_id, normalized_lemma, provenance)
    DO UPDATE SET last_seen = now(), alias_text = EXCLUDED.alias_text
    """
)

_INSERT_MENTION = text(
    """
    INSERT INTO mentions (
        mention_id, deployment_id, surface_form, normalized_lemma,
        canonical_name_form, claim_id, chunk_id, doc_id
    ) VALUES (
        :mention_id, :deployment_id, :surface_form, :lemma,
        :canonical_name_form, :claim_id, :chunk_id, :doc_id
    )
    """
)

_INSERT_DECISION = text(
    """
    INSERT INTO resolution_decisions (
        decision_id, deployment_id, mention_id, entity_id, method,
        confidence, is_new_entity, features, resolver_version
    ) VALUES (
        :decision_id, :deployment_id, :mention_id, :entity_id, :method,
        :confidence, :is_new_entity, :features, :resolver_version
    )
    """
).bindparams(bindparam("features", type_=JSON))

_SEED_RESOLVER_VERSION = text(
    """
    INSERT INTO resolver_versions (
        deployment_id, resolver_version, tier_config, thresholds
    ) VALUES (
        :deployment_id, :resolver_version, :tier_config, :thresholds
    )
    ON CONFLICT (deployment_id, resolver_version) DO NOTHING
    """
).bindparams(bindparam("tier_config", type_=JSON), bindparam("thresholds", type_=JSON))

_SELECT_RESOLVER_VERSION = text(
    """
    SELECT tier_config, thresholds FROM resolver_versions
    WHERE deployment_id = :deployment_id
      AND resolver_version = :resolver_version
    """
)

_BUMP_MENTION_COUNT = text(
    """
    UPDATE entities SET mention_count = mention_count + 1, updated_at = now()
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
    """
)
