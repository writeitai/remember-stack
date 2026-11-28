"""Pre-D164 reference implementations copied from origin/main for test-only equivalence.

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
from rememberstack.spine.clustering import _exclusion_key
from rememberstack.spine.clustering import _hac_pieces
from rememberstack.spine.clustering import _identity_epoch_lock
from rememberstack.spine.clustering import _LOCK_NEIGHBORHOOD
from rememberstack.spine.clustering import _SELECT_ENTITY_LEMMAS
from rememberstack.spine.clustering import _SELECT_RESOLUTION_EXCLUSIONS
from rememberstack.spine.clustering import _TRY_LOCK_NEIGHBORHOOD
from rememberstack.spine.clustering import EntityClusterer
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.profile_refresher import _PreparedProfile
from rememberstack.spine.profile_refresher import _vector_literal
from rememberstack.spine.profile_refresher import current_profile_entity_ids
from rememberstack.spine.profile_refresher import EntityProfileRefresher
from rememberstack.spine.profile_refresher import PROFILE_EMBED_BATCH_SIZE
from rememberstack.spine.profile_refresher import PROFILE_REFRESH_MAX_ATTEMPTS
from rememberstack.spine.profile_refresher import profile_refresh_targets
from rememberstack.spine.profile_refresher import ProfileRefreshResult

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
    """Exact pre-D164 per-lemma clustering loop with unindexed gather SQL."""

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
                    _TRY_LOCK_NEIGHBORHOOD, {"key": f"{deployment_id}:cluster:{lemma}"}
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
                cut = self._config.distance_cut
                tightened = False
                if len(members) > self._config.blob_cap:
                    cut = cut / 2.0
                    tightened = True
                current_profile_ids = current_profile_entity_ids(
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
                    _exclusion_key(left=low, right=high)
                    for low, high in connection.execute(
                        _SELECT_RESOLUTION_EXCLUSIONS,
                        {
                            "deployment_id": deployment_id,
                            "entity_ids": [member["entity_id"] for member in members],
                        },
                    )
                )
                pieces = _hac_pieces(
                    members=members,
                    vectors=vectors,
                    distance_cut=cut,
                    exclusions=exclusions,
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
                if changed_entity_ids:
                    refresh_entity_ids = profile_refresh_targets(
                        connection=connection,
                        deployment_id=deployment_id,
                        entity_ids=tuple(changed_entity_ids),
                    )
                report = NeighborhoodReport(
                    members=len(members),
                    merged=tuple(merged),
                    queued_for_review=queued,
                    black_hole_tightened=tightened,
                )
        if refresh_entity_ids:
            self._profile_refresher.refresh_many(
                deployment_id=deployment_id,
                entity_ids=refresh_entity_ids,
                meter=meter,
                call_key=f"profile:recluster:{lemma}",
            )
        return report
