"""Evidence-backed entity profile projection for T3/T4 resolution (D95)."""

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import OperationalError
from sqlalchemy.sql.elements import TextClause

from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.core.fact_label import deterministic_fact_label
from rememberstack.core.fact_windows import format_fact_temporal_annotation
from rememberstack.model import EmbeddingRequest
from rememberstack.model.fact_windows import FactWindow
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.p1_index import require_p1_vector
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError

PROFILE_SUMMARY_FACT_LIMIT: Final = 5
PROFILE_SALIENT_FACT_LIMIT: Final = 8
PROFILE_BACKFILL_BATCH_SIZE: Final = 100
PROFILE_EMBED_BATCH_SIZE: Final = 64
PROFILE_REFRESH_MAX_ATTEMPTS: Final = 3


@dataclass(frozen=True)
class EntityProfileEvidence:
    """Current cached summary plus the evidence-ranked statements behind it."""

    canonical_name: str
    profile_summary: str | None
    salient_facts: tuple[str, ...]


@dataclass(frozen=True)
class ProfileRefreshResult:
    """Outcome and complete attestation of one synchronous refresh attempt."""

    entity_id: UUID
    updated: bool
    has_evidence: bool
    input_hash: str | None
    salient_facts: tuple[str, ...]


@dataclass(frozen=True)
class ProfileBackfillResult:
    """Bounded-keyset backfill totals for one deployment."""

    scanned: int
    updated: int
    with_evidence: int


@dataclass(frozen=True)
class _PreparedProfile:
    """One unlocked provider input that must be revalidated before commit."""

    canonical_name: str
    profile_summary: str
    profile_input: str
    input_hash: str
    salient_facts: tuple[str, ...]


@dataclass(frozen=True)
class BatchProfileAttestation:
    """Locked current-profile attestation across a multi-slot clustering batch."""

    surviving_slot_indices: frozenset[int]
    current_profile_ids: frozenset[UUID]


