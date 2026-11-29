"""Pre-D164 reference implementations copied verbatim from origin/main (32a47c6d2).

Never imported by production code. Used solely inside tests and the offline
LoCoMo retained-store replay script to assert zero behavioural diffs between
pre-D164 per-entity/per-lemma execution and D164 batched execution.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.model import ClusterConfig
from rememberstack.model import EmbeddingRequest
from rememberstack.model import NeighborhoodReport
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.p1_index import EntityIndexPort
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.ports.profile_refresher import ProfileRefresherPort
from rememberstack.spine.clustering import _identity_epoch_lock
from rememberstack.spine.clustering import _LOCK_NEIGHBORHOOD
from rememberstack.spine.clustering import _SELECT_ENTITY_LEMMAS
from rememberstack.spine.clustering import _SELECT_RESOLUTION_EXCLUSIONS
from rememberstack.spine.clustering import EntityClusterer
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.profile_refresher import _LOCK_ENTITY
from rememberstack.spine.profile_refresher import _LOCK_IDENTITY_SHARED
from rememberstack.spine.profile_refresher import _locked_profile_state
from rememberstack.spine.profile_refresher import _prepared_profile
from rememberstack.spine.profile_refresher import _PreparedProfile
from rememberstack.spine.profile_refresher import _profile_input_is_current
from rememberstack.spine.profile_refresher import _SELECT_PROFILE_MEMBER_IDS
from rememberstack.spine.profile_refresher import _vector_literal
from rememberstack.spine.profile_refresher import EntityProfileRefresher
from rememberstack.spine.profile_refresher import PROFILE_EMBED_BATCH_SIZE
from rememberstack.spine.profile_refresher import PROFILE_REFRESH_MAX_ATTEMPTS
from rememberstack.spine.profile_refresher import profile_refresh_targets
from rememberstack.spine.profile_refresher import ProfileRefreshResult

PRE_D164_TRY_LOCK_NEIGHBORHOOD = text(
    "SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"
)

PRE_D164_TRY_LOCK_ENTITY = text(
    "SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"
)

PRE_D164_GATHER_NEIGHBORHOOD = text(
    """
    WITH RECURSIVE reached AS MATERIALIZED (
        SELECT DISTINCT entities.entity_id, entities.canonical_name,
               entities.created_at, entities.status, entities.merged_into
        FROM aliases
        JOIN entities ON entities.deployment_id = aliases.deployment_id
                     AND entities.entity_id = aliases.entity_id
        WHERE aliases.deployment_id = :deployment_id
          AND entities.status IN ('active', 'merged')
          AND (similarity(aliases.normalized_lemma, :lemma) >= 0.3
               OR daitch_mokotoff(aliases.normalized_lemma)
                  && daitch_mokotoff(:lemma))
    ), up(origin_id, entity_id, status, merged_into, path) AS (
        SELECT reached.entity_id, reached.entity_id, reached.status,
               reached.merged_into, ARRAY[reached.entity_id]
        FROM reached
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
    SELECT DISTINCT reached.entity_id, reached.canonical_name,
           reached.created_at AS first_seen,
           up.entity_id AS current_root
    FROM reached
    JOIN up ON up.origin_id = reached.entity_id AND up.status = 'active'
    UNION
    SELECT DISTINCT root.entity_id, root.canonical_name,
           root.created_at AS first_seen, root.entity_id AS current_root
    FROM reached
    JOIN up ON up.origin_id = reached.entity_id AND up.status = 'active'
    JOIN entities root
      ON root.deployment_id = :deployment_id
     AND root.entity_id = up.entity_id
    WHERE root.entity_id <> reached.entity_id
    """
)


def pre_d164_exclusion_key(*, left: object, right: object) -> tuple[str, str]:
    """Verbatim origin/main (32a47c6d2) _exclusion_key."""
    first, second = sorted((str(left), str(right)))
    return first, second


def pre_d164_clusters_are_excluded(
    *,
    left: list[dict[str, object]],
    right: list[dict[str, object]],
    exclusions: frozenset[tuple[str, str]],
) -> bool:
    """Verbatim origin/main (32a47c6d2) _clusters_are_excluded."""
    return any(
        pre_d164_exclusion_key(left=a["entity_id"], right=b["entity_id"]) in exclusions
        for a in left
        for b in right
    )


def pre_d164_cosine(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Verbatim origin/main (32a47c6d2) _cosine."""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def pre_d164_centroid(vectors: list[tuple[float, ...]]) -> tuple[float, ...]:
    """Verbatim origin/main (32a47c6d2) _centroid."""
    return tuple(sum(axis) / len(vectors) for axis in zip(*vectors, strict=True))


def pre_d164_hac_pieces(
    *,
    members: list[dict[str, object]],
    vectors: dict[str, tuple[float, ...]],
    distance_cut: float,
    exclusions: frozenset[tuple[str, str]],
) -> tuple[tuple[dict[str, object], ...], ...]:
    """Verbatim origin/main (32a47c6d2) _hac_pieces."""
    clusters: list[tuple[list[dict[str, object]], tuple[float, ...] | None]] = []
    for member in sorted(members, key=lambda m: str(m["entity_id"])):
        vector = vectors.get(str(member["entity_id"]))
        clusters.append(([member], vector))
    while True:
        best: tuple[int, int, float] | None = None
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                if pre_d164_clusters_are_excluded(
                    left=clusters[i][0], right=clusters[j][0], exclusions=exclusions
                ):
                    continue
                left, right = clusters[i][1], clusters[j][1]
                if left is None or right is None:
                    continue
                distance = 1.0 - pre_d164_cosine(left, right)
                if distance <= distance_cut and (best is None or distance < best[2]):
                    best = (i, j, distance)
        if best is None:
            break
        i, j, _ = best
        merged_members = clusters[i][0] + clusters[j][0]
        merged_centroid = pre_d164_centroid(
            [c for c in (clusters[i][1], clusters[j][1]) if c is not None]
        )
        clusters = [cluster for k, cluster in enumerate(clusters) if k not in (i, j)]
        clusters.append((merged_members, merged_centroid))
    return tuple(tuple(cluster[0]) for cluster in clusters)


def pre_d164_current_profile_entity_ids(
    *,
    connection: Connection,
    deployment_id: UUID,
    entity_ids: tuple[UUID, ...],
    wait_for_locks: bool = True,
) -> frozenset[UUID] | None:
    """Verbatim origin/main (32a47c6d2) current_profile_entity_ids."""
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
            _LOCK_ENTITY if wait_for_locks else PRE_D164_TRY_LOCK_ENTITY,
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


class PreD164EntityProfileRefresher(EntityProfileRefresher):
    """Exact pre-D164 per-entity prepare/commit loop for equivalence tests."""

    def __init__(
        self, *, engine: Engine, model_provider: ModelProviderPort, embedding_model: str
    ) -> None:
        super().__init__(
            engine=engine,
            model_provider=model_provider,
            embedding_model=embedding_model,
        )

    def refresh_many(
        self,
        *,
        deployment_id: UUID,
        entity_ids: tuple[UUID, ...],
        meter: CostMeterPort | None = None,
        call_key: str = "refresh_profile",
    ) -> tuple[ProfileRefreshResult, ...]:
        """Pre-D164 refresh_many: per-entity _prepare and per-entity _commit_if_current."""
        with self._engine.connect() as connection:
            targets = profile_refresh_targets(
                connection=connection,
                deployment_id=deployment_id,
                entity_ids=entity_ids,
            )
        completed: dict[UUID, ProfileRefreshResult] = {}
        pending = targets
        for attempt in range(1, PROFILE_REFRESH_MAX_ATTEMPTS + 1):
            prepared: list[tuple[UUID, _PreparedProfile]] = []
            for entity_id in pending:
                candidate = self._prepare(
                    deployment_id=deployment_id, entity_id=entity_id
                )
                if isinstance(candidate, ProfileRefreshResult):
                    completed[entity_id] = candidate
                else:
                    prepared.append((entity_id, candidate))
            retry: list[UUID] = []
            for start in range(0, len(prepared), PROFILE_EMBED_BATCH_SIZE):
                batch = prepared[start : start + PROFILE_EMBED_BATCH_SIZE]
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
                for (entity_id, candidate), vector_literal in zip(
                    batch, vector_literals, strict=True
                ):
                    result = self._commit_if_current(
                        deployment_id=deployment_id,
                        entity_id=entity_id,
                        prepared=candidate,
                        vector_literal=vector_literal,
                    )
                    if result is None:
                        retry.append(entity_id)
                    else:
                        completed[entity_id] = result
            if not retry:
                return tuple(completed[entity_id] for entity_id in targets)
            pending = tuple(retry)
        changed = ", ".join(str(entity_id) for entity_id in pending)
        raise ProfileRefreshContendedError(
            "entity profiles changed during "
            f"{PROFILE_REFRESH_MAX_ATTEMPTS} refresh attempts: {changed}"
        )


class PreD164EntityClusterer(EntityClusterer):
    """Exact pre-D164 per-lemma clustering loop with unindexed gather SQL and HAC."""

    def __init__(
        self,
        *,
        engine: Engine,
        entity_index: EntityIndexPort,
        profile_refresher: ProfileRefresherPort,
        config: ClusterConfig,
    ) -> None:
        super().__init__(
            engine=engine,
            entity_index=entity_index,
            profile_refresher=profile_refresher,
            config=config,
        )

    def _gather(
        self, *, connection: Connection, deployment_id: UUID, lemma: str
    ) -> list[dict[str, object]]:
        return [
            dict(row)
            for row in connection.execute(
                PRE_D164_GATHER_NEIGHBORHOOD,
                {"deployment_id": deployment_id, "lemma": lemma},
            ).mappings()
        ]

    def _decide_neighborhood(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        lemma: str,
        members: list[dict[str, object]],
        vectors: dict[str, tuple[float, ...]],
        exclusions: frozenset[tuple[str, str]],
        vector_norms: dict[str, float] | None = None,
        pair_cosine_cache: dict[tuple[str, str], float] | None = None,
    ) -> tuple[NeighborhoodReport, frozenset[UUID]]:
        """Run verbatim pre-D164 HAC and decision logic for one neighborhood."""
        del vector_norms, pair_cosine_cache
        cut = self._config.distance_cut
        tightened = False
        if len(members) > self._config.blob_cap:
            cut = cut / 2.0
            tightened = True
        pieces = pre_d164_hac_pieces(
            members=members, vectors=vectors, distance_cut=cut, exclusions=exclusions
        )
        changed_entity_ids: set[UUID] = set()
        if self._config.auto_merge_enabled:
            for piece in pieces:
                changed_entity_ids.update(
                    self._split_disagreeing_members(
                        connection=connection,
                        deployment_id=deployment_id,
                        piece=piece,
                        vector_entity_ids=frozenset(vectors),
                    )
                )
        merged: list[UUID] = []
        queued = 0
        for proposal in self._proposals(
            connection=connection, deployment_id=deployment_id, pieces=pieces
        ):
            if (
                not self._config.auto_merge_enabled
                or proposal.blast_radius > self._config.blast_radius_cap
            ):
                inserted = self._queue_for_review(
                    connection=connection,
                    deployment_id=deployment_id,
                    proposal=proposal,
                    trigger_lemma=lemma,
                )
                queued += int(inserted)
                continue
            applied = self._merge(
                connection=connection,
                deployment_id=deployment_id,
                proposal=proposal,
                trigger_lemma=lemma,
            )
            merged.extend(applied)
            if applied:
                changed_entity_ids.add(proposal.survivor_id)
                changed_entity_ids.update(proposal.absorbed_ids)
        return (
            NeighborhoodReport(
                members=len(members),
                merged=tuple(merged),
                queued_for_review=queued,
                black_hole_tightened=tightened,
            ),
            frozenset(changed_entity_ids),
        )

    def recluster_entities(
        self,
        *,
        deployment_id: UUID,
        entity_ids: tuple[UUID, ...],
        meter: CostMeterPort | None = None,
    ) -> tuple[NeighborhoodReport, ...]:
        """Pre-D164 serial recluster_neighborhood per SQL alias row."""
        if not entity_ids:
            return ()
        with self._engine.connect() as connection:
            lemmas = tuple(
                connection.execute(
                    _SELECT_ENTITY_LEMMAS,
                    {
                        "deployment_id": deployment_id,
                        "entity_ids": list(set(entity_ids)),
                    },
                ).scalars()
            )
        return tuple(
            self.recluster_neighborhood(
                deployment_id=deployment_id, surface=str(lemma), meter=meter
            )
            for lemma in lemmas
        )

    def recluster_neighborhood(
        self, *, deployment_id: UUID, surface: str, meter: CostMeterPort | None = None
    ) -> NeighborhoodReport:
        """Exact pre-D164 single-lemma neighborhood convergence."""
        lemma = normalized_lemma(surface=surface)
        refresh_entity_ids: tuple[UUID, ...] = ()
        with self._engine.begin() as connection:
            if self._config.auto_merge_enabled:
                connection.execute(
                    _LOCK_NEIGHBORHOOD, {"key": f"{deployment_id}:cluster"}
                )
            elif not bool(
                connection.execute(
                    PRE_D164_TRY_LOCK_NEIGHBORHOOD,
                    {"key": f"{deployment_id}:cluster:{lemma}"},
                ).scalar_one()
            ):
                return NeighborhoodReport(members=0)
            connection.execute(
                _identity_epoch_lock(
                    auto_merge_enabled=self._config.auto_merge_enabled
                ),
                {"key": f"{deployment_id}:identity-epoch"},
            )
            members = self._gather(
                connection=connection, deployment_id=deployment_id, lemma=lemma
            )
            if len(members) < 2:
                report = NeighborhoodReport(members=len(members))
            else:
                current_profile_ids = pre_d164_current_profile_entity_ids(
                    connection=connection,
                    deployment_id=deployment_id,
                    entity_ids=tuple(
                        UUID(str(member["entity_id"])) for member in members
                    ),
                    wait_for_locks=self._config.auto_merge_enabled,
                )
                if current_profile_ids is None:
                    return NeighborhoodReport(members=len(members))
                vectors = self._entity_index.entity_vectors(
                    deployment_id=str(deployment_id),
                    entity_ids=tuple(
                        str(member["entity_id"])
                        for member in members
                        if UUID(str(member["entity_id"])) in current_profile_ids
                    ),
                )
                exclusions = frozenset(
                    pre_d164_exclusion_key(left=low, right=high)
                    for low, high in connection.execute(
                        _SELECT_RESOLUTION_EXCLUSIONS,
                        {
                            "deployment_id": deployment_id,
                            "entity_ids": [member["entity_id"] for member in members],
                        },
                    )
                )
                report, changed_entity_ids = self._decide_neighborhood(
                    connection=connection,
                    deployment_id=deployment_id,
                    lemma=lemma,
                    members=members,
                    vectors=vectors,
                    exclusions=exclusions,
                )
                if changed_entity_ids:
                    refresh_entity_ids = profile_refresh_targets(
                        connection=connection,
                        deployment_id=deployment_id,
                        entity_ids=tuple(changed_entity_ids),
                    )
        if refresh_entity_ids:
            self._profile_refresher.refresh_many(
                deployment_id=deployment_id,
                entity_ids=refresh_entity_ids,
                meter=meter,
                call_key=f"profile:recluster:{lemma}",
            )
        return report