class EntityProfileRefresher:
    """Rewrite one entity's disposable profile from current supported facts."""

    def __init__(
        self, *, engine: Engine, model_provider: ModelProviderPort, embedding_model: str
    ) -> None:
        """Bind the projection to its registry, embedder, and model generation."""
        self._engine = engine
        self._model_provider = model_provider
        self._embedding_model = embedding_model

    def refresh(
        self,
        *,
        deployment_id: UUID,
        entity_id: UUID,
        meter: CostMeterPort | None = None,
        call_key: str = "refresh_profile",
    ) -> ProfileRefreshResult:
        """Refresh by optimistic snapshot/revalidation; unchanged inputs are a no-op.

        Evidence and identity are snapshotted under their advisory locks. The
        transaction then closes before the provider call. A second locked
        transaction reconstructs the exact input; a changed hash discards the
        paid vector and retries instead of writing a stale projection.
        """
        for attempt in range(1, PROFILE_REFRESH_MAX_ATTEMPTS + 1):
            prepared = self._prepare(deployment_id=deployment_id, entity_id=entity_id)
            if isinstance(prepared, ProfileRefreshResult):
                return prepared
            response = self._model_provider.embed(
                request=EmbeddingRequest(
                    model=self._embedding_model,
                    texts=(prepared.profile_input,),
                    dimensions=P1_VECTOR_DIMENSIONS,
                )
            )
            if meter is not None:
                meter.record(
                    call_key=f"{call_key}:optimistic:{attempt}",
                    tier="profile_embed",
                    usage=response.usage,
                )
            vector_literal = _vector_literal(response.vectors[0])
            committed = self._commit_if_current(
                deployment_id=deployment_id,
                entity_id=entity_id,
                prepared=prepared,
                vector_literal=vector_literal,
            )
            if committed is not None:
                return committed
        raise ProfileRefreshContendedError(
            f"entity profile {entity_id} changed during "
            f"{PROFILE_REFRESH_MAX_ATTEMPTS} refresh attempts"
        )

    def _prepare(
        self, *, deployment_id: UUID, entity_id: UUID
    ) -> _PreparedProfile | ProfileRefreshResult:
        """Snapshot one exact provider input or finish a no-provider outcome."""
        with self._engine.begin() as connection:
            entity, facts = _locked_profile_state(
                connection=connection, deployment_id=deployment_id, entity_id=entity_id
            )
            terminal = _terminal_profile_result(
                connection=connection,
                deployment_id=deployment_id,
                entity_id=entity_id,
                entity=entity,
                facts=facts,
            )
            if terminal is not None:
                return terminal
            assert entity is not None
            prepared = _prepared_profile(entity=entity, facts=facts)
            if _profile_is_current(
                entity=entity,
                profile_summary=prepared.profile_summary,
                embedding_model=self._embedding_model,
                input_hash=prepared.input_hash,
            ):
                return ProfileRefreshResult(
                    entity_id=entity_id,
                    updated=False,
                    has_evidence=True,
                    input_hash=prepared.input_hash,
                    salient_facts=facts,
                )
            # Provider failure must leave ambiguity, not a stale vector that
            # another identity path can consume before this work retries.
            _clear_profile(
                connection=connection, deployment_id=deployment_id, entity_id=entity_id
            )
            return prepared

    def _commit_if_current(
        self,
        *,
        deployment_id: UUID,
        entity_id: UUID,
        prepared: _PreparedProfile,
        vector_literal: str,
    ) -> ProfileRefreshResult | None:
        """Write only when the locked current input still matches the snapshot."""
        with self._engine.begin() as connection:
            entity, facts = _locked_profile_state(
                connection=connection, deployment_id=deployment_id, entity_id=entity_id
            )
            terminal = _terminal_profile_result(
                connection=connection,
                deployment_id=deployment_id,
                entity_id=entity_id,
                entity=entity,
                facts=facts,
            )
            if terminal is not None:
                return terminal
            assert entity is not None
            current = _prepared_profile(entity=entity, facts=facts)
            if current.input_hash != prepared.input_hash:
                return None
            if _profile_is_current(
                entity=entity,
                profile_summary=current.profile_summary,
                embedding_model=self._embedding_model,
                input_hash=current.input_hash,
            ):
                return ProfileRefreshResult(
                    entity_id=entity_id,
                    updated=False,
                    has_evidence=True,
                    input_hash=current.input_hash,
                    salient_facts=facts,
                )
            result = connection.execute(
                _UPDATE_PROFILE,
                {
                    "deployment_id": deployment_id,
                    "entity_id": entity_id,
                    "profile_summary": current.profile_summary,
                    "embedding": vector_literal,
                    "embedding_model": self._embedding_model,
                    "input_policy": ENTITY_INPUT_POLICY,
                    "text_hash": current.input_hash,
                },
            )
            if result.rowcount != 1:
                raise RuntimeError(
                    f"clusterable entity {entity_id} vanished during refresh"
                )
            return ProfileRefreshResult(
                entity_id=entity_id,
                updated=True,
                has_evidence=True,
                input_hash=current.input_hash,
                salient_facts=facts,
            )

    def _prepare_batch(
        self, *, deployment_id: UUID, entity_ids: tuple[UUID, ...]
    ) -> tuple[dict[UUID, ProfileRefreshResult], list[tuple[UUID, _PreparedProfile]]]:
        """Prepare one bounded chunk, fail-closed clearing stale/empty profiles."""
        ordered_ids = tuple(dict.fromkeys(entity_ids))
        if not ordered_ids:
            return {}, []
        with self._engine.begin() as connection:
            connection.execute(_SET_PROFILE_TIMEOUTS)
            _acquire_profile_lock(
                connection=connection,
                statement=_LOCK_IDENTITY_SHARED,
                key=f"{deployment_id}:identity-epoch",
            )
            closures = _load_profile_member_closures(
                connection=connection,
                deployment_id=deployment_id,
                entity_ids=ordered_ids,
            )
            obs_keys = sorted(
                {
                    f"{deployment_id}:obs:{member_id}"
                    for members in closures.values()
                    for member_id in members
                }
            )
            _acquire_profile_locks_batch(connection=connection, keys=obs_keys)
            entity_rows = (
                connection.execute(
                    _SELECT_ENTITIES_FOR_UPDATE,
                    {"deployment_id": deployment_id, "entity_ids": list(ordered_ids)},
                )
                .mappings()
                .all()
            )
            entities_by_id = {UUID(str(row["entity_id"])): row for row in entity_rows}
            clusterable_ids = tuple(
                entity_id
                for entity_id in ordered_ids
                if (row := entities_by_id.get(entity_id)) is not None
                and str(row["status"]) in {"active", "merged"}
            )
            facts_by_id = _load_salient_facts_many(
                connection=connection,
                deployment_id=deployment_id,
                entity_ids=clusterable_ids,
            )
            completed: dict[UUID, ProfileRefreshResult] = {}
            prepared_items: list[tuple[UUID, _PreparedProfile]] = []
            empty_or_inactive_ids: list[UUID] = []
            to_clear_ids: list[UUID] = []
            for entity_id in ordered_ids:
                entity = entities_by_id.get(entity_id)
                if entity is None:
                    completed[entity_id] = ProfileRefreshResult(
                        entity_id=entity_id,
                        updated=False,
                        has_evidence=False,
                        input_hash=None,
                        salient_facts=(),
                    )
                    continue
                facts = (
                    facts_by_id.get(entity_id, ())
                    if str(entity["status"]) in {"active", "merged"}
                    else ()
                )
                if str(entity["status"]) not in {"active", "merged"} or not facts:
                    empty_or_inactive_ids.append(entity_id)
                    to_clear_ids.append(entity_id)
                    continue
                prepared = _prepared_profile(entity=entity, facts=facts)
                if _profile_is_current(
                    entity=entity,
                    profile_summary=prepared.profile_summary,
                    embedding_model=self._embedding_model,
                    input_hash=prepared.input_hash,
                ):
                    completed[entity_id] = ProfileRefreshResult(
                        entity_id=entity_id,
                        updated=False,
                        has_evidence=True,
                        input_hash=prepared.input_hash,
                        salient_facts=facts,
                    )
                    continue
                # Provider failure must leave ambiguity, not a stale vector that
                # another identity path can consume before this work retries.
                to_clear_ids.append(entity_id)
                prepared_items.append((entity_id, prepared))
            cleared_ids: frozenset[UUID] = (
                _clear_profiles_many(
                    connection=connection,
                    deployment_id=deployment_id,
                    entity_ids=tuple(to_clear_ids),
                )
                if to_clear_ids
                else frozenset()
            )
            for entity_id in empty_or_inactive_ids:
                completed[entity_id] = ProfileRefreshResult(
                    entity_id=entity_id,
                    updated=entity_id in cleared_ids,
                    has_evidence=False,
                    input_hash=None,
                    salient_facts=(),
                )
            return completed, prepared_items

    def _commit_batch_if_current(
        self,
        *,
        deployment_id: UUID,
        batch: tuple[tuple[UUID, _PreparedProfile], ...],
        vector_literals: tuple[str, ...],
    ) -> tuple[dict[UUID, ProfileRefreshResult], list[UUID]]:
        """Revalidate and commit one embedded batch in a single transaction."""
        entity_ids = tuple(entity_id for entity_id, _ in batch)
        if not entity_ids:
            return {}, []
        with self._engine.begin() as connection:
            connection.execute(_SET_PROFILE_TIMEOUTS)
            _acquire_profile_lock(
                connection=connection,
                statement=_LOCK_IDENTITY_SHARED,
                key=f"{deployment_id}:identity-epoch",
            )
            closures = _load_profile_member_closures(
                connection=connection,
                deployment_id=deployment_id,
                entity_ids=entity_ids,
            )
            obs_keys = sorted(
                {
                    f"{deployment_id}:obs:{member_id}"
                    for members in closures.values()
                    for member_id in members
                }
            )
            _acquire_profile_locks_batch(connection=connection, keys=obs_keys)
            entity_rows = (
                connection.execute(
                    _SELECT_ENTITIES_FOR_UPDATE,
                    {"deployment_id": deployment_id, "entity_ids": list(entity_ids)},
                )
                .mappings()
                .all()
            )
            entities_by_id = {UUID(str(row["entity_id"])): row for row in entity_rows}
            clusterable_ids = tuple(
                entity_id
                for entity_id in entity_ids
                if (row := entities_by_id.get(entity_id)) is not None
                and str(row["status"]) in {"active", "merged"}
            )
            facts_by_id = _load_salient_facts_many(
                connection=connection,
                deployment_id=deployment_id,
                entity_ids=clusterable_ids,
            )
            completed: dict[UUID, ProfileRefreshResult] = {}
            retry: list[UUID] = []
            empty_or_inactive_ids: list[UUID] = []
            to_update: list[tuple[UUID, _PreparedProfile, str]] = []
            for (entity_id, prepared), vector_literal in zip(
                batch, vector_literals, strict=True
            ):
                entity = entities_by_id.get(entity_id)
                if entity is None:
                    completed[entity_id] = ProfileRefreshResult(
                        entity_id=entity_id,
                        updated=False,
                        has_evidence=False,
                        input_hash=None,
                        salient_facts=(),
                    )
                    continue
                facts = (
                    facts_by_id.get(entity_id, ())
                    if str(entity["status"]) in {"active", "merged"}
                    else ()
                )
                if str(entity["status"]) not in {"active", "merged"} or not facts:
                    empty_or_inactive_ids.append(entity_id)
                    continue
                current = _prepared_profile(entity=entity, facts=facts)
                if current.input_hash != prepared.input_hash:
                    retry.append(entity_id)
                    continue
                if _profile_is_current(
                    entity=entity,
                    profile_summary=current.profile_summary,
                    embedding_model=self._embedding_model,
                    input_hash=current.input_hash,
                ):
                    completed[entity_id] = ProfileRefreshResult(
                        entity_id=entity_id,
                        updated=False,
                        has_evidence=True,
                        input_hash=current.input_hash,
                        salient_facts=facts,
                    )
                    continue
                to_update.append((entity_id, current, vector_literal))
            if empty_or_inactive_ids:
                cleared_ids = _clear_profiles_many(
                    connection=connection,
                    deployment_id=deployment_id,
                    entity_ids=tuple(empty_or_inactive_ids),
                )
                for entity_id in empty_or_inactive_ids:
                    completed[entity_id] = ProfileRefreshResult(
                        entity_id=entity_id,
                        updated=entity_id in cleared_ids,
                        has_evidence=False,
                        input_hash=None,
                        salient_facts=(),
                    )
            if to_update:
                updated_ids = frozenset(
                    UUID(str(row_id))
                    for row_id in connection.execute(
                        _UPDATE_PROFILE_MANY,
                        {
                            "deployment_id": deployment_id,
                            "entity_ids": [entity_id for entity_id, _, _ in to_update],
                            "profile_summaries": [
                                current.profile_summary for _, current, _ in to_update
                            ],
                            "embeddings": [
                                vector_literal for _, _, vector_literal in to_update
                            ],
                            "text_hashes": [
                                current.input_hash for _, current, _ in to_update
                            ],
                            "embedding_model": self._embedding_model,
                            "input_policy": ENTITY_INPUT_POLICY,
                        },
                    ).scalars()
                )
                expected_ids = frozenset(entity_id for entity_id, _, _ in to_update)
                if updated_ids != expected_ids:
                    missing = sorted(expected_ids - updated_ids, key=str)
                    unexpected = sorted(updated_ids - expected_ids, key=str)
                    raise RuntimeError(
                        "clusterable entity batch update mismatch during refresh: "
                        f"missing={missing} unexpected={unexpected}"
                    )
                for entity_id, current, _ in to_update:
                    completed[entity_id] = ProfileRefreshResult(
                        entity_id=entity_id,
                        updated=True,
                        has_evidence=True,
                        input_hash=current.input_hash,
                        salient_facts=current.salient_facts,
                    )
            return completed, retry

    def refresh_many(
        self,
        *,
        deployment_id: UUID,
        entity_ids: tuple[UUID, ...],
        meter: CostMeterPort | None = None,
        call_key: str = "refresh_profile",
    ) -> tuple[ProfileRefreshResult, ...]:
        """Refresh live targets with bounded provider batches and revalidation."""
        with self._engine.connect() as connection:
            targets = profile_refresh_targets(
                connection=connection,
                deployment_id=deployment_id,
                entity_ids=entity_ids,
            )
        if not targets:
            return ()
        completed: dict[UUID, ProfileRefreshResult] = {}
        pending = targets
        for attempt in range(1, PROFILE_REFRESH_MAX_ATTEMPTS + 1):
            prepared: list[tuple[UUID, _PreparedProfile]] = []
            first_contention: ProfileRefreshContendedError | None = None
            for start in range(0, len(pending), PROFILE_EMBED_BATCH_SIZE):
                chunk = pending[start : start + PROFILE_EMBED_BATCH_SIZE]
                try:
                    chunk_completed, chunk_prepared = self._prepare_batch(
                        deployment_id=deployment_id, entity_ids=chunk
                    )
                except ProfileRefreshContendedError as exc:
                    if first_contention is None:
                        first_contention = exc
                    continue
                completed.update(chunk_completed)
                prepared.extend(chunk_prepared)
            if first_contention is not None:
                raise first_contention
            retry: list[UUID] = []
            for start in range(0, len(prepared), PROFILE_EMBED_BATCH_SIZE):
                batch = tuple(prepared[start : start + PROFILE_EMBED_BATCH_SIZE])
                response = self._model_provider.embed(
                    request=EmbeddingRequest(
                        model=self._embedding_model,
                        texts=tuple(item.profile_input for _, item in batch),
                        dimensions=P1_VECTOR_DIMENSIONS,
                    )
                )
                if meter is not None:
                    meter.record(
                        call_key=(
                            f"{call_key}:batch:{batch[0][0]}:optimistic:{attempt}"
                        ),
                        tier="profile_embed",
                        usage=response.usage,
                    )
                if len(response.vectors) != len(batch):
                    raise ValueError(
                        "profile embedding response count does not match request: "
                        f"{len(response.vectors)} != {len(batch)}"
                    )
                vector_literals = tuple(
                    _vector_literal(vector) for vector in response.vectors
                )
                batch_completed, batch_retry = self._commit_batch_if_current(
                    deployment_id=deployment_id,
                    batch=batch,
                    vector_literals=vector_literals,
                )
                completed.update(batch_completed)
                retry.extend(batch_retry)
            if not retry:
                return tuple(completed[entity_id] for entity_id in targets)
            pending = tuple(retry)
        changed = ", ".join(str(entity_id) for entity_id in pending)
        raise ProfileRefreshContendedError(
            "entity profiles changed during "
            f"{PROFILE_REFRESH_MAX_ATTEMPTS} refresh attempts: {changed}"
        )

    def refresh_for_facts(
        self,
        *,
        deployment_id: UUID,
        relation_ids: tuple[UUID, ...],
        observation_ids: tuple[UUID, ...],
        meter: CostMeterPort | None = None,
        call_key: str = "refresh_profile",
    ) -> tuple[ProfileRefreshResult, ...]:
        """Resolve changed fact endpoints and refresh their profile projections."""
        if not relation_ids and not observation_ids:
            return ()
        with self._engine.connect() as connection:
            entity_ids = tuple(
                connection.execute(
                    _SELECT_FACT_ENTITY_IDS,
                    {
                        "deployment_id": deployment_id,
                        "relation_ids": list(relation_ids),
                        "observation_ids": list(observation_ids),
                    },
                ).scalars()
            )
        return self.refresh_many(
            deployment_id=deployment_id,
            entity_ids=entity_ids,
            meter=meter,
            call_key=call_key,
        )

    def backfill(
        self,
        *,
        deployment_id: UUID,
        batch_size: int = PROFILE_BACKFILL_BATCH_SIZE,
        meter: CostMeterPort | None = None,
        call_key: str = "backfill_profile",
    ) -> ProfileBackfillResult:
        """Refresh every active/merged entity through bounded UUID-keyset pages.

        Deployment setup runs this after a profile-policy migration vacates
        legacy vectors and before it republishes the entity semantic channel.
        A failed run is safely resumable because each exact profile input is
        independently attested and debounced.
        """
        if batch_size < 1:
            raise ValueError("profile backfill batch_size must be positive")
        scanned = 0
        updated = 0
        with_evidence = 0
        after_id: UUID | None = None
        while True:
            with self._engine.connect() as connection:
                entity_ids = tuple(
                    connection.execute(
                        _SELECT_ACTIVE_ENTITY_PAGE,
                        {
                            "deployment_id": deployment_id,
                            "after_id": after_id,
                            "limit": batch_size,
                        },
                    ).scalars()
                )
            if not entity_ids:
                break
            results = self.refresh_many(
                deployment_id=deployment_id,
                entity_ids=entity_ids,
                meter=meter,
                call_key=call_key,
            )
            page_ids = frozenset(entity_ids)
            page_results = tuple(
                result for result in results if result.entity_id in page_ids
            )
            scanned += len(entity_ids)
            updated += sum(result.updated for result in page_results)
            with_evidence += sum(result.has_evidence for result in page_results)
            after_id = entity_ids[-1]
        return ProfileBackfillResult(
            scanned=scanned, updated=updated, with_evidence=with_evidence
        )


def load_entity_profile_evidence(
    *, connection: Connection, deployment_id: UUID, entity_id: UUID
) -> EntityProfileEvidence | None:
    """Load one candidate's current summary and independently selected facts."""
    return load_entity_profile_evidence_many(
        connection=connection, deployment_id=deployment_id, entity_ids=(entity_id,)
    ).get(entity_id)


def load_entity_profile_evidence_many(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> dict[UUID, EntityProfileEvidence]:
    """Load current profile evidence for a candidate batch in two queries."""
    requested = tuple(sorted(set(entity_ids), key=str))
    if not requested:
        return {}
    rows = (
        connection.execute(
            _SELECT_ACTIVE_ENTITIES,
            {"deployment_id": deployment_id, "entity_ids": list(requested)},
        )
        .mappings()
        .all()
    )
    facts_by_entity = _load_salient_facts_many(
        connection=connection,
        deployment_id=deployment_id,
        entity_ids=tuple(row["entity_id"] for row in rows),
    )
    return {
        row["entity_id"]: EntityProfileEvidence(
            canonical_name=str(row["canonical_name"]),
            profile_summary=(
                str(row["profile_summary"])
                if row["profile_summary"] is not None
                else None
            ),
            salient_facts=facts_by_entity.get(row["entity_id"], ()),
        )
        for row in rows
    }


def profile_summary(*, salient_facts: tuple[str, ...]) -> str:
    """Build the bounded deterministic blurb from the highest-ranked facts."""
    return "; ".join(salient_facts[:PROFILE_SUMMARY_FACT_LIMIT])


def current_profile_entity_ids(
    *,
    connection: Connection,
    deployment_id: UUID,
    entity_ids: tuple[UUID, ...],
    wait_for_locks: bool = True,
) -> frozenset[UUID] | None:
    """Lock and attest exact current profile inputs for clustering.

    The caller retains the transaction, and therefore the evidence locks,
    while it reads vectors and decides. Missing, stale, retired, or empty
    profiles are omitted so none can authorize either merge direction. A
    proposal-only caller may request nonblocking locks; ``None`` then means a
    busy member made this nomination defer to a later profile publication.
    """
    ordered_entity_ids = tuple(sorted(set(entity_ids), key=str))
    connection.execute(
        _LOCK_IDENTITY_SHARED, {"key": f"{deployment_id}:identity-epoch"}
    )
    member_ids: set[UUID] = set()
    for entity_id in ordered_entity_ids:
        member_ids.update(
            UUID(str(member_id))
            for member_id in connection.execute(
                _SELECT_PROFILE_MEMBER_IDS,
                {"deployment_id": deployment_id, "entity_id": entity_id},
            ).scalars()
        )
    for member_id in sorted(member_ids, key=str):
        result = connection.execute(
            _LOCK_ENTITY if wait_for_locks else _TRY_LOCK_ENTITY,
            {"key": f"{deployment_id}:obs:{member_id}"},
        )
        if not wait_for_locks and not bool(result.scalar_one()):
            return None

    current: set[UUID] = set()
    for entity_id in ordered_entity_ids:
        entity, facts = _locked_profile_state(
            connection=connection,
            deployment_id=deployment_id,
            entity_id=entity_id,
            configure_timeouts=False,
        )
        if entity is None or str(entity["status"]) not in {"active", "merged"}:
            continue
        if not facts:
            continue
        prepared = _prepared_profile(entity=entity, facts=facts)
        if _profile_input_is_current(
            entity=entity,
            profile_summary=prepared.profile_summary,
            input_hash=prepared.input_hash,
        ):
            current.add(entity_id)
    return frozenset(current)


def attest_profile_entities_batch(
    *,
    connection: Connection,
    deployment_id: UUID,
    slot_entity_ids: dict[int, tuple[UUID, ...]],
    wait_for_locks: bool,
) -> BatchProfileAttestation:
    """Lock and attest current profile inputs across a batched clustering window.

    Caller already holds the clustering lock and ``identity-epoch`` lock in
    this transaction. In blocking mode (``wait_for_locks=True``), every closure
    member's ``:obs:`` lock is acquired in strict ascending string order. In
    nonblocking mode (``wait_for_locks=False``), any slot touching an
    unacquired ``:obs:`` lock defers independently while uncontended slots
    proceed. Surviving entities always take waiting ``ORDER BY entity_id FOR
    UPDATE`` row locks so transient mention-count bumps never trigger spurious
    deferrals.
    """
    all_entity_ids = tuple(
        sorted({eid for ids in slot_entity_ids.values() for eid in ids}, key=str)
    )
    if not all_entity_ids:
        return BatchProfileAttestation(
            surviving_slot_indices=frozenset(slot_entity_ids),
            current_profile_ids=frozenset(),
        )
    closures = _load_profile_member_closures(
        connection=connection, deployment_id=deployment_id, entity_ids=all_entity_ids
    )
    all_member_ids = {
        member_id for members in closures.values() for member_id in members
    }
    obs_keys = sorted(
        f"{deployment_id}:obs:{member_id}" for member_id in all_member_ids
    )
    if wait_for_locks:
        if obs_keys:
            connection.execute(_LOCK_KEYS_BATCH, {"keys": obs_keys})
        surviving_indices = frozenset(slot_entity_ids)
    else:
        unacquired_keys: set[str] = set()
        if obs_keys:
            lock_rows = connection.execute(
                _TRY_LOCK_KEYS_BATCH, {"keys": obs_keys}
            ).all()
            unacquired_keys = {
                str(lock_key) for lock_key, acquired in lock_rows if not bool(acquired)
            }
        surviving_indices = frozenset(
            slot_idx
            for slot_idx, entity_ids in slot_entity_ids.items()
            if not any(
                f"{deployment_id}:obs:{member_id}" in unacquired_keys
                for entity_id in entity_ids
                for member_id in closures.get(entity_id, ())
            )
        )
    u_ok = tuple(
        sorted(
            {
                eid
                for slot_idx in surviving_indices
                for eid in slot_entity_ids[slot_idx]
            },
            key=str,
        )
    )
    if not u_ok:
        return BatchProfileAttestation(
            surviving_slot_indices=surviving_indices, current_profile_ids=frozenset()
        )
    entity_rows = (
        connection.execute(
            _SELECT_ENTITIES_FOR_UPDATE,
            {"deployment_id": deployment_id, "entity_ids": list(u_ok)},
        )
        .mappings()
        .all()
    )
    entities_by_id = {UUID(str(row["entity_id"])): row for row in entity_rows}
    clusterable_ids = tuple(
        entity_id
        for entity_id in u_ok
        if (row := entities_by_id.get(entity_id)) is not None
        and str(row["status"]) in {"active", "merged"}
    )
    facts_by_id = _load_salient_facts_many(
        connection=connection, deployment_id=deployment_id, entity_ids=clusterable_ids
    )
    current: set[UUID] = set()
    for entity_id in clusterable_ids:
        facts = facts_by_id.get(entity_id, ())
        if not facts:
            continue
        entity = entities_by_id[entity_id]
        prepared = _prepared_profile(entity=entity, facts=facts)
        if _profile_input_is_current(
            entity=entity,
            profile_summary=prepared.profile_summary,
            input_hash=prepared.input_hash,
        ):
            current.add(entity_id)
    return BatchProfileAttestation(
        surviving_slot_indices=surviving_indices, current_profile_ids=frozenset(current)
    )


def _load_profile_member_closures(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> dict[UUID, frozenset[UUID]]:
    """Load redirect-closure member IDs for a batch of entities in one query."""
    unique_ids = tuple(dict.fromkeys(entity_ids))
    if not unique_ids:
        return {}
    rows = connection.execute(
        _SELECT_PROFILE_MEMBER_IDS_MANY,
        {"deployment_id": deployment_id, "entity_ids": list(unique_ids)},
    ).all()
    grouped: dict[UUID, set[UUID]] = {}
    for profile_entity_id, member_entity_id in rows:
        grouped.setdefault(UUID(str(profile_entity_id)), set()).add(
            UUID(str(member_entity_id))
        )
    return {
        profile_id: frozenset(member_ids) for profile_id, member_ids in grouped.items()
    }


def _acquire_profile_locks_batch(*, connection: Connection, keys: list[str]) -> None:
    """Acquire pre-sorted advisory locks in one statement with 57014 translation."""
    if not keys:
        return
    try:
        connection.execute(_LOCK_KEYS_BATCH, {"keys": keys})
    except OperationalError as exc:
        cause = exc.orig
        if getattr(cause, "sqlstate", None) == "57014":
            raise ProfileRefreshContendedError(
                f"entity profile lock remained busy: {keys[0]}"
            ) from exc
        raise


def _clear_profiles_many(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> frozenset[UUID]:
    """Clear cached profile fields for a batch; return IDs whose rows changed."""
    unique_ids = tuple(dict.fromkeys(entity_ids))
    if not unique_ids:
        return frozenset()
    return frozenset(
        UUID(str(row_id))
        for row_id in connection.execute(
            _CLEAR_PROFILE_MANY,
            {"deployment_id": deployment_id, "entity_ids": list(unique_ids)},
        ).scalars()
    )


def _locked_profile_state(
    *,
    connection: Connection,
    deployment_id: UUID,
    entity_id: UUID,
    configure_timeouts: bool = True,
) -> tuple[RowMapping | None, tuple[str, ...]]:
    """Load one current profile input under bounded identity/evidence locks."""
    if configure_timeouts:
        connection.execute(text("SET LOCAL statement_timeout = '15s'"))
        connection.execute(
            text("SET LOCAL idle_in_transaction_session_timeout = '15s'")
        )
    _acquire_profile_lock(
        connection=connection,
        statement=_LOCK_IDENTITY_SHARED,
        key=f"{deployment_id}:identity-epoch",
    )
    entity = (
        connection.execute(
            _SELECT_ENTITY, {"deployment_id": deployment_id, "entity_id": entity_id}
        )
        .mappings()
        .one_or_none()
    )
    if entity is None:
        return None, ()
    member_ids = tuple(
        connection.execute(
            _SELECT_PROFILE_MEMBER_IDS,
            {"deployment_id": deployment_id, "entity_id": entity_id},
        ).scalars()
    )
    for member_id in sorted(set(member_ids), key=str):
        _acquire_profile_lock(
            connection=connection,
            statement=_LOCK_ENTITY,
            key=f"{deployment_id}:obs:{member_id}",
        )
    entity = (
        connection.execute(
            _SELECT_ENTITY_FOR_UPDATE,
            {"deployment_id": deployment_id, "entity_id": entity_id},
        )
        .mappings()
        .one_or_none()
    )
    if entity is None or str(entity["status"]) not in {"active", "merged"}:
        return entity, ()
    return entity, _load_salient_facts(
        connection=connection, deployment_id=deployment_id, entity_id=entity_id
    )


def _acquire_profile_lock(
    *, connection: Connection, statement: TextClause, key: str
) -> None:
    """Translate only an advisory-lock statement timeout into safe contention."""
    try:
        connection.execute(statement, {"key": key})
    except OperationalError as exc:
        cause = exc.orig
        if getattr(cause, "sqlstate", None) == "57014" and (
            statement is _LOCK_IDENTITY_SHARED or statement is _LOCK_ENTITY
        ):
            raise ProfileRefreshContendedError(
                f"entity profile lock remained busy: {key}"
            ) from exc
        raise


def _terminal_profile_result(
    *,
    connection: Connection,
    deployment_id: UUID,
    entity_id: UUID,
    entity: RowMapping | None,
    facts: tuple[str, ...],
) -> ProfileRefreshResult | None:
    """Return and apply a missing/inactive/empty outcome, else continue."""
    if entity is None:
        return ProfileRefreshResult(
            entity_id=entity_id,
            updated=False,
            has_evidence=False,
            input_hash=None,
            salient_facts=(),
        )
    if str(entity["status"]) in {"active", "merged"} and facts:
        return None
    updated = _clear_profile(
        connection=connection, deployment_id=deployment_id, entity_id=entity_id
    )
    return ProfileRefreshResult(
        entity_id=entity_id,
        updated=updated,
        has_evidence=False,
        input_hash=None,
        salient_facts=(),
    )


def _prepared_profile(
    *, entity: RowMapping, facts: tuple[str, ...]
) -> _PreparedProfile:
    """Build the deterministic provider input and exact attestation hash."""
    summary = profile_summary(salient_facts=facts)
    canonical_name = str(entity["canonical_name"])
    profile_input = entity_profile_embedding_input(
        canonical_name=canonical_name, profile_summary=summary, salient_facts=facts
    )
    return _PreparedProfile(
        canonical_name=canonical_name,
        profile_summary=summary,
        profile_input=profile_input,
        input_hash=embedding_text_hash(profile_input),
        salient_facts=facts,
    )


def _profile_is_current(
    *, entity: RowMapping, profile_summary: str, embedding_model: str, input_hash: str
) -> bool:
    """Whether all cached projection fields attest the exact current input."""
    return bool(
        _profile_input_is_current(
            entity=entity, profile_summary=profile_summary, input_hash=input_hash
        )
        and entity["embedding_model"] == embedding_model
    )


def _profile_input_is_current(
    *, entity: RowMapping, profile_summary: str, input_hash: str
) -> bool:
    """Whether cached prose/vector attests the exact current evidence input."""
    return bool(
        entity["profile_summary"] == profile_summary
        and entity["has_embedding"]
        and entity["embedding_model"] is not None
        and entity["embedding_input_policy_version"] == ENTITY_INPUT_POLICY
        and entity["embedding_text_hash"] == input_hash
    )


def profile_refresh_targets(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> tuple[UUID, ...]:
    """Return changed rows, merged intermediates, and live terminal survivors."""
    if not entity_ids:
        return ()
    return tuple(
        connection.execute(
            _SELECT_PROFILE_REFRESH_TARGETS,
            {"deployment_id": deployment_id, "entity_ids": list(entity_ids)},
        ).scalars()
    )


def _load_salient_facts(
    *, connection: Connection, deployment_id: UUID, entity_id: UUID
) -> tuple[str, ...]:
    """Return current supported observation/relation prose in stable rank order."""
    return _load_salient_facts_many(
        connection=connection, deployment_id=deployment_id, entity_ids=(entity_id,)
    ).get(entity_id, ())


def _load_salient_facts_many(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> dict[UUID, tuple[str, ...]]:
    """Return evidence-ranked statements for active survivor ids in one query."""
    unique_ids = tuple(dict.fromkeys(entity_ids))
    if not unique_ids:
        return {}
    rows = connection.execute(
        _SELECT_SALIENT_FACTS,
        {
            "deployment_id": deployment_id,
            "entity_ids": list(unique_ids),
            "limit": PROFILE_SALIENT_FACT_LIMIT * 2,
        },
    ).all()
    unique: dict[UUID, list[str]] = {}
    for (
        entity_id,
        kind,
        statement,
        subject,
        predicate,
        object_name,
        start,
        end,
        precision,
    ) in rows:
        statements = unique.setdefault(entity_id, [])
        value = (
            deterministic_fact_label(
                subject=str(subject),
                predicate=str(predicate),
                object_name=str(object_name),
            )
            if kind == "relation"
            else str(statement)
        )
        window = FactWindow(
            valid_from=start, valid_until=end, valid_precision=precision
        )
        temporal = format_fact_temporal_annotation(window=window)
        normalized = " ".join(f"{value}{temporal}".split())
        if normalized and normalized not in statements:
            statements.append(normalized)
    return {
        entity_id: tuple(statements[:PROFILE_SALIENT_FACT_LIMIT])
        for entity_id, statements in unique.items()
    }


def _clear_profile(
    *, connection: Connection, deployment_id: UUID, entity_id: UUID
) -> bool:
    """Clear every cached profile field; return whether stored state changed."""
    result = connection.execute(
        _CLEAR_PROFILE, {"deployment_id": deployment_id, "entity_id": entity_id}
    )
    return result.rowcount == 1


def _vector_literal(vector: tuple[float, ...]) -> str:
    """Serialize one validated semantic vector for PostgreSQL pgvector.

    Called on the provider response, before any write transaction opens.
    """
    require_p1_vector(vector)
    return "[" + ",".join(repr(value) for value in vector) + "]"


_SET_PROFILE_TIMEOUTS = text(
    "SELECT set_config('statement_timeout', '15s', true),"
    " set_config('idle_in_transaction_session_timeout', '15s', true)"
)

_LOCK_ENTITY = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")
_TRY_LOCK_ENTITY = text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))")

_LOCK_KEYS_BATCH = text(
    """
    SELECT pg_advisory_xact_lock(hashtextextended(lock_key, 0))
    FROM unnest(CAST(:keys AS text[])) AS k(lock_key)
    """
)

_TRY_LOCK_KEYS_BATCH = text(
    """
    SELECT k.lock_key,
           pg_try_advisory_xact_lock(hashtextextended(k.lock_key, 0)) AS acquired
    FROM unnest(CAST(:keys AS text[])) AS k(lock_key)
    """
)

_LOCK_IDENTITY_SHARED = text(
    "SELECT pg_advisory_xact_lock_shared(hashtextextended(:key, 0))"
)

_SELECT_ENTITY = text(
    """
    SELECT canonical_name, status::text AS status, profile_summary,
           embedding IS NOT NULL AS has_embedding, embedding_model,
           embedding_input_policy_version, embedding_text_hash
    FROM entities
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
    """
)

_SELECT_ENTITY_FOR_UPDATE = text(str(_SELECT_ENTITY) + " FOR UPDATE")

_SELECT_ENTITIES_FOR_UPDATE = text(
    """
    SELECT entity_id, canonical_name, status::text AS status, profile_summary,
           embedding IS NOT NULL AS has_embedding, embedding_model,
           embedding_input_policy_version, embedding_text_hash
    FROM entities
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
    ORDER BY entity_id
    FOR UPDATE
    """
)

_SELECT_PROFILE_MEMBER_IDS_MANY = text(
    """
    WITH RECURSIVE requested AS MATERIALIZED (
      SELECT entity_id
      FROM unnest(CAST(:entity_ids AS uuid[])) AS nominated(entity_id)
    ), members(profile_entity_id, entity_id, path) AS (
      SELECT requested.entity_id, entity.entity_id, ARRAY[entity.entity_id]
      FROM requested
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = requested.entity_id
       AND entity.status IN ('active', 'merged')
      UNION ALL
      SELECT members.profile_entity_id, child.entity_id,
             members.path || child.entity_id
      FROM members
      JOIN entities child
        ON child.deployment_id = :deployment_id
       AND child.merged_into = members.entity_id
       AND child.status = 'merged'
      WHERE NOT child.entity_id = ANY(members.path)
    )
    SELECT DISTINCT profile_entity_id, entity_id
    FROM members
    ORDER BY profile_entity_id, entity_id
    """
)

_SELECT_ACTIVE_ENTITIES = text(
    """
    SELECT entity_id, canonical_name, profile_summary
    FROM entities
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
      AND status = 'active'
    ORDER BY entity_id
    """
)

_SELECT_PROFILE_MEMBER_IDS = text(
    """
    WITH RECURSIVE members(entity_id, path) AS (
      SELECT entity.entity_id, ARRAY[entity.entity_id]
      FROM entities entity
      WHERE entity.deployment_id = :deployment_id
        AND entity.entity_id = :entity_id
        AND entity.status IN ('active', 'merged')
      UNION ALL
      SELECT child.entity_id, members.path || child.entity_id
      FROM members
      JOIN entities child
        ON child.deployment_id = :deployment_id
       AND child.merged_into = members.entity_id
       AND child.status = 'merged'
      WHERE NOT child.entity_id = ANY(members.path)
    )
    SELECT entity_id FROM members
    ORDER BY entity_id
    """
)

_SELECT_PROFILE_REFRESH_TARGETS = text(
    """
    WITH RECURSIVE nominated AS (
      SELECT entity_id
      FROM unnest(CAST(:entity_ids AS uuid[])) AS requested(entity_id)
    ), up(origin_id, entity_id, status, merged_into, path) AS (
      SELECT nominated.entity_id, entity.entity_id, entity.status,
             entity.merged_into, ARRAY[entity.entity_id]
      FROM nominated
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = nominated.entity_id
      UNION ALL
      SELECT up.origin_id, parent.entity_id, parent.status,
             parent.merged_into, up.path || parent.entity_id
      FROM up
      JOIN entities parent
        ON parent.deployment_id = :deployment_id
       AND parent.entity_id = up.merged_into
      WHERE up.status = 'merged'
        AND NOT parent.entity_id = ANY(up.path)
    ), targets AS (
      SELECT entity.entity_id
      FROM nominated
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = nominated.entity_id
      UNION
      SELECT up.entity_id FROM up WHERE up.status IN ('active', 'merged')
    )
    SELECT entity_id FROM targets ORDER BY entity_id
    """
)

_SELECT_SALIENT_FACTS = text(
    """
    WITH RECURSIVE requested AS MATERIALIZED (
      SELECT entity_id
      FROM unnest(CAST(:entity_ids AS uuid[])) AS nominated(entity_id)
    ), identity_members(profile_entity_id, member_entity_id, path) AS (
      SELECT requested.entity_id, root.entity_id, ARRAY[root.entity_id]
      FROM requested
      JOIN entities root
        ON root.deployment_id = :deployment_id
       AND root.entity_id = requested.entity_id
       AND root.status IN ('active', 'merged')
      UNION ALL
      SELECT members.profile_entity_id, child.entity_id,
             members.path || child.entity_id
      FROM identity_members members
      JOIN entities child
        ON child.deployment_id = :deployment_id
       AND child.merged_into = members.member_entity_id
       AND child.status = 'merged'
      WHERE NOT child.entity_id = ANY(members.path)
    ), observation_candidates AS (
      SELECT members.profile_entity_id, 'observation'::text AS kind,
             observation.statement, NULL::uuid AS subject_entity_id,
             NULL::text AS predicate, NULL::uuid AS object_entity_id,
             observation.evidence_count, observation.updated_at,
             observation.observation_id AS fact_id,
             observation.valid_from, observation.valid_until, observation.valid_precision
      FROM identity_members members
      CROSS JOIN LATERAL (
        SELECT o.observation_id, o.statement, o.evidence_count, o.updated_at,
               o.valid_from, o.valid_until, o.valid_precision
        FROM observations o
        WHERE o.deployment_id = :deployment_id
          AND o.subject_entity_id = members.member_entity_id
          AND o.invalidated_at IS NULL
          AND o.evidence_count > 0
        ORDER BY o.evidence_count DESC, o.updated_at DESC, o.observation_id
        LIMIT :limit
      ) observation
    ), relation_candidates AS (
      SELECT DISTINCT members.profile_entity_id, 'relation'::text AS kind,
             NULL::text AS statement, relation.subject_entity_id,
             relation.predicate, relation.object_entity_id,
             relation.evidence_count, relation.updated_at,
             relation.relation_id AS fact_id,
             relation.valid_from, relation.valid_until, relation.valid_precision
      FROM identity_members members
      CROSS JOIN LATERAL (
        SELECT direction.relation_id, direction.subject_entity_id,
               direction.predicate, direction.object_entity_id,
               direction.evidence_count, direction.updated_at,
               direction.valid_from, direction.valid_until, direction.valid_precision
        FROM (
          (SELECT r.relation_id, r.subject_entity_id, r.predicate,
                  r.object_entity_id, r.evidence_count, r.updated_at,
                  r.valid_from, r.valid_until, r.valid_precision
           FROM relations r
           WHERE r.deployment_id = :deployment_id
             AND r.subject_entity_id = members.member_entity_id
             AND r.invalidated_at IS NULL
             AND r.evidence_count > 0
           ORDER BY r.evidence_count DESC, r.updated_at DESC, r.relation_id
           LIMIT :limit)
          UNION ALL
          (SELECT r.relation_id, r.subject_entity_id, r.predicate,
                  r.object_entity_id, r.evidence_count, r.updated_at,
                  r.valid_from, r.valid_until, r.valid_precision
           FROM relations r
           WHERE r.deployment_id = :deployment_id
             AND r.object_entity_id = members.member_entity_id
             AND r.invalidated_at IS NULL
             AND r.evidence_count > 0
           ORDER BY r.evidence_count DESC, r.updated_at DESC, r.relation_id
           LIMIT :limit)
        ) direction
        ORDER BY evidence_count DESC, updated_at DESC, relation_id
        LIMIT :limit
      ) relation
    ), candidates AS (
      SELECT * FROM observation_candidates
      UNION ALL
      SELECT * FROM relation_candidates
    ), ranked AS (
      SELECT profile_entity_id, kind, statement, subject_entity_id, predicate,
             object_entity_id, valid_from, valid_until, valid_precision,
             row_number() OVER (
               PARTITION BY profile_entity_id
               ORDER BY evidence_count DESC, updated_at DESC, kind, fact_id
             ) AS ordinal
      FROM candidates
    ), selected AS MATERIALIZED (
      SELECT * FROM ranked WHERE ordinal <= :limit
    )
    SELECT selected.profile_entity_id, selected.kind, selected.statement,
           CASE WHEN subject_member.member_entity_id IS NOT NULL
                THEN profile.canonical_name
                WHEN profile.status = 'merged' THEN subject_raw.canonical_name
                ELSE subject.canonical_name END,
           selected.predicate,
           CASE WHEN object_member.member_entity_id IS NOT NULL
                THEN profile.canonical_name
                WHEN profile.status = 'merged' THEN object_raw.canonical_name
                ELSE object.canonical_name END,
           selected.valid_from, selected.valid_until, selected.valid_precision::text
    FROM selected
    JOIN entities profile
      ON profile.deployment_id = :deployment_id
     AND profile.entity_id = selected.profile_entity_id
    LEFT JOIN identity_members subject_member
      ON subject_member.profile_entity_id = selected.profile_entity_id
     AND subject_member.member_entity_id = selected.subject_entity_id
     AND selected.kind = 'relation'
    LEFT JOIN identity_members object_member
      ON object_member.profile_entity_id = selected.profile_entity_id
     AND object_member.member_entity_id = selected.object_entity_id
     AND selected.kind = 'relation'
    LEFT JOIN entities subject_raw
      ON subject_raw.deployment_id = :deployment_id
     AND subject_raw.entity_id = selected.subject_entity_id
    LEFT JOIN entities object_raw
      ON object_raw.deployment_id = :deployment_id
     AND object_raw.entity_id = selected.object_entity_id
    LEFT JOIN LATERAL (
      WITH RECURSIVE up(entity_id, status, merged_into, path) AS (
        SELECT entity.entity_id, entity.status, entity.merged_into,
               ARRAY[entity.entity_id]
        FROM entities entity
        WHERE entity.deployment_id = :deployment_id
          AND entity.entity_id = selected.subject_entity_id
        UNION ALL
        SELECT parent.entity_id, parent.status, parent.merged_into,
               up.path || parent.entity_id
        FROM up
        JOIN entities parent
          ON parent.deployment_id = :deployment_id
         AND parent.entity_id = up.merged_into
        WHERE up.status = 'merged'
          AND NOT parent.entity_id = ANY(up.path)
      )
      SELECT entity_id FROM up WHERE status = 'active' LIMIT 1
    ) subject_root ON selected.kind = 'relation'
    LEFT JOIN entities subject
      ON subject.deployment_id = :deployment_id
     AND subject.entity_id = subject_root.entity_id
    LEFT JOIN LATERAL (
      WITH RECURSIVE up(entity_id, status, merged_into, path) AS (
        SELECT entity.entity_id, entity.status, entity.merged_into,
               ARRAY[entity.entity_id]
        FROM entities entity
        WHERE entity.deployment_id = :deployment_id
          AND entity.entity_id = selected.object_entity_id
        UNION ALL
        SELECT parent.entity_id, parent.status, parent.merged_into,
               up.path || parent.entity_id
        FROM up
        JOIN entities parent
          ON parent.deployment_id = :deployment_id
         AND parent.entity_id = up.merged_into
        WHERE up.status = 'merged'
          AND NOT parent.entity_id = ANY(up.path)
      )
      SELECT entity_id FROM up WHERE status = 'active' LIMIT 1
    ) object_root ON selected.kind = 'relation'
    LEFT JOIN entities object
      ON object.deployment_id = :deployment_id
     AND object.entity_id = object_root.entity_id
    WHERE selected.kind = 'observation'
       OR (subject.entity_id IS NOT NULL AND object.entity_id IS NOT NULL)
    ORDER BY selected.profile_entity_id, selected.ordinal
    """
)

_SELECT_ACTIVE_ENTITY_PAGE = text(
    """
    SELECT entity_id
    FROM entities
    WHERE deployment_id = :deployment_id
      AND status IN ('active', 'merged')
      AND (CAST(:after_id AS uuid) IS NULL OR entity_id > CAST(:after_id AS uuid))
    ORDER BY entity_id
    LIMIT :limit
    """
)

_SELECT_FACT_ENTITY_IDS = text(
    """
    WITH RECURSIVE affected AS (
      SELECT subject_entity_id AS entity_id
      FROM observations
      WHERE deployment_id = :deployment_id
        AND observation_id = ANY(CAST(:observation_ids AS uuid[]))
      UNION
      SELECT subject_entity_id AS entity_id
      FROM relations
      WHERE deployment_id = :deployment_id
        AND relation_id = ANY(CAST(:relation_ids AS uuid[]))
      UNION
      SELECT object_entity_id AS entity_id
      FROM relations
      WHERE deployment_id = :deployment_id
        AND relation_id = ANY(CAST(:relation_ids AS uuid[]))
    ), up(origin_id, entity_id, status, merged_into, path) AS (
      SELECT affected.entity_id, entity.entity_id, entity.status,
             entity.merged_into, ARRAY[entity.entity_id]
      FROM affected
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = affected.entity_id
      UNION ALL
      SELECT up.origin_id, parent.entity_id, parent.status,
             parent.merged_into, up.path || parent.entity_id
      FROM up
      JOIN entities parent
        ON parent.deployment_id = :deployment_id
       AND parent.entity_id = up.merged_into
      WHERE up.status = 'merged'
        AND NOT parent.entity_id = ANY(up.path)
    )
    SELECT DISTINCT entity_id FROM up ORDER BY entity_id
    """
)

_UPDATE_PROFILE = text(
    """
    UPDATE entities SET
      profile_summary = :profile_summary,
      embedding = CAST(:embedding AS vector),
      embedding_model = :embedding_model,
      embedding_input_policy_version = :input_policy,
      embedding_text_hash = :text_hash,
      updated_at = now()
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
      AND status IN ('active', 'merged')
    """
)

_UPDATE_PROFILE_MANY = text(
    """
    UPDATE entities SET
      profile_summary = payload.profile_summary,
      embedding = CAST(payload.embedding AS vector),
      embedding_model = :embedding_model,
      embedding_input_policy_version = :input_policy,
      embedding_text_hash = payload.text_hash,
      updated_at = now()
    FROM unnest(
      CAST(:entity_ids AS uuid[]),
      CAST(:profile_summaries AS text[]),
      CAST(:embeddings AS text[]),
      CAST(:text_hashes AS text[])
    ) AS payload(entity_id, profile_summary, embedding, text_hash)
    WHERE entities.deployment_id = :deployment_id
      AND entities.entity_id = payload.entity_id
      AND entities.status IN ('active', 'merged')
    RETURNING entities.entity_id
    """
)

_CLEAR_PROFILE = text(
    """
    UPDATE entities SET
      profile_summary = NULL,
      embedding = NULL,
      embedding_model = NULL,
      embedding_input_policy_version = NULL,
      embedding_text_hash = NULL,
      updated_at = now()
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
      AND num_nonnulls(
        profile_summary, embedding, embedding_model,
        embedding_input_policy_version, embedding_text_hash
      ) > 0
    """
)

_CLEAR_PROFILE_MANY = text(
    """
    UPDATE entities SET
      profile_summary = NULL,
      embedding = NULL,
      embedding_model = NULL,
      embedding_input_policy_version = NULL,
      embedding_text_hash = NULL,
      updated_at = now()
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
      AND num_nonnulls(
        profile_summary, embedding, embedding_model,
        embedding_input_policy_version, embedding_text_hash
      ) > 0
    RETURNING entity_id
    """
)
