"""Transactional operations on the D67 work ledger (processing_state + cost_ledger).

The ledger is the sole work-truth (D12/D67): enqueue is idempotent on the
(deployment, target, stage, component version) key; claiming uses SKIP LOCKED
over the (deployment, stage, lane) route; attempts count handler executions that
actually began; failures keep the runner's diagnostic; the DLQ is
status='dead_letter' rows; billed calls copy their attribution from the locked
running row and callers can never supply it.
"""

from collections.abc import Collection
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from decimal import Decimal
import random
from typing import cast
from typing import Final
from typing import Literal
from typing import Self
from typing import TYPE_CHECKING
from uuid import UUID
from uuid import uuid4

from pydantic import Field
from pydantic import model_validator
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict
from sqlalchemy import bindparam
from sqlalchemy import Connection
from sqlalchemy import DateTime
from sqlalchemy import JSON
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping

from rememberstack.model import BudgetParked
from rememberstack.model import ClaimedWork
from rememberstack.model import CostBudget
from rememberstack.model import DeadLetterReplayResult
from rememberstack.model import EnqueueOutcome
from rememberstack.model import EnqueueWork
from rememberstack.model import ExpiredLease
from rememberstack.model import LaneRouteError
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import QueueRoute
from rememberstack.model import RecordCall
from rememberstack.model import WorkNotDeadLetterError
from rememberstack.model import WorkNotFoundError
from rememberstack.model import WorkNotRunningError
from rememberstack.spine.catalog_contract import lane_is_valid
from rememberstack.spine.fact_adjudication import active_adjudicator_versions
from rememberstack.spine.fact_adjudication import active_flush_version
from rememberstack.spine.fact_adjudication import FACT_NORMALIZER_VERSION
from rememberstack.spine.fact_adjudication import FactAdjudicationSettings
from rememberstack.spine.fact_applications import register_version_applications_on
from rememberstack.spine.fact_applications import version_applications_ready_on
from rememberstack.spine.new_work import NewWork
from rememberstack.spine.new_work import record_new_work
from rememberstack.spine.provider_cost import lock_managed_application_stream_on
from rememberstack.spine.provider_cost import register_reused_projection_dependencies_on

if TYPE_CHECKING:
    from rememberstack.workers.base import EmptyObsFlushComplete


# A short retry handles a brief interruption. Subsequent retries wait out a
# dependency outage without consuming the remaining attempts in a burst.
_DEPENDENCY_FIRST_RETRY_S: Final = 60
_DEPENDENCY_RETRY_COOLDOWN_S: Final = 20 * 60
_DEPENDENCY_RETRY_JITTER_MAX: Final = 1.2


_HELD_WHILE_FACTS_OFF = frozenset(
    {PipelineStage.REVIEW_FACT_WINDOWS, PipelineStage.CONVERGE_IDENTITIES}
)
"""Deployment- or lineage-level stages that wait while the facts layer is off."""


class WorkLedgerSettings(BaseSettings):
    """Retry backoff, claim leases and explicit route budgets for one deployment.

    ``lease_s`` is how long a claim stays valid without renewal. A worker renews
    its claims every third of it; a claim nobody renewed for that long belongs
    to a worker that died or stalled, and the reaper takes the row back.
    """

    model_config = SettingsConfigDict(env_prefix="REMEMBERSTACK_WORK_", extra="ignore")

    retry_backoff_base_s: float = 2.0
    retry_backoff_max_s: float = 60.0
    lease_s: float = Field(default=60.0, gt=0)
    budgets: tuple[CostBudget, ...] = ()

    @model_validator(mode="after")
    def require_unique_valid_budget_routes(self) -> Self:
        """Reject ambiguous ceilings and stage/lane pairs that cannot be queued."""
        routes: set[tuple[UUID, PipelineStage, ProcessingLane | None]] = set()
        for budget in self.budgets:
            if not lane_is_valid(
                stage=budget.stage,
                lane=None if budget.lane is None else budget.lane.value,
            ):
                raise ValueError(
                    f"stage {budget.stage} does not accept budget lane {budget.lane!r}"
                )
            route = (budget.deployment_id, budget.stage, budget.lane)
            if route in routes:
                raise ValueError(
                    "only one cost budget may be configured per deployment, stage, and lane"
                )
            routes.add(route)
        return self


@dataclass(frozen=True)
class _BudgetWindowSpend:
    """The database-clock window and deduplicated spend used by one pre-flight."""

    started_at: datetime
    ends_at: datetime
    spent_usd: Decimal


class WorkLedger:
    """The spine's typed gateway to processing_state and cost_ledger (D12/D67)."""

    def __init__(self, *, engine: Engine, settings: WorkLedgerSettings) -> None:
        """Bind the ledger to an explicit engine and explicit settings."""
        self._engine = engine
        self._settings = settings

    def enqueue(self, *, work: EnqueueWork) -> EnqueueOutcome:
        """Insert one unit of work idempotently and return what happened.

        A duplicate of an existing (deployment, target, stage, version) key never
        creates a second unit of work. A steady enqueue promotes a pending/failed
        backfill duplicate to the steady lane (live work keeps its freshness
        guarantee); a backfill enqueue can never demote steady work (D67).
        """
        _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            return enqueue_on(connection=connection, work=work)

    def claim_one(
        self,
        *,
        deployment_id: UUID,
        stage: PipelineStage,
        lane: ProcessingLane | None,
        processing_id: UUID | None = None,
    ) -> ClaimedWork | BudgetParked | None:
        """Claim, budget-park, or find no due row on one route.

        With ``processing_id`` only that row is considered (D147: a host that
        delivers one task at a time names it); it must be due on the route,
        exactly as an unnamed claim would require.

        The due row is locked before the current route-window spend is checked.
        Exhaustion durably parks it until the aligned window rolls, without
        consuming an attempt or touching its last error. Otherwise claiming
        clears any defer reason, moves it to running, increments attempts
        exactly once immediately before the handler begins, and grants the
        attempt a lease of ``lease_s`` seconds.
        """
        from rememberstack.spine.processing_layers import hold_window_reviews_on

        _require_valid_lane(stage=stage, lane=lane)
        with self._engine.begin() as connection:
            if stage in _HELD_WHILE_FACTS_OFF and hold_window_reviews_on(
                connection=connection, deployment_id=deployment_id
            ):
                # D143 §4.4: lineage-level window reviews and D166 identity
                # convergence wait while the facts layer is off; they run
                # when it is switched back on.
                return None
            route = {"deployment_id": deployment_id, "stage": stage, "lane": lane}
            row = (
                connection.execute(
                    _CLAIM_SELECT if processing_id is None else _CLAIM_SELECT_NAMED,
                    route
                    if processing_id is None
                    else {**route, "processing_id": processing_id},
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            budget = self._budget_for(
                deployment_id=deployment_id, stage=stage, lane=lane
            )
            if budget is not None:
                spend = _budget_window_spend(connection=connection, budget=budget)
                if spend.spent_usd >= budget.ceiling_usd:
                    connection.execute(
                        _PARK_BUDGET,
                        {
                            "processing_id": row["processing_id"],
                            "resume_at": spend.ends_at,
                        },
                    )
                    return BudgetParked(
                        processing_id=row["processing_id"],
                        resume_at=spend.ends_at,
                        spent_usd=spend.spent_usd,
                        ceiling_usd=budget.ceiling_usd,
                    )
            started = (
                connection.execute(
                    _CLAIM_START,
                    {
                        "processing_id": row["processing_id"],
                        "lease_s": self._settings.lease_s,
                    },
                )
                .mappings()
                .one()
            )
            return _claimed_work(row=started)

    def route_of(self, *, processing_id: UUID) -> QueueRoute | None:
        """The route one processing row belongs to, or None when it is gone."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(_SELECT_ROUTE, {"processing_id": processing_id})
                .mappings()
                .first()
            )
        if row is None:
            return None
        return QueueRoute(
            deployment_id=row["deployment_id"],
            stage=PipelineStage(row["stage"]),
            lane=None if row["lane"] is None else ProcessingLane(row["lane"]),
        )

    def complete(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        follow_up: tuple[EnqueueWork, ...] = (),
    ) -> tuple[EnqueueOutcome, ...]:
        """Mark a running attempt succeeded and enqueue its chain follow-ups atomically.

        The chain rule (a completing stage enqueues the next stage for its target)
        commits in the same transaction as the success mark, so a crash can never
        record success without the follow-up work existing.
        """
        for work in follow_up:
            _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            completing = _layer_frontier_of(
                connection=connection, processing_id=processing_id
            )
            updated = connection.execute(
                _COMPLETE, {"processing_id": processing_id, "attempt": attempt}
            ).rowcount
            if updated == 0:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not running; cannot complete"
                )
            outcomes = [
                enqueue_on(connection=connection, work=work) for work in follow_up
            ]
            if completing is not None:
                outcomes.extend(
                    _reach_layer_frontier(connection=connection, row=completing)
                )
            return tuple(outcomes)

    def complete_at_claims_boundary(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        boundary: object,
        follow_up: tuple[EnqueueWork, ...] = (),
        empty: object | None = None,
    ) -> tuple[EnqueueOutcome, ...]:
        """Complete ``embed_chunk`` and decide the claims layer (D143 §4.1).

        An unconfigured deployment enqueues the handler's follow-ups (one
        ``extract_claims`` job per chunk) or runs the D90 empty path exactly as
        before. A configured deployment records the version's gap and lets the
        lineage-ordered advance decide.
        """
        from rememberstack.spine.processing_layers import claims_boundary_on
        from rememberstack.spine.processing_layers import layer_configuration_on
        from rememberstack.spine.processing_layers import take_layer_fence_on
        from rememberstack.workers.base import ClaimsBoundary
        from rememberstack.workers.base import EmptyObsFlushComplete

        if not isinstance(boundary, ClaimsBoundary):
            raise TypeError("boundary must be ClaimsBoundary")
        if empty is not None and not isinstance(empty, EmptyObsFlushComplete):
            raise TypeError("empty must be EmptyObsFlushComplete")
        for work in follow_up:
            _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            take_layer_fence_on(
                connection=connection, deployment_id=boundary.deployment_id
            )
            configured = layer_configuration_on(
                connection=connection, deployment_id=boundary.deployment_id
            ).configured
            if not configured and empty is not None:
                return _complete_empty_obs_flush_on(
                    connection=connection,
                    processing_id=processing_id,
                    attempt=attempt,
                    empty=empty,
                    follow_up=follow_up,
                )
            if (
                connection.execute(
                    _COMPLETE, {"processing_id": processing_id, "attempt": attempt}
                ).rowcount
                == 0
            ):
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not running; cannot complete"
                )
            if not configured:
                return tuple(
                    enqueue_on(connection=connection, work=work) for work in follow_up
                )
            return tuple(
                claims_boundary_on(
                    connection=connection,
                    deployment_id=boundary.deployment_id,
                    version_id=boundary.version_id,
                    lane=boundary.lane,
                )
            )

    def complete_chunk_selection(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        barrier: object,
        follow_up: tuple[EnqueueWork, ...] = (),
    ) -> tuple[EnqueueOutcome, ...]:
        """Complete Selection and atomically open Claimify after all results exist."""
        from rememberstack.model import ProcessingTarget
        from rememberstack.spine.selection_catalog import require_extraction_sources_on
        from rememberstack.workers.base import SelectionChunkBarrier

        if not isinstance(barrier, SelectionChunkBarrier):
            raise TypeError("barrier must be SelectionChunkBarrier")
        for work in follow_up:
            _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            chunk_id = connection.execute(
                _SELECT_TARGET_ID, {"processing_id": processing_id}
            ).scalar_one()
            require_extraction_sources_on(
                connection=connection,
                deployment_id=barrier.deployment_id,
                chunk_ids=(chunk_id,),
            )
            connection.execute(
                _ADVISORY_LOCK_REPRESENTATION,
                {"representation_id": barrier.representation_id},
            )
            if (
                connection.execute(
                    _COMPLETE, {"processing_id": processing_id, "attempt": attempt}
                ).rowcount
                == 0
            ):
                raise WorkNotRunningError("Selection work is no longer running")
            outcomes = [
                enqueue_on(connection=connection, work=work) for work in follow_up
            ]
            params = {
                "deployment_id": barrier.deployment_id,
                "representation_id": barrier.representation_id,
                "chunker_version": barrier.chunker_version,
                "extractor_version": barrier.extractor_version,
            }
            missing = connection.execute(
                _SELECTION_BARRIER_MISSING, params
            ).scalar_one()
            if missing:
                return tuple(outcomes)
            chunk_ids = connection.execute(
                text("""
                SELECT chunk_id FROM chunks WHERE representation_id=:representation_id
                  AND chunker_version=:chunker_version ORDER BY ordinal
            """),
                params,
            ).scalars()
            for target_id in chunk_ids:
                outcomes.append(
                    enqueue_on(
                        connection=connection,
                        work=EnqueueWork(
                            deployment_id=barrier.deployment_id,
                            target_kind=ProcessingTarget.CHUNK,
                            target_id=target_id,
                            stage=PipelineStage.GROUND_CLAIMS,
                            component_version=barrier.extractor_version,
                            content_hash=barrier.content_hash,
                            lane=barrier.lane,
                            payload={
                                "version_id": str(barrier.version_id),
                                "representation_id": str(barrier.representation_id),
                                "chunk_id": str(target_id),
                            },
                        ),
                    )
                )
            return tuple(outcomes)

    def complete_chunk_extract(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        barrier: object,
        follow_up: tuple[EnqueueWork, ...] = (),
    ) -> tuple[EnqueueOutcome, ...]:
        """D84: mark one chunk extract succeeded and maybe enqueue normalize.

        After this row is succeeded in the same transaction, require every chunk
        of the representation to have a succeeded ground_claims row at the
        extractor version **and** claim/decision/occurrence extract evidence.
        Only then enqueue version-level ``normalize_relations`` (idempotent).
        """
        from rememberstack.spine.processing_layers import facts_boundary_on
        from rememberstack.spine.processing_layers import layer_configuration_on
        from rememberstack.spine.processing_layers import take_layer_fence_on
        from rememberstack.workers.base import ExtractChunkBarrier

        if not isinstance(barrier, ExtractChunkBarrier):
            raise TypeError("barrier must be ExtractChunkBarrier")
        for work in follow_up:
            _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            # D143 §3.3: the layer fence comes before the barrier locks.
            take_layer_fence_on(
                connection=connection, deployment_id=barrier.deployment_id
            )
            # Serialize barrier evaluation for one representation (P1.1 dual-review).
            # PostgreSQL supports one bigint key or two integer keys, never two
            # bigint keys. Hash a namespaced UUID to one stable bigint, matching
            # the repository's other entity-scoped advisory locks.
            connection.execute(
                _ADVISORY_LOCK_REPRESENTATION,
                {"representation_id": barrier.representation_id},
            )
            updated = connection.execute(
                _COMPLETE, {"processing_id": processing_id, "attempt": attempt}
            ).rowcount
            if updated == 0:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not running; cannot complete"
                )
            outcomes = [
                enqueue_on(connection=connection, work=work) for work in follow_up
            ]
            if _extract_barrier_ready(
                connection=connection,
                deployment_id=barrier.deployment_id,
                representation_id=barrier.representation_id,
                chunker_version=barrier.chunker_version,
                extractor_version=barrier.extractor_version,
            ):
                if layer_configuration_on(
                    connection=connection, deployment_id=barrier.deployment_id
                ).configured:
                    # D143: the facts boundary of a configured deployment.
                    outcomes.extend(
                        facts_boundary_on(
                            connection=connection,
                            deployment_id=barrier.deployment_id,
                            version_id=barrier.version_id,
                            lane=barrier.lane,
                        )
                    )
                    return tuple(outcomes)
                # D88: materialize the full claim normalize set atomically with
                # the extract barrier handoff (no partial fan-out).
                outcomes.extend(
                    _enqueue_claim_normalize_fanout(
                        connection=connection,
                        deployment_id=barrier.deployment_id,
                        version_id=barrier.version_id,
                        representation_id=barrier.representation_id,
                        chunker_version=barrier.chunker_version,
                        extractor_version=barrier.extractor_version,
                        normalize_component_version=barrier.normalize_component_version,
                        content_hash=barrier.content_hash,
                        lane=barrier.lane,
                    )
                )
            return tuple(outcomes)

    def complete_claim_normalize(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        barrier: object,
        follow_up: tuple[EnqueueWork, ...] = (),
    ) -> tuple[EnqueueOutcome, ...]:
        """D88: mark one claim normalize succeeded and maybe enqueue downstream.

        Serializes on a representation-scoped advisory lock (same race class as
        D84). When every expected claim has succeeded at the fan-out normalizer
        version, enqueues the ordered observation flush stage for the version.
        """
        from rememberstack.spine.processing_layers import facts_entered_on
        from rememberstack.spine.processing_layers import layer_configuration_on
        from rememberstack.spine.processing_layers import take_layer_fence_on
        from rememberstack.workers.base import ClaimNormalizeBarrier

        if not isinstance(barrier, ClaimNormalizeBarrier):
            raise TypeError("barrier must be ClaimNormalizeBarrier")
        for work in follow_up:
            _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            # D143 §3.3: the layer fence comes before the barrier locks.
            take_layer_fence_on(
                connection=connection, deployment_id=barrier.deployment_id
            )
            configured = layer_configuration_on(
                connection=connection, deployment_id=barrier.deployment_id
            ).configured
            claim_id = connection.execute(
                _SELECT_TARGET_ID, {"processing_id": processing_id}
            ).scalar_one()
            # Discover every version that lists this claim as a D56 occurrence
            # (including the work's own payload coordinates). Acquire ALL
            # representation locks in sorted order BEFORE complete+barrier so
            # concurrent multi-claim completes cannot deadlock.
            by_rep: dict[str, list[dict[str, object]]] = {}
            primary = {
                "deployment_id": barrier.deployment_id,
                "version_id": barrier.version_id,
                "representation_id": barrier.representation_id,
                "chunker_version": barrier.chunker_version,
                "doc_id": barrier.doc_id,
            }
            by_rep[str(barrier.representation_id)] = [primary]
            for row in connection.execute(
                _VERSIONS_WITH_CLAIM_OCCURRENCE,
                {
                    "claim_id": claim_id,
                    "extractor_version": barrier.extractor_version,
                    "deployment_id": barrier.deployment_id,
                },
            ).mappings():
                key = str(row["representation_id"])
                if (
                    row["representation_id"] == barrier.representation_id
                    and row["version_id"] == barrier.version_id
                ):
                    continue
                by_rep.setdefault(key, []).append(dict(row))
            for rep_key in sorted(by_rep):
                connection.execute(
                    _ADVISORY_LOCK_NORMALIZE_BARRIER,
                    {"representation_id": UUID(rep_key)},
                )
            updated = connection.execute(
                _COMPLETE, {"processing_id": processing_id, "attempt": attempt}
            ).rowcount
            if updated == 0:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not running; cannot complete"
                )
            outcomes = [
                enqueue_on(connection=connection, work=work) for work in follow_up
            ]
            reused_projection_versions: list[UUID] = []
            for rep_key in sorted(by_rep):
                for candidate in by_rep[rep_key]:
                    deployment_id = UUID(str(candidate["deployment_id"]))
                    version_id = UUID(str(candidate["version_id"]))
                    representation_id = UUID(str(candidate["representation_id"]))
                    chunker_version = str(candidate["chunker_version"])
                    # Do not open a sibling barrier until its extract set has
                    # closed (extract barrier ready) — otherwise a partial
                    # D56 attach can look like a complete normalize set.
                    if not _extract_barrier_ready(
                        connection=connection,
                        deployment_id=deployment_id,
                        representation_id=representation_id,
                        chunker_version=chunker_version,
                        extractor_version=barrier.extractor_version,
                    ):
                        continue
                    if not _normalize_claim_barrier_ready(
                        connection=connection,
                        deployment_id=deployment_id,
                        version_id=version_id,
                        representation_id=representation_id,
                        chunker_version=chunker_version,
                        extractor_version=barrier.extractor_version,
                        normalize_version=barrier.normalize_component_version,
                    ):
                        continue
                    # D143 §4.3: a sibling sharing the claim runs fact work only
                    # once advance admitted it; entering facts later opens its
                    # flush itself when every claim is already normalised.
                    if configured and not facts_entered_on(
                        connection=connection,
                        deployment_id=deployment_id,
                        version_id=version_id,
                    ):
                        continue
                    outcomes.extend(
                        _enqueue_entity_obs_flush_fanout(
                            connection=connection,
                            deployment_id=deployment_id,
                            version_id=version_id,
                            representation_id=representation_id,
                            chunker_version=chunker_version,
                            extractor_version=barrier.extractor_version,
                            normalize_component_version=(
                                barrier.normalize_component_version
                            ),
                            obs_flush_component_version=(
                                barrier.obs_flush_component_version
                            ),
                            content_hash=barrier.content_hash,
                            lane=barrier.lane,
                            doc_id=UUID(str(candidate["doc_id"])),
                            reused_projection_versions=reused_projection_versions,
                        )
                    )
            register_reused_projection_dependencies_on(
                connection=connection,
                deployment_id=barrier.deployment_id,
                version_ids=reused_projection_versions,
                normalizer_version=barrier.normalize_component_version,
            )
            return tuple(outcomes)

    def complete_entity_obs_flush(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        barrier: object,
        follow_up: tuple[EnqueueWork, ...] = (),
    ) -> tuple[EnqueueOutcome, ...]:
        """D90: mark one entity obs-flush unit succeeded; maybe open supersession."""
        from rememberstack.model import ProcessingTarget
        from rememberstack.spine.supersession import ADJUDICATOR_VERSION
        from rememberstack.workers.base import EntityObsFlushBarrier
        from rememberstack.workers.p1 import P1_EMBED_CLAIMS_VERSION

        if not isinstance(barrier, EntityObsFlushBarrier):
            raise TypeError("barrier must be EntityObsFlushBarrier")
        for work in follow_up:
            _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            related = (
                connection.execute(
                    _RELATED_MANAGED_FLUSH_BARRIERS,
                    {
                        "deployment_id": barrier.deployment_id,
                        "version_id": barrier.version_id,
                        "normalizer_version": barrier.normalizer_version,
                        "component_version": barrier.obs_flush_component_version,
                    },
                )
                .mappings()
                .all()
            )
            # A historical unit may have completed before a funded worker
            # published their shared application. Revisit that exact barrier.
            barriers = (
                barrier,
                *(
                    barrier.model_copy(
                        update={
                            **row,
                            "lane": ProcessingLane(row["lane"])
                            if row["lane"]
                            else None,
                        }
                    )
                    for row in related
                ),
            )
            for representation in sorted({item.representation_id for item in barriers}):
                connection.execute(
                    _ADVISORY_LOCK_NORMALIZE_BARRIER,
                    {"representation_id": representation},
                )
            updated = connection.execute(
                _COMPLETE, {"processing_id": processing_id, "attempt": attempt}
            ).rowcount
            if updated == 0:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not running; cannot complete"
                )
            outcomes = [
                enqueue_on(connection=connection, work=work) for work in follow_up
            ]
            claimed_version = barrier.version_id
            for barrier in barriers:
                if not _entity_obs_flush_barrier_ready(
                    connection=connection,
                    deployment_id=barrier.deployment_id,
                    version_id=barrier.version_id,
                    normalizer_version=barrier.normalizer_version,
                    obs_flush_version=barrier.obs_flush_component_version,
                ):
                    if barrier.version_id == claimed_version:
                        requeued = (
                            connection.execute(
                                _REQUEUE_MARKED_HISTORICAL_FLUSH,
                                {"processing_id": processing_id},
                            )
                            .mappings()
                            .one_or_none()
                        )
                        if requeued is not None:
                            _announce_released_on(
                                connection=connection,
                                row=requeued,
                                stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
                            )
                    continue
                # Durable expected-set marker must already exist from fan-out.
                # Do not invent barrier_complete from handler-supplied coordinates.
                existing_status = connection.execute(
                    _SELECT_OBS_FLUSH_VERSION_STATE,
                    {
                        "deployment_id": barrier.deployment_id,
                        "version_id": barrier.version_id,
                        "normalizer_version": barrier.normalizer_version,
                    },
                ).scalar_one_or_none()
                if existing_status is None:
                    continue
                if existing_status not in ("materialized", "barrier_complete"):
                    continue
                connection.execute(
                    _UPSERT_OBS_FLUSH_VERSION_STATE,
                    {
                        "deployment_id": barrier.deployment_id,
                        "version_id": barrier.version_id,
                        "normalizer_version": barrier.normalizer_version,
                        "representation_id": barrier.representation_id,
                        "chunker_version": barrier.chunker_version,
                        "extractor_version": barrier.extractor_version,
                        "content_hash": barrier.content_hash,
                        "fanout_status": "barrier_complete",
                    },
                )
                doc_id = barrier.doc_id
                outcomes.append(
                    enqueue_on(
                        connection=connection,
                        work=EnqueueWork(
                            deployment_id=barrier.deployment_id,
                            target_kind=ProcessingTarget.DOCUMENT_VERSION,
                            target_id=barrier.version_id,
                            stage=PipelineStage.ADJUDICATE_SUPERSESSION,
                            component_version=ADJUDICATOR_VERSION,
                            content_hash=barrier.content_hash,
                            lane=barrier.lane,
                            payload={
                                "version_id": str(barrier.version_id),
                                "representation_id": str(barrier.representation_id),
                                "doc_id": str(doc_id) if doc_id is not None else None,
                                "normalizer_version": barrier.normalizer_version,
                                "chunker_version": barrier.chunker_version,
                            },
                        ),
                    )
                )
                outcomes.append(
                    enqueue_on(
                        connection=connection,
                        work=EnqueueWork(
                            deployment_id=barrier.deployment_id,
                            target_kind=ProcessingTarget.DOCUMENT_VERSION,
                            target_id=barrier.version_id,
                            stage=PipelineStage.EMBED_CLAIM,
                            component_version=P1_EMBED_CLAIMS_VERSION,
                            content_hash=barrier.content_hash,
                            lane=barrier.lane,
                            payload={
                                "version_id": str(barrier.version_id),
                                "representation_id": str(barrier.representation_id),
                            },
                        ),
                    )
                )
            return tuple(outcomes)

    def complete_empty_obs_flush(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        empty: object,
        follow_up: tuple[EnqueueWork, ...] = (),
    ) -> tuple[EnqueueOutcome, ...]:
        """D90: complete upstream work and durable-empty obs flush for a version."""
        from rememberstack.workers.base import EmptyObsFlushComplete

        if not isinstance(empty, EmptyObsFlushComplete):
            raise TypeError("empty must be EmptyObsFlushComplete")
        for work in follow_up:
            _require_valid_lane(stage=work.stage, lane=work.lane)
        with self._engine.begin() as connection:
            return _complete_empty_obs_flush_on(
                connection=connection,
                processing_id=processing_id,
                attempt=attempt,
                empty=empty,
                follow_up=follow_up,
            )

    def fail(
        self,
        *,
        processing_id: UUID,
        attempt: int,
        error: str,
        retryable: bool,
        dependency_unavailable: bool = False,
    ) -> datetime | None:
        """Record a failed attempt with the runner's diagnostic (core value 6).

        A retryable failure with attempts remaining schedules a retry backoff
        (status failed, defer_reason retry_backoff, not_before in the future) and
        returns the scheduled time — the caller re-announces it through the
        queue port (packaging §3: retry paths call the port in both profiles). A
        dependency outage gets a longer, staggered delay. A failure at the
        attempt limit, or a non-retryable one, dead-letters the
        row and returns None. Only the running ``attempt`` can fail: an attempt
        whose lease the reaper took back has nothing left to record.
        """
        with self._engine.begin() as connection:
            managed_entity_deployment = connection.execute(
                _OBS_FLUSH_DEPLOYMENT, {"processing_id": processing_id}
            ).scalar_one_or_none()
            if managed_entity_deployment is not None:
                lock_managed_application_stream_on(
                    connection=connection, deployment_id=managed_entity_deployment
                )
            row = (
                connection.execute(_SELECT_FOR_FAIL, {"processing_id": processing_id})
                .mappings()
                .first()
            )
            if row is None:
                raise WorkNotFoundError(
                    f"processing row {processing_id} does not exist"
                )
            if row["status"] != "running" or int(row["attempts"]) != attempt:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not running attempt"
                    f" {attempt}; cannot fail it"
                )
            attempts, max_attempts = int(row["attempts"]), int(row["max_attempts"])
            if retryable and attempts < max_attempts:
                backoff_s = min(
                    self._settings.retry_backoff_base_s * 2 ** min(attempts - 1, 30),
                    self._settings.retry_backoff_max_s,
                )
                if dependency_unavailable:
                    delay_s = (
                        _DEPENDENCY_FIRST_RETRY_S
                        if attempts == 1
                        else _DEPENDENCY_RETRY_COOLDOWN_S
                    )
                    backoff_s = max(
                        backoff_s,
                        delay_s * random.uniform(1, _DEPENDENCY_RETRY_JITTER_MAX),
                    )
                scheduled = connection.execute(
                    _FAIL_RETRY,
                    {
                        "processing_id": processing_id,
                        "error": error,
                        "backoff_s": backoff_s,
                    },
                ).scalar_one()
                return scheduled
            if row["stage"] == "normalize_relations" and row["target_kind"] == "claim":
                recovered = _recover_claim_normalization_on(
                    connection=connection,
                    processing_id=processing_id,
                    allow_running=True,
                )
                if recovered is not None:
                    return recovered["not_before"]
            if (
                row["stage"] == "adjudicate_observations"
                and row["target_kind"] == "entity"
            ):
                _retire_terminal_managed_flush_on(
                    connection=connection, failed_work=row
                )
            connection.execute(
                _FAIL_DEAD_LETTER, {"processing_id": processing_id, "error": error}
            )
            return None

    def due_routes(
        self,
        *,
        deployment_id: UUID,
        routes: Sequence[tuple[PipelineStage, ProcessingLane | None]],
    ) -> tuple[tuple[PipelineStage, ProcessingLane | None], ...]:
        """Return, in the given order, the routes that have claimable work now.

        One round trip probes every route with the claim's own due predicate,
        so a worker serving many routes does not open a claim transaction per
        empty route. The answer is a hint: a claim on a listed route can still
        find nothing (another worker took it, or a hold applies).
        """
        if not routes:
            return ()
        with self._engine.connect() as connection:
            due = set(
                connection.execute(
                    _DUE_ROUTES,
                    {
                        "deployment_id": deployment_id,
                        "stages": [stage.value for stage, _ in routes],
                        "lanes": [
                            lane.value if lane is not None else None
                            for _, lane in routes
                        ],
                    },
                ).scalars()
            )
        return tuple(route for index, route in enumerate(routes, 1) if index in due)

    @property
    def lease_renewal_interval_s(self) -> float:
        """How often a worker renews its claims: a third of the lease."""
        return self._settings.lease_s / 3

    def renew_lease(self, *, processing_id: UUID, attempt: int) -> bool:
        """Extend the lease of a running attempt; False when the attempt lost it.

        A False answer means the reaper already took the row back (and another
        attempt may be running it); the caller's later complete or fail will be
        refused for the same reason.
        """
        with self._engine.begin() as connection:
            return (
                connection.execute(
                    _RENEW_LEASE,
                    {
                        "processing_id": processing_id,
                        "attempt": attempt,
                        "lease_s": self._settings.lease_s,
                    },
                ).rowcount
                == 1
            )

    def reap_expired_leases(
        self, *, deployment_id: UUID, stages: Collection[PipelineStage] | None = None
    ) -> tuple[ExpiredLease, ...]:
        """One sweep: take back running attempts whose lease expired.

        ``stages`` limits the sweep (a worker sweeps the stages it serves);
        ``None`` sweeps every stage, for a sweeper that serves a database
        without running its handlers.

        Such an attempt's worker was killed or stalled. A row with attempts
        left returns to ``pending``, due now, so the next claim retries it; a
        row that used its last attempt is dead-lettered, because claiming
        requires ``attempts < max_attempts`` and requeueing it would strand it.
        A task that kills its worker every time therefore dead-letters after
        ``max_attempts`` instead of looping. Rows another reaper is taking are
        skipped. The caller announces the requeued rows and runs the
        terminal-failure finalizer of each dead-lettered row's stage (for
        ``convert``, marking the version failed), as ``Worker`` does.
        """
        with self._engine.begin() as connection:
            if stages is None or PipelineStage.ADJUDICATE_OBSERVATIONS in stages:
                lock_managed_application_stream_on(
                    connection=connection, deployment_id=deployment_id
                )
            rows = (
                connection.execute(
                    _REAP_EXPIRED_LEASES,
                    {
                        "deployment_id": deployment_id,
                        "stages": None
                        if stages is None
                        else [stage.value for stage in stages],
                    },
                )
                .mappings()
                .all()
            )
            for row in rows:
                if (
                    not row["requeued"]
                    and row["stage"] == "adjudicate_observations"
                    and row["target_kind"] == "entity"
                ):
                    _retire_terminal_managed_flush_on(
                        connection=connection, failed_work=row
                    )
            recovered = {
                row["processing_id"]
                for row in rows
                if not row["requeued"]
                and row["stage"] == "normalize_relations"
                and row["target_kind"] == "claim"
                and _recover_claim_normalization_on(
                    connection=connection,
                    processing_id=row["processing_id"],
                    allow_running=False,
                )
                is not None
            }
            return tuple(
                ExpiredLease(
                    work=_claimed_work(row=row),
                    requeued=row["requeued"] or row["processing_id"] in recovered,
                )
                for row in rows
            )

    def park_for_budget(self, *, processing_id: UUID, resume_at: datetime) -> None:
        """Park queued work until its budget window rolls (D67).

        Parking happens at claim-time pre-flight, before an attempt starts: it
        applies only to pending/failed rows (a running attempt is never parked — that
        would allow a second concurrent claim), sets defer_reason budget with a
        future not_before, consumes no attempt, and touches no error state, so
        it can never cause dead-lettering.
        """
        with self._engine.begin() as connection:
            updated = connection.execute(
                _PARK_BUDGET, {"processing_id": processing_id, "resume_at": resume_at}
            ).rowcount
            if updated == 0:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not queued; only queued "
                    "work can be budget-parked"
                )

    def park_no_route(self, *, processing_id: UUID, attempt: int, mime: str) -> None:
        """Return a convert claim that found no route before doing work (D117).

        Only the matching running convert attempt can transition. The unused
        claim is refunded, historical errors remain, and no retry is scheduled.

        ``mime`` is the stored MIME the handler found unroutable. An ingest
        may meanwhile have replaced it with a routable one and released the
        parked rows — which excludes this running claim. The park therefore
        locks the content row (the lock that replacement takes) and parks
        only if the MIME is unchanged; otherwise the claim returns to the
        queue unparked and is announced, so it converts with the new MIME.
        """
        with self._engine.begin() as connection:
            parked = (
                connection.execute(
                    _PARK_NO_ROUTE,
                    {"processing_id": processing_id, "attempt": attempt, "mime": mime},
                )
                .scalars()
                .all()
            )
            if len(parked) != 1:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not the running convert attempt"
                )
            if parked[0] is None:
                connection.execute(_WAKE, {"processing_id": str(processing_id)})

    def park_for_admission(self, *, processing_id: UUID, attempt: int) -> None:
        """Return a measured convert claim to wait for the meter's approval.

        The handler recorded the version's measurement before raising, so
        only the matching running convert attempt transitions; its claim is
        refunded. The approval may already have been recorded meanwhile: the
        park locks the measurement row (the lock the approval takes) and
        parks only while it is unaccepted; otherwise the claim returns to the
        queue unparked and is announced.
        """
        with self._engine.begin() as connection:
            parked = (
                connection.execute(
                    _PARK_ADMISSION,
                    {"processing_id": processing_id, "attempt": attempt},
                )
                .mappings()
                .all()
            )
            if len(parked) != 1:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not the running convert attempt"
                )
            if parked[0]["defer_reason"] is None:
                _announce_released_on(connection=connection, row=parked[0])

    def defer_fact_stream(self, *, processing_id: UUID, attempt: int) -> datetime:
        """Reschedule a blocked flush and preserve both its attempt identity and retry allowance."""
        with self._engine.begin() as connection:
            resume_at = connection.execute(
                _DEFER_FACT_STREAM, {"processing_id": processing_id, "attempt": attempt}
            ).scalar_one_or_none()
            if resume_at is None:
                raise WorkNotRunningError(
                    f"processing row {processing_id} is not the running fact flush attempt"
                )
            return resume_at

    def resume_no_route(
        self, *, deployment_id: UUID, routable_mimes: Collection[str]
    ) -> tuple[UUID, ...]:
        """Release only parked conversions whose stored MIME is now routable.

        Configuration is the caller's validated route table. The worker checks
        again before doing any conversion, covering separately restarted workers.
        """
        with self._engine.begin() as connection:
            released = tuple(
                row["processing_id"]
                for row in connection.execute(
                    _RESUME_NO_ROUTE,
                    {
                        "deployment_id": deployment_id,
                        "routable_mimes": list(routable_mimes),
                    },
                ).mappings()
            )
        for processing_id in released:
            self.wake(processing_id=processing_id)
        return released

    def wake(self, *, processing_id: UUID) -> None:
        """Announce an existing committed row on the self-host wake channel.

        The initial wake after enqueue is the schema-owned insert trigger; this
        primitive re-announces for retry, replay, and janitor paths. It never
        creates or mutates work state (the port contract), and SQL stays in the
        spine — adapters call this, never NOTIFY directly.
        """
        with self._engine.begin() as connection:
            connection.execute(_WAKE, {"processing_id": str(processing_id)})

    def replay_dead_letter(
        self,
        *,
        deployment_id: UUID,
        processing_id: UUID,
        attempt_allowance: int = 1,
        lane: ProcessingLane | None = None,
        not_before: datetime | None = None,
    ) -> DeadLetterReplayResult:
        """Reopen exactly one deployment-owned dead letter for explicit replay.

        The transition preserves the attempts already consumed and the complete
        previous error. It grants only the requested additional attempt budget,
        defaults to due now, and may reroute only to a lane accepted by the
        row's immutable stage. Delivery is announced separately after commit.
        """
        if attempt_allowance < 1:
            raise ValueError("dead-letter replay requires at least one new attempt")
        if not_before is not None and (
            not_before.tzinfo is None or not_before.utcoffset() != timedelta(0)
        ):
            raise ValueError("dead-letter replay not_before must be UTC")
        with self._engine.begin() as connection:
            existing = (
                connection.execute(
                    _SELECT_DEAD_LETTER_FOR_REPLAY,
                    {"deployment_id": deployment_id, "processing_id": processing_id},
                )
                .mappings()
                .one_or_none()
            )
            if existing is None:
                raise WorkNotFoundError(
                    f"processing row {processing_id} does not exist in deployment "
                    f"{deployment_id}"
                )
            if existing["status"] != "dead_letter":
                raise WorkNotDeadLetterError(
                    f"processing row {processing_id} has status {existing['status']}; "
                    "only dead-letter rows can be replayed"
                )
            stage = PipelineStage(existing["stage"])
            replay_lane = (
                None
                if existing["lane"] is None and lane is None
                else lane or ProcessingLane(existing["lane"])
            )
            _require_valid_lane(stage=stage, lane=replay_lane)
            attempts = int(existing["attempts"])
            if attempts + attempt_allowance > 32_767:
                raise ValueError("dead-letter replay attempt budget exceeds smallint")
            replayed = (
                connection.execute(
                    _REPLAY_DEAD_LETTER,
                    {
                        "processing_id": processing_id,
                        "lane": replay_lane,
                        "attempt_allowance": attempt_allowance,
                        "not_before": not_before,
                    },
                )
                .mappings()
                .one()
            )
        return DeadLetterReplayResult(
            processing_id=processing_id,
            route=QueueRoute(
                deployment_id=deployment_id, stage=stage, lane=replay_lane
            ),
            not_before=replayed["not_before"],
            attempts=int(replayed["attempts"]),
            max_attempts=int(replayed["max_attempts"]),
        )

    def record_call(self, *, call: RecordCall) -> bool:
        """Attribute one billed call to the running attempt; idempotent per call key.

        Stage, lane, attempt, and target attribution are copied from the locked
        running row (D67) — a caller or delivery envelope can never choose them.
        The call must come from the attempt that holds the row (D145): a call
        finished by an attempt whose claim was taken back is refused, so it can
        never land on (and deduplicate) a newer attempt's calls. Returns False
        when the (processing, attempt, call_key) row already exists, so an
        acknowledged-late retry cannot double-bill.
        """
        with self._engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '15s'"))
            connection.execute(
                text("SET LOCAL idle_in_transaction_session_timeout = '15s'")
            )
            row = (
                connection.execute(
                    _SELECT_FOR_COST, {"processing_id": call.processing_id}
                )
                .mappings()
                .first()
            )
            if row is None:
                raise WorkNotFoundError(
                    f"processing row {call.processing_id} does not exist"
                )
            if row["status"] != "running" or int(row["attempts"]) != call.attempt:
                raise WorkNotRunningError(
                    f"processing row {call.processing_id} is not running attempt"
                    f" {call.attempt}; cost attribution requires the running attempt"
                )
            inserted = connection.execute(
                _INSERT_COST,
                {
                    "cost_id": uuid4(),
                    "deployment_id": row["deployment_id"],
                    "processing_id": call.processing_id,
                    "stage": row["stage"],
                    "lane": row["lane"],
                    "target_kind": row["target_kind"],
                    "target_id": row["target_id"],
                    "component_version": row["component_version"],
                    "attempt": row["attempts"],
                    "call_key": call.call_key,
                    "model_name": call.model_name,
                    "tier": call.tier,
                    "tokens_in": call.tokens_in,
                    "tokens_out": call.tokens_out,
                    "cost_usd": call.cost_usd,
                    "latency_ms": call.latency_ms,
                    "outcome": call.outcome,
                },
            ).rowcount
            return inserted == 1

    def _budget_for(
        self, *, deployment_id: UUID, stage: PipelineStage, lane: ProcessingLane | None
    ) -> CostBudget | None:
        """Return the one validated ceiling for a route, if the operator configured it."""
        return next(
            (
                budget
                for budget in self._settings.budgets
                if budget.deployment_id == deployment_id
                and budget.stage == stage
                and budget.lane == lane
            ),
            None,
        )


def extract_barrier_ready_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    representation_id: UUID,
    chunker_version: str,
    extractor_version: str,
) -> bool:
    """Whether every chunk of the grid finished extraction (public D84 barrier)."""
    return _extract_barrier_ready(
        connection=connection,
        deployment_id=deployment_id,
        representation_id=representation_id,
        chunker_version=chunker_version,
        extractor_version=extractor_version,
    )


def enqueue_claim_normalize_fanout_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_id: UUID,
    representation_id: UUID,
    chunker_version: str,
    extractor_version: str,
    normalize_component_version: str,
    content_hash: str,
    lane: ProcessingLane | None,
) -> list[EnqueueOutcome]:
    """Open the D88 claim normalize fan-out for a version (public entry, D143)."""
    return _enqueue_claim_normalize_fanout(
        connection=connection,
        deployment_id=deployment_id,
        version_id=version_id,
        representation_id=representation_id,
        chunker_version=chunker_version,
        extractor_version=extractor_version,
        normalize_component_version=normalize_component_version,
        content_hash=content_hash,
        lane=lane,
    )


@dataclass(frozen=True, slots=True)
class _CompletingRow:
    """A completing work row whose success may move a D143 layer frontier."""

    deployment_id: UUID
    version_id: UUID
    event: Literal["claims_frontier", "facts_frontier", "claims_reconciled"]


def _layer_frontier_of(
    *, connection: Connection, processing_id: UUID
) -> _CompletingRow | None:
    """Take the layer fence when the completing row can move a layer frontier.

    ``embed_claim`` moves the claims frontier; the full reconcile moves the
    facts frontier; the claims-mode reconcile releases a version waiting to
    enter facts. Other rows return None and take no lock.
    """
    from rememberstack.spine.processing_layers import take_layer_fence_on
    from rememberstack.workers.reconcile import RECONCILE_CLAIMS_VERSION
    from rememberstack.workers.reconcile import RECONCILE_VERSION

    row = (
        connection.execute(_SELECT_COMPLETING_ROW, {"processing_id": processing_id})
        .mappings()
        .first()
    )
    if row is None or row["target_kind"] != "document_version":
        return None
    stage = PipelineStage(str(row["stage"]))
    event: Literal["claims_frontier", "facts_frontier", "claims_reconciled"]
    if stage is PipelineStage.EMBED_CLAIM:
        event = "claims_frontier"
    elif stage is PipelineStage.RECONCILE and row["component_version"] == (
        RECONCILE_VERSION
    ):
        event = "facts_frontier"
    elif stage is PipelineStage.RECONCILE and row["component_version"] == (
        RECONCILE_CLAIMS_VERSION
    ):
        event = "claims_reconciled"
    else:
        return None
    take_layer_fence_on(connection=connection, deployment_id=row["deployment_id"])
    return _CompletingRow(
        deployment_id=row["deployment_id"], version_id=row["target_id"], event=event
    )


def _reach_layer_frontier(
    *, connection: Connection, row: _CompletingRow
) -> list[EnqueueOutcome]:
    """Run the D143 frontier hook for a configured deployment (no-op otherwise)."""
    from rememberstack.model.client import ProcessingLayer
    from rememberstack.spine.processing_layers import frontier_reached_on
    from rememberstack.spine.processing_layers import layer_configuration_on

    if not layer_configuration_on(
        connection=connection, deployment_id=row.deployment_id
    ).configured:
        return []
    return frontier_reached_on(
        connection=connection,
        deployment_id=row.deployment_id,
        version_id=row.version_id,
        layer=ProcessingLayer.FACTS
        if row.event != "claims_frontier"
        else ProcessingLayer.CLAIMS,
        delete_gap=row.event != "claims_reconciled",
    )


def _complete_empty_obs_flush_on(
    *,
    connection: Connection,
    processing_id: UUID,
    attempt: int,
    empty: "EmptyObsFlushComplete",
    follow_up: tuple[EnqueueWork, ...],
) -> tuple[EnqueueOutcome, ...]:
    """D90 empty path inside the caller's transaction (unconfigured deployments)."""
    from rememberstack.model import ProcessingTarget
    from rememberstack.spine.supersession import ADJUDICATOR_VERSION
    from rememberstack.workers.p1 import P1_EMBED_CLAIMS_VERSION

    connection.execute(
        _ADVISORY_LOCK_NORMALIZE_BARRIER, {"representation_id": empty.representation_id}
    )
    updated = connection.execute(
        _COMPLETE, {"processing_id": processing_id, "attempt": attempt}
    ).rowcount
    if updated == 0:
        raise WorkNotRunningError(
            f"processing row {processing_id} is not running; cannot complete"
        )
    outcomes = [enqueue_on(connection=connection, work=work) for work in follow_up]
    existing = connection.execute(
        _SELECT_OBS_FLUSH_VERSION_STATE,
        {
            "deployment_id": empty.deployment_id,
            "version_id": empty.version_id,
            "normalizer_version": empty.normalizer_version,
        },
    ).first()
    if existing is None:
        connection.execute(
            _UPSERT_OBS_FLUSH_VERSION_STATE,
            {
                "deployment_id": empty.deployment_id,
                "version_id": empty.version_id,
                "normalizer_version": empty.normalizer_version,
                "representation_id": empty.representation_id,
                "chunker_version": empty.chunker_version,
                "extractor_version": empty.extractor_version,
                "content_hash": empty.content_hash,
                "fanout_status": "empty_complete",
            },
        )
    # Always ensure supersession + embed are present for empty paths.
    outcomes.append(
        enqueue_on(
            connection=connection,
            work=EnqueueWork(
                deployment_id=empty.deployment_id,
                target_kind=ProcessingTarget.DOCUMENT_VERSION,
                target_id=empty.version_id,
                stage=PipelineStage.ADJUDICATE_SUPERSESSION,
                component_version=ADJUDICATOR_VERSION,
                content_hash=empty.content_hash,
                lane=empty.lane,
                payload={
                    "version_id": str(empty.version_id),
                    "representation_id": str(empty.representation_id),
                    "doc_id": (str(empty.doc_id) if empty.doc_id is not None else None),
                    "normalizer_version": empty.normalizer_version,
                    "chunker_version": empty.chunker_version,
                },
            ),
        )
    )
    outcomes.append(
        enqueue_on(
            connection=connection,
            work=EnqueueWork(
                deployment_id=empty.deployment_id,
                target_kind=ProcessingTarget.DOCUMENT_VERSION,
                target_id=empty.version_id,
                stage=PipelineStage.EMBED_CLAIM,
                component_version=P1_EMBED_CLAIMS_VERSION,
                content_hash=empty.content_hash,
                lane=empty.lane,
                payload={
                    "version_id": str(empty.version_id),
                    "representation_id": str(empty.representation_id),
                },
            ),
        )
    )
    return tuple(outcomes)


def _extract_barrier_ready(
    *,
    connection: Connection,
    deployment_id: UUID,
    representation_id: UUID,
    chunker_version: str,
    extractor_version: str,
) -> bool:
    """True when every chunk of this grid has succeeded extract work + output."""
    expected = connection.execute(
        _BARRIER_EXPECTED_CHUNKS,
        {"representation_id": representation_id, "chunker_version": chunker_version},
    ).scalar_one()
    if int(expected) == 0:
        return True
    ready = connection.execute(
        _BARRIER_READY_CHUNKS,
        {
            "deployment_id": deployment_id,
            "representation_id": representation_id,
            "chunker_version": chunker_version,
            "extractor_version": extractor_version,
            "stage": PipelineStage.GROUND_CLAIMS.value,
        },
    ).scalar_one()
    return int(ready) == int(expected)


def _enqueue_claim_normalize_fanout(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_id: UUID,
    representation_id: UUID,
    chunker_version: str,
    extractor_version: str,
    normalize_component_version: str,
    content_hash: str,
    lane: ProcessingLane | None,
) -> list[EnqueueOutcome]:
    """D88: insert every claim normalize row for this representation (idempotent).

    The expected set is pinned to the extract generation in force when the
    extract barrier fired (design §5.1) so a later extractor re-run cannot
    enlarge an already-materialized barrier.
    """
    from rememberstack.model import ProcessingTarget

    # OBS_FLUSH_VERSION generation is resolved via active_flush_version.

    rows = (
        connection.execute(
            _SELECT_CLAIMS_FOR_NORMALIZE_FANOUT,
            {
                "deployment_id": deployment_id,
                "version_id": version_id,
                "representation_id": representation_id,
                "chunker_version": chunker_version,
                "extractor_version": extractor_version,
            },
        )
        .mappings()
        .all()
    )
    if not rows:
        # Empty extract: skip claim grain; open empty obs-flush → super + embed.
        adjudication_engine = FactAdjudicationSettings().engine
        return _enqueue_entity_obs_flush_fanout(
            connection=connection,
            deployment_id=deployment_id,
            version_id=version_id,
            representation_id=representation_id,
            chunker_version=chunker_version,
            extractor_version=extractor_version,
            normalize_component_version=normalize_component_version,
            obs_flush_component_version=active_flush_version(adjudication_engine),
            content_hash=content_hash,
            lane=lane,
            doc_id=None,
            reused_projection_versions=[],
        )
    outcomes: list[EnqueueOutcome] = []
    doc_id = rows[0]["doc_id"]
    for row in rows:
        outcomes.append(
            enqueue_on(
                connection=connection,
                work=EnqueueWork(
                    deployment_id=deployment_id,
                    target_kind=ProcessingTarget.CLAIM,
                    target_id=row["claim_id"],
                    stage=PipelineStage.NORMALIZE_RELATIONS,
                    component_version=normalize_component_version,
                    content_hash=content_hash,
                    lane=lane,
                    payload={
                        "version_id": str(version_id),
                        "representation_id": str(representation_id),
                        "claim_id": str(row["claim_id"]),
                        "doc_id": str(row["doc_id"]),
                        "chunker_version": chunker_version,
                        "extractor_version": extractor_version,
                    },
                ),
            )
        )
    # If every claim job already succeeded (replay/migration), fire downstream.
    reused_projection_versions: list[UUID] = []
    if _normalize_claim_barrier_ready(
        connection=connection,
        deployment_id=deployment_id,
        version_id=version_id,
        representation_id=representation_id,
        chunker_version=chunker_version,
        extractor_version=extractor_version,
        normalize_version=normalize_component_version,
    ):
        adjudication_engine = FactAdjudicationSettings().engine
        outcomes.extend(
            _enqueue_entity_obs_flush_fanout(
                connection=connection,
                deployment_id=deployment_id,
                version_id=version_id,
                representation_id=representation_id,
                chunker_version=chunker_version,
                extractor_version=extractor_version,
                normalize_component_version=normalize_component_version,
                obs_flush_component_version=active_flush_version(adjudication_engine),
                content_hash=content_hash,
                lane=lane,
                doc_id=UUID(str(doc_id)),
                reused_projection_versions=reused_projection_versions,
            )
        )
    register_reused_projection_dependencies_on(
        connection=connection,
        deployment_id=deployment_id,
        version_ids=reused_projection_versions,
        normalizer_version=normalize_component_version,
    )
    return outcomes


def _enqueue_entity_obs_flush_fanout(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_id: UUID,
    representation_id: UUID,
    chunker_version: str,
    extractor_version: str,
    normalize_component_version: str,
    obs_flush_component_version: str,
    content_hash: str,
    lane: ProcessingLane | None,
    doc_id: UUID | None,
    reused_projection_versions: list[UUID],
) -> list[EnqueueOutcome]:
    """D90: materialize entity units + processing rows, or empty super+embed."""
    from rememberstack.model import ProcessingTarget
    from rememberstack.spine.supersession import ADJUDICATOR_VERSION
    from rememberstack.workers.p1 import P1_EMBED_CLAIMS_VERSION

    # Refuse if legacy version-serial flush still active for this version.
    legacy = connection.execute(
        _COUNT_LEGACY_OBS_FLUSH,
        {"deployment_id": deployment_id, "version_id": version_id},
    ).scalar_one()
    if int(legacy) > 0:
        return []

    existing = connection.execute(
        _SELECT_OBS_FLUSH_VERSION_STATE,
        {
            "deployment_id": deployment_id,
            "version_id": version_id,
            "normalizer_version": normalize_component_version,
        },
    ).first()
    if existing is not None:
        return []

    adjudication_engine = FactAdjudicationSettings().engine
    expected_flush = active_flush_version(adjudication_engine)
    active_rel, active_obs = active_adjudicator_versions(adjudication_engine)

    if (
        normalize_component_version != FACT_NORMALIZER_VERSION
        or obs_flush_component_version != expected_flush
    ):
        raise ValueError(
            "obsolete fact application generation cannot open the D118 barrier"
        )
    register_version_applications_on(
        connection=connection,
        parameters={
            "deployment_id": deployment_id,
            "version_id": version_id,
            "representation_id": representation_id,
            "chunker_version": chunker_version,
            "extractor_version": extractor_version,
            "normalizer_version": normalize_component_version,
            "relation_version": active_rel,
            "observation_version": active_obs,
        },
    )

    reused_projection_versions.append(version_id)

    entity_rows = (
        connection.execute(
            _SELECT_STAGING_ENTITIES_FOR_FANOUT,
            {
                "deployment_id": deployment_id,
                "version_id": version_id,
                "normalizer_version": normalize_component_version,
            },
        )
        .mappings()
        .all()
    )
    outcomes: list[EnqueueOutcome] = []
    if not entity_rows:
        connection.execute(
            _UPSERT_OBS_FLUSH_VERSION_STATE,
            {
                "deployment_id": deployment_id,
                "version_id": version_id,
                "normalizer_version": normalize_component_version,
                "representation_id": representation_id,
                "chunker_version": chunker_version,
                "extractor_version": extractor_version,
                "content_hash": content_hash,
                "fanout_status": "empty_complete",
            },
        )
        outcomes.append(
            enqueue_on(
                connection=connection,
                work=EnqueueWork(
                    deployment_id=deployment_id,
                    target_kind=ProcessingTarget.DOCUMENT_VERSION,
                    target_id=version_id,
                    stage=PipelineStage.ADJUDICATE_SUPERSESSION,
                    component_version=ADJUDICATOR_VERSION,
                    content_hash=content_hash,
                    lane=lane,
                    payload={
                        "version_id": str(version_id),
                        "representation_id": str(representation_id),
                        "doc_id": str(doc_id) if doc_id is not None else None,
                        "normalizer_version": normalize_component_version,
                        "chunker_version": chunker_version,
                    },
                ),
            )
        )
        outcomes.append(
            enqueue_on(
                connection=connection,
                work=EnqueueWork(
                    deployment_id=deployment_id,
                    target_kind=ProcessingTarget.DOCUMENT_VERSION,
                    target_id=version_id,
                    stage=PipelineStage.EMBED_CLAIM,
                    component_version=P1_EMBED_CLAIMS_VERSION,
                    content_hash=content_hash,
                    lane=lane,
                    payload={
                        "version_id": str(version_id),
                        "representation_id": str(representation_id),
                    },
                ),
            )
        )
        return outcomes

    connection.execute(
        _UPSERT_OBS_FLUSH_VERSION_STATE,
        {
            "deployment_id": deployment_id,
            "version_id": version_id,
            "normalizer_version": normalize_component_version,
            "representation_id": representation_id,
            "chunker_version": chunker_version,
            "extractor_version": extractor_version,
            "content_hash": content_hash,
            "fanout_status": "materialized",
        },
    )
    for row in entity_rows:
        unit_id = uuid4()
        connection.execute(
            _INSERT_OBS_FLUSH_UNIT,
            {
                "unit_id": unit_id,
                "deployment_id": deployment_id,
                "version_id": version_id,
                "representation_id": representation_id,
                "normalizer_version": normalize_component_version,
                "chunker_version": chunker_version,
                "extractor_version": extractor_version,
                "subject_entity_id": row["subject_entity_id"],
                "doc_id": row["doc_id"],
                "content_hash": content_hash,
                "min_asserted_at": row["min_asserted_at"],
            },
        )
        resolved_unit_id = connection.execute(
            _SELECT_OBS_FLUSH_UNIT_ID,
            {
                "deployment_id": deployment_id,
                "version_id": version_id,
                "normalizer_version": normalize_component_version,
                "subject_entity_id": row["subject_entity_id"],
            },
        ).scalar_one()
        outcomes.append(
            enqueue_on(
                connection=connection,
                work=EnqueueWork(
                    deployment_id=deployment_id,
                    target_kind=ProcessingTarget.ENTITY,
                    target_id=resolved_unit_id,
                    stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
                    component_version=obs_flush_component_version,
                    content_hash=content_hash,
                    lane=lane,
                    payload={
                        "unit_id": str(resolved_unit_id),
                        "version_id": str(version_id),
                        "representation_id": str(representation_id),
                        "subject_entity_id": str(row["subject_entity_id"]),
                        "normalizer_version": normalize_component_version,
                        "chunker_version": chunker_version,
                        "extractor_version": extractor_version,
                    },
                ),
            )
        )
    return outcomes


def _recover_claim_normalization_on(
    *, connection: Connection, processing_id: UUID, allow_running: bool
) -> RowMapping | None:
    """Let another admitted occurrence resume a claim after its old quote ends."""
    candidate = (
        connection.execute(
            _NORMALIZATION_RECOVERY_SOURCE,
            {"processing_id": processing_id, "allow_running": allow_running},
        )
        .mappings()
        .one_or_none()
    )
    if candidate is None:
        return None

    from rememberstack.spine.managed_metering import persist_managed_terminal_on

    persist_managed_terminal_on(
        connection=connection,
        measurement_id=candidate["old_measurement_id"],
        version_id=str(candidate["old_version_id"]),
        outcome="failed",
        completed_at=candidate["checked_at"],
        reason_code="pipeline_terminal_failure",
    )
    return (
        connection.execute(
            _RECOVER_CLAIM_NORMALIZATION, {"processing_id": processing_id, **candidate}
        )
        .mappings()
        .one()
    )


def recover_shared_normalizations(*, engine: Engine, limit: int) -> None:
    """Revisit terminal shared attempts after their original authority ends."""
    with engine.connect() as connection:
        processing_ids = (
            connection.execute(_DUE_SHARED_NORMALIZATIONS, {"limit": limit})
            .scalars()
            .all()
        )
    for processing_id in processing_ids:
        with engine.begin() as connection:
            released = _recover_claim_normalization_on(
                connection=connection, processing_id=processing_id, allow_running=False
            )
            if released is not None:
                _announce_released_on(
                    connection=connection,
                    row=released,
                    stage=PipelineStage.NORMALIZE_RELATIONS,
                )


_NORMALIZATION_RECOVERY_JOINS = """
    FROM processing_state work
    JOIN managed_ingest_measurements old ON old.deployment_id=work.deployment_id
      AND old.version_id=CAST(work.payload->>'version_id' AS uuid)
      AND old.provider_cost_tariffs IS NOT NULL
      AND (
        old.provider_cost_closed_at IS NOT NULL OR EXISTS (
          SELECT 1 FROM managed_ingest_outcomes terminal WHERE terminal.measurement_id=old.measurement_id
        ) OR CAST(old.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz)
            <= clock_timestamp()
      )
    JOIN LATERAL (
        SELECT version.version_id, chunk.representation_id, chunk.chunker_version,
               version.content_hash
        FROM chunk_claims occurrence
        JOIN chunks chunk ON chunk.deployment_id=occurrence.deployment_id
          AND chunk.chunk_id=occurrence.chunk_id
        JOIN document_versions version ON version.deployment_id=chunk.deployment_id
          AND version.version_id=chunk.version_id
        JOIN documents lineage ON lineage.deployment_id=version.deployment_id AND lineage.doc_id=version.doc_id
        JOIN managed_ingest_measurements measurement ON measurement.deployment_id=version.deployment_id
          AND measurement.version_id=version.version_id
        WHERE occurrence.deployment_id=work.deployment_id AND occurrence.claim_id=work.target_id
          AND version.version_id<>old.version_id
          AND chunk.representation_id=version.current_representation_id
          AND version.status NOT IN ('failed','deleted')
          AND version.deleted_at IS NULL AND lineage.deleted_at IS NULL
          AND measurement.delivery_state='accepted' AND measurement.provider_cost_tariffs IS NOT NULL
          AND measurement.provider_cost_closed_at IS NULL
          AND measurement.processing_profile_id NOT LIKE ALL(ARRAY['%-claims-v1','%-sources-v1'])
          AND NOT EXISTS (
              SELECT 1 FROM processing_layer_gaps gap
              WHERE gap.deployment_id=version.deployment_id AND gap.version_id=version.version_id
                AND gap.layer='facts' AND gap.entered_at IS NULL
          )
          AND CAST(measurement.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz)
              > clock_timestamp()
          AND NOT EXISTS (
              SELECT 1 FROM managed_ingest_outcomes outcome
              WHERE outcome.measurement_id=measurement.measurement_id
          )
        ORDER BY version.ingested_at DESC, version.version_id, chunk.chunk_id
        LIMIT 1
    ) next ON true
"""
_DUE_SHARED_NORMALIZATIONS = text(f"""
    SELECT work.processing_id
    {_NORMALIZATION_RECOVERY_JOINS}
    WHERE work.target_kind='claim' AND work.stage='normalize_relations'
      AND work.status='dead_letter'
    ORDER BY work.finished_at, work.processing_id
    LIMIT :limit
""")
_NORMALIZATION_RECOVERY_SOURCE = text(f"""
    SELECT old.measurement_id AS old_measurement_id, old.version_id AS old_version_id,
           next.version_id, next.representation_id, next.chunker_version,
           next.content_hash, clock_timestamp() AS checked_at
    {_NORMALIZATION_RECOVERY_JOINS}
    WHERE work.processing_id=:processing_id AND work.target_kind='claim'
      AND work.stage='normalize_relations'
      AND (work.status='dead_letter' OR (:allow_running AND work.status='running'))
    FOR UPDATE OF work
""")

_RECOVER_CLAIM_NORMALIZATION = text("""
    UPDATE processing_state SET status='pending', finished_at=NULL, lease_until=NULL,
        defer_reason=NULL, not_before=clock_timestamp(), content_hash=:content_hash,
        max_attempts=GREATEST(max_attempts, attempts+1),
        payload=payload || jsonb_build_object(
            'version_id', CAST(:version_id AS uuid),
            'representation_id', CAST(:representation_id AS uuid),
            'chunker_version', CAST(:chunker_version AS text)
        )
    WHERE processing_id=:processing_id
    RETURNING processing_id, deployment_id, lane::text AS lane, not_before
""")


def _retire_terminal_managed_flush_on(
    *, connection: Connection, failed_work: RowMapping
) -> None:
    """Remove only the ended funded membership and revisit the historical unit."""
    membership = (
        connection.execute(
            _LOCK_TERMINAL_MANAGED_MEMBERSHIP,
            {key: failed_work[key] for key in ("deployment_id", "target_id")},
        )
        .mappings()
        .all()
    )
    if not membership:
        return
    retire_managed_application_memberships_on(
        connection=connection,
        deployment_id=failed_work["deployment_id"],
        version_id=membership[0]["version_id"],
        application_ids=[row["application_id"] for row in membership],
        component_version=failed_work["component_version"],
    )


def retire_managed_application_memberships_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_id: UUID,
    application_ids: list[UUID],
    component_version: str,
) -> None:
    """Retire ended memberships and durably recheck affected historical units."""
    parameters = {
        "deployment_id": deployment_id,
        "version_id": version_id,
        "application_ids": application_ids,
        "component_version": component_version,
    }
    historical = (
        connection.execute(_LOCK_HISTORICAL_FLUSH_UNITS, parameters).scalars().all()
    )
    connection.execute(_RETIRE_EXPIRED_STAGING, parameters)
    if historical:
        released = (
            connection.execute(
                _RECHECK_HISTORICAL_FLUSH, {"processing_ids": list(historical)}
            )
            .mappings()
            .all()
        )
        for row in released:
            if row["status"] == "pending":
                _announce_released_on(
                    connection=connection,
                    row=row,
                    stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
                )


_LOCK_TERMINAL_MANAGED_MEMBERSHIP = text("""
    SELECT staged.version_id, app.application_id
    FROM obs_flush_entity_units unit
    JOIN normalize_observation_staging staged
      USING (deployment_id,version_id,subject_entity_id,normalizer_version)
    JOIN fact_applications app USING (deployment_id,application_id)
    JOIN managed_ingest_measurements measurement USING (deployment_id,version_id)
    WHERE unit.deployment_id=:deployment_id AND unit.unit_id=:target_id
      AND app.applied_at IS NULL AND measurement.provider_cost_tariffs IS NOT NULL
    ORDER BY app.application_id FOR UPDATE OF app
""")
_LOCK_HISTORICAL_FLUSH_UNITS = text("""
    SELECT work.processing_id
    FROM processing_state work
    WHERE work.deployment_id=:deployment_id
      AND work.stage='adjudicate_observations' AND work.target_kind='entity'
      AND work.component_version=:component_version AND work.status IN ('running','succeeded')
      AND work.target_id IN (
        SELECT unit.unit_id
        FROM normalize_observation_staging staged
        JOIN obs_flush_entity_units unit
          USING (deployment_id,version_id,subject_entity_id,normalizer_version)
        JOIN obs_flush_version_state state USING (deployment_id,version_id,normalizer_version)
        JOIN managed_ingest_measurements measurement USING (deployment_id,version_id)
        JOIN document_versions version USING (deployment_id,version_id)
        WHERE staged.deployment_id=:deployment_id AND staged.version_id<>:version_id
          AND staged.application_id=ANY(:application_ids)
          AND state.fanout_status='materialized' AND version.status NOT IN ('failed','deleted')
          AND measurement.provider_cost_tariffs IS NULL AND measurement.delivery_state='accepted'
      )
    ORDER BY work.processing_id FOR UPDATE
""")
_RETIRE_EXPIRED_STAGING = text("""
    DELETE FROM normalize_observation_staging
    WHERE deployment_id=:deployment_id AND version_id=:version_id
      AND application_id=ANY(:application_ids)
""")
_RECHECK_HISTORICAL_FLUSH = text("""
    UPDATE processing_state SET
        status=CASE WHEN status='succeeded' THEN 'pending'::processing_status ELSE status END,
        payload=CASE WHEN status='running' THEN
            jsonb_set(COALESCE(NULLIF(payload, 'null'::jsonb), '{}'::jsonb),
                      '{shared_application_recheck}', 'true'::jsonb)
            ELSE payload END,
        finished_at=NULL, not_before=clock_timestamp(), max_attempts=GREATEST(max_attempts, attempts+1)
    WHERE processing_id=ANY(:processing_ids)
    RETURNING processing_id, deployment_id, lane::text AS lane, status::text AS status
""")
_REQUEUE_MARKED_HISTORICAL_FLUSH = text("""
    UPDATE processing_state SET status='pending', finished_at=NULL, not_before=clock_timestamp(),
        payload=payload-'shared_application_recheck'
    WHERE processing_id=:processing_id AND payload->>'shared_application_recheck'='true'
    RETURNING processing_id, deployment_id, lane::text AS lane
""")


_RELATED_MANAGED_FLUSH_BARRIERS = text("""
    SELECT DISTINCT ON (state.version_id) state.version_id, state.representation_id,
           state.chunker_version, state.extractor_version, state.content_hash,
           version.doc_id, work.lane::text AS lane
    FROM managed_ingest_measurements current
    JOIN managed_provider_projection_sources own USING (measurement_id)
    JOIN managed_provider_projection_sources related USING (application_id)
    JOIN managed_ingest_measurements legacy ON legacy.measurement_id=related.measurement_id
    JOIN obs_flush_version_state state
      ON state.deployment_id=legacy.deployment_id AND state.version_id=legacy.version_id
    JOIN document_versions version
      ON version.deployment_id=state.deployment_id AND version.version_id=state.version_id
    JOIN obs_flush_entity_units unit ON unit.deployment_id=state.deployment_id
      AND unit.version_id=state.version_id AND unit.normalizer_version=state.normalizer_version
    JOIN processing_state work ON work.deployment_id=state.deployment_id
      AND work.target_kind='entity' AND work.target_id=unit.unit_id
      AND work.stage='adjudicate_observations' AND work.component_version=:component_version
    WHERE current.deployment_id=:deployment_id AND current.version_id=:version_id
      AND current.provider_cost_tariffs IS NOT NULL AND legacy.provider_cost_tariffs IS NULL
      AND state.normalizer_version=:normalizer_version AND state.fanout_status='materialized'
    ORDER BY state.version_id, work.processing_id
""")


def _entity_obs_flush_barrier_ready(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_id: UUID,
    normalizer_version: str,
    obs_flush_version: str,
) -> bool:
    """True when every membership unit has a succeeded entity flush row."""
    expected = connection.execute(
        _COUNT_OBS_FLUSH_UNITS,
        {
            "deployment_id": deployment_id,
            "version_id": version_id,
            "normalizer_version": normalizer_version,
        },
    ).scalar_one()
    if int(expected) == 0:
        return False
    ready = connection.execute(
        _COUNT_OBS_FLUSH_UNITS_SUCCEEDED,
        {
            "deployment_id": deployment_id,
            "version_id": version_id,
            "normalizer_version": normalizer_version,
            "obs_flush_version": obs_flush_version,
        },
    ).scalar_one()
    adjudication_engine = FactAdjudicationSettings().engine
    expected_flush = active_flush_version(adjudication_engine)
    active_rel, active_obs = active_adjudicator_versions(adjudication_engine)

    if (
        int(ready) != int(expected)
        or normalizer_version != FACT_NORMALIZER_VERSION
        or obs_flush_version != expected_flush
    ):
        return False
    state = (
        connection.execute(
            text("""SELECT representation_id,chunker_version,extractor_version
        FROM obs_flush_version_state WHERE deployment_id=:deployment_id AND version_id=:version_id
          AND normalizer_version=:normalizer_version"""),
            {
                "deployment_id": deployment_id,
                "version_id": version_id,
                "normalizer_version": normalizer_version,
            },
        )
        .mappings()
        .one()
    )
    return version_applications_ready_on(
        connection=connection,
        parameters={
            "deployment_id": deployment_id,
            "version_id": version_id,
            "normalizer_version": normalizer_version,
            "representation_id": state["representation_id"],
            "chunker_version": state["chunker_version"],
            "extractor_version": state["extractor_version"],
            "relation_version": active_rel,
            "observation_version": active_obs,
        },
    )


def _normalize_claim_barrier_ready(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_id: UUID,
    representation_id: UUID,
    chunker_version: str,
    extractor_version: str,
    normalize_version: str,
) -> bool:
    """True when every expected claim has a succeeded claim-grain normalize row."""
    expected = connection.execute(
        _BARRIER_EXPECTED_CLAIMS,
        {
            "deployment_id": deployment_id,
            "version_id": version_id,
            "representation_id": representation_id,
            "chunker_version": chunker_version,
            "extractor_version": extractor_version,
        },
    ).scalar_one()
    if int(expected) == 0:
        return True
    ready = connection.execute(
        _BARRIER_READY_CLAIMS,
        {
            "deployment_id": deployment_id,
            "version_id": version_id,
            "representation_id": representation_id,
            "chunker_version": chunker_version,
            "extractor_version": extractor_version,
            "normalize_version": normalize_version,
            "stage": PipelineStage.NORMALIZE_RELATIONS.value,
        },
    ).scalar_one()
    return int(ready) == int(expected)


def _budget_window_spend(
    *, connection: Connection, budget: CostBudget
) -> _BudgetWindowSpend:
    """Read one aligned window and its deduplicated cost using the database clock."""
    row = (
        connection.execute(
            _BUDGET_WINDOW_SPEND,
            {
                "deployment_id": budget.deployment_id,
                "stage": budget.stage,
                "lane": budget.lane,
                "window_seconds": budget.window_seconds,
            },
        )
        .mappings()
        .one()
    )
    return _BudgetWindowSpend(
        started_at=cast(datetime, row["window_started_at"]),
        ends_at=cast(datetime, row["window_ends_at"]),
        spent_usd=_decimal(row["spent_usd"]),
    )


def _decimal(value: object) -> Decimal:
    """Normalize a PostgreSQL numeric aggregate without introducing float rounding."""
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _require_valid_lane(*, stage: PipelineStage, lane: ProcessingLane | None) -> None:
    """Reject a lane value that is illegal for the stage's route (D67 pairing)."""
    if not lane_is_valid(stage=stage, lane=None if lane is None else lane.value):
        raise LaneRouteError(
            f"stage {stage} does not accept lane {lane!r}: plane-E stages require "
            "steady or backfill; scheduled K/P stages must be unlaned"
        )


def enqueue_on(*, connection: Connection, work: EnqueueWork) -> EnqueueOutcome:
    """Run the idempotent insert (+ steady-promotion rule) on an open transaction.

    Public for spine services whose own row writes must commit atomically with
    the work they chain (e.g. document ingest enqueueing convert): the caller
    owns the transaction; the initial-wake trigger fires on its commit.
    """
    _require_valid_lane(stage=work.stage, lane=work.lane)
    inserted = (
        connection.execute(
            _INSERT_WORK,
            {
                "processing_id": uuid4(),
                "deployment_id": work.deployment_id,
                "target_kind": work.target_kind,
                "target_id": work.target_id,
                "stage": work.stage,
                "component_version": work.component_version,
                "content_hash": work.content_hash,
                "lane": work.lane,
                "payload": work.payload,
                "not_before": work.not_before,
                "defer_reason": work.defer_reason,
                "max_attempts": work.max_attempts,
            },
        )
        .mappings()
        .first()
    )
    if inserted is not None:
        record_new_work(
            work=NewWork(
                processing_id=inserted["processing_id"],
                route=QueueRoute(
                    deployment_id=work.deployment_id, stage=work.stage, lane=work.lane
                ),
                not_before=work.not_before,
            )
        )
        return EnqueueOutcome(
            processing_id=inserted["processing_id"],
            created=True,
            promoted_to_steady=False,
        )
    existing = (
        connection.execute(
            _SELECT_EXISTING,
            {
                "deployment_id": work.deployment_id,
                "target_kind": work.target_kind,
                "target_id": work.target_id,
                "stage": work.stage,
                "component_version": work.component_version,
            },
        )
        .mappings()
        .one()
    )
    if (
        work.stage is PipelineStage.NORMALIZE_RELATIONS
        and existing["status"] == "dead_letter"
    ):
        recovered = _recover_claim_normalization_on(
            connection=connection,
            processing_id=existing["processing_id"],
            allow_running=False,
        )
        if recovered is not None:
            _announce_released_on(
                connection=connection,
                row=recovered,
                stage=PipelineStage.NORMALIZE_RELATIONS,
            )
    promoted = False
    if (
        work.lane is ProcessingLane.STEADY
        and existing["lane"] == ProcessingLane.BACKFILL.value
        and existing["status"] in ("pending", "failed")
    ):
        promoted = (
            connection.execute(
                _PROMOTE_TO_STEADY, {"processing_id": existing["processing_id"]}
            ).rowcount
            == 1
        )
        if promoted:
            # Promotion re-routes live work: wake steady listeners on commit
            # (a backfill row parked under the backfill budget also became due).
            connection.execute(_WAKE, {"processing_id": str(existing["processing_id"])})
            record_new_work(
                work=NewWork(
                    processing_id=existing["processing_id"],
                    route=QueueRoute(
                        deployment_id=work.deployment_id,
                        stage=work.stage,
                        lane=ProcessingLane.STEADY,
                    ),
                    not_before=None,
                )
            )
    return EnqueueOutcome(
        processing_id=existing["processing_id"],
        created=False,
        promoted_to_steady=promoted,
    )


def release_admission_on(
    *, connection: Connection, deployment_id: UUID, version_id: UUID
) -> int:
    """Release a version's convert work parked for the meter's approval.

    Runs in the caller's transaction, which records the approval; the wake and
    the announcement take effect when it commits. Returns the rows released.
    """
    released = (
        connection.execute(
            _RELEASE_ADMISSION,
            {"deployment_id": deployment_id, "version_id": version_id},
        )
        .mappings()
        .all()
    )
    for row in released:
        _announce_released_on(connection=connection, row=row)
    return len(released)


def _announce_released_on(
    *,
    connection: Connection,
    row: RowMapping,
    stage: PipelineStage = PipelineStage.CONVERT,
) -> None:
    """Wake listeners and record a released row for push delivery."""
    connection.execute(_WAKE, {"processing_id": str(row["processing_id"])})
    record_new_work(
        work=NewWork(
            processing_id=row["processing_id"],
            route=QueueRoute(
                deployment_id=row["deployment_id"],
                stage=stage,
                lane=(None if row["lane"] is None else ProcessingLane(row["lane"])),
            ),
            not_before=None,
        )
    )


def _claimed_work(*, row: RowMapping) -> ClaimedWork:
    """Build the typed claimed-work record from a returned ledger row."""
    return ClaimedWork(
        processing_id=row["processing_id"],
        deployment_id=row["deployment_id"],
        target_kind=row["target_kind"],
        target_id=row["target_id"],
        stage=row["stage"],
        component_version=row["component_version"],
        content_hash=row["content_hash"],
        lane=None if row["lane"] is None else ProcessingLane(row["lane"]),
        attempt=int(row["attempts"]),
        payload=row["payload"],
    )


_INSERT_WORK = text(
    """
    INSERT INTO processing_state (
        processing_id, deployment_id, target_kind, target_id, stage,
        component_version, content_hash, lane, payload, not_before, defer_reason,
        max_attempts
    ) VALUES (
        :processing_id, :deployment_id, :target_kind, :target_id, :stage,
        :component_version, :content_hash, :lane,
        :payload, COALESCE(:not_before, now()), :defer_reason,
        COALESCE(CAST(:max_attempts AS smallint), 3)
    )
    ON CONFLICT (deployment_id, target_kind, target_id, stage, component_version)
    DO NOTHING
    RETURNING processing_id
    """
).bindparams(bindparam("payload", type_=JSON))

_SELECT_EXISTING = text(
    """
    SELECT processing_id, lane, status
    FROM processing_state
    WHERE deployment_id = :deployment_id
      AND target_kind = :target_kind
      AND target_id = :target_id
      AND stage = :stage
      AND component_version = :component_version
    """
)

_PROMOTE_TO_STEADY = text(
    """
    UPDATE processing_state
    SET lane = 'steady',
        defer_reason = CASE WHEN defer_reason = 'budget' THEN NULL
                            ELSE defer_reason END,
        not_before = CASE WHEN defer_reason = 'budget' THEN now()
                          ELSE not_before END
    WHERE processing_id = :processing_id
      AND lane = 'backfill'
      AND status IN ('pending', 'failed')
    """
)

_PARK_NO_ROUTE = text(
    """
    WITH stored AS (
        SELECT c.mime
        FROM processing_state p
        JOIN document_versions v
          ON v.deployment_id = p.deployment_id AND v.version_id = p.target_id
        JOIN content_objects c
          ON c.deployment_id = v.deployment_id AND c.content_hash = v.content_hash
        WHERE p.processing_id = :processing_id
        FOR SHARE OF c
    )
    UPDATE processing_state
    SET status = 'pending',
        defer_reason = CASE
            WHEN (SELECT mime FROM stored) IS DISTINCT FROM :mime THEN NULL
            ELSE 'no_route'::processing_defer_reason
        END,
        attempts = attempts - 1, started_at = NULL, not_before = now()
    WHERE processing_id = :processing_id AND status = 'running'
      AND stage = 'convert' AND attempts = :attempt AND attempts > 0
    RETURNING defer_reason::text
    """
)

_PARK_ADMISSION = text(
    """
    WITH measured AS (
        SELECT m.accepted_at
        FROM processing_state p
        JOIN managed_ingest_measurements m
          ON m.deployment_id = p.deployment_id AND m.version_id = p.target_id
        WHERE p.processing_id = :processing_id
        FOR SHARE OF m
    )
    UPDATE processing_state
    SET status = 'pending',
        defer_reason = CASE
            WHEN EXISTS (SELECT 1 FROM measured WHERE accepted_at IS NOT NULL)
            THEN NULL
            ELSE 'admission'::processing_defer_reason
        END,
        attempts = attempts - 1, started_at = NULL, not_before = now()
    WHERE processing_id = :processing_id AND status = 'running'
      AND stage = 'convert' AND attempts = :attempt AND attempts > 0
    RETURNING processing_id, deployment_id, lane::text AS lane,
              defer_reason::text AS defer_reason
    """
)

_RELEASE_ADMISSION = text(
    """
    UPDATE processing_state
    SET defer_reason = NULL, not_before = now()
    WHERE deployment_id = :deployment_id
      AND target_kind = 'document_version' AND target_id = :version_id
      AND stage = 'convert' AND status = 'pending'
      AND defer_reason::text = 'admission'
    RETURNING processing_id, deployment_id, lane::text AS lane
    """
)

_RESUME_NO_ROUTE = text(
    """
    UPDATE processing_state p
    SET defer_reason = NULL, not_before = now()
    FROM document_versions v, content_objects c, documents d
    WHERE p.deployment_id = :deployment_id
      AND p.status = 'pending' AND p.stage = 'convert'
      AND p.target_kind = 'document_version'
      AND p.defer_reason::text = 'no_route'
      AND v.deployment_id = p.deployment_id AND v.version_id = p.target_id
      AND d.deployment_id = v.deployment_id AND d.doc_id = v.doc_id
      AND d.deleted_at IS NULL AND v.deleted_at IS NULL
      AND c.deployment_id = v.deployment_id AND c.content_hash = v.content_hash
      AND c.purged_at IS NULL
      AND c.mime = ANY(CAST(:routable_mimes AS text[]))
    RETURNING p.processing_id
    """
)

FORGOTTEN_WORK: Final = """EXISTS (
        SELECT 1 FROM forgets forgotten
        WHERE forgotten.deployment_id = {work}.deployment_id
          AND (
            ({work}.target_kind = 'document' AND forgotten.doc_id = {work}.target_id)
            OR ({work}.target_kind = 'document_version'
                AND {work}.target_id = ANY(forgotten.version_ids))
            OR ({work}.target_kind = 'document_section' AND forgotten.doc_id = (
                SELECT s.doc_id FROM document_sections s
                WHERE s.section_id = {work}.target_id))
            OR ({work}.target_kind = 'chunk' AND forgotten.doc_id = (
                SELECT c.doc_id FROM chunks c
                WHERE c.deployment_id = {work}.deployment_id
                  AND c.chunk_id = {work}.target_id LIMIT 1))
            OR ({work}.target_kind = 'claim' AND forgotten.doc_id = (
                SELECT c.doc_id FROM claims c WHERE c.claim_id = {work}.target_id))
            OR ({work}.target_kind = 'fact_application' AND forgotten.doc_id = (
                SELECT c.doc_id FROM fact_applications a
                JOIN claims c ON c.claim_id = a.claim_id
                WHERE a.deployment_id = {work}.deployment_id
                  AND a.application_id = {work}.target_id))
            OR {work}.payload ->> 'doc_id' = CAST(forgotten.doc_id AS text)
            OR {work}.payload ->> 'version_id'
               = ANY(CAST(forgotten.version_ids AS text[]))
          )
    )"""
"""Whether a work row belongs to a forgotten document (D159 §3.2).

A SQL predicate over the work row named ``{work}``. The hide's tombstone is
what revokes the document's work: claiming and lease renewal refuse a row this
matches, and the forget's sweep marks it ``skipped``."""


# The claimable-now predicate shared by the claims and the due-route probe.
_CLAIMABLE = (
    """
      status IN ('pending', 'failed')
      AND not_before <= now()
      AND attempts < max_attempts
      -- D117: no_route work is parked on a CONFIGURATION fact, not a clock.
      -- There is no instant at which it becomes ready, so it is excluded by
      -- its reason rather than by a sentinel timestamp; registering the
      -- converter and resuming is what releases it.
      -- A metered conversion waiting for the control plane's holds is
      -- likewise parked on a fact, the approval, which releases it.
      AND (defer_reason IS NULL
           OR defer_reason::text NOT IN ('no_route', 'admission'))
      -- D159: work of a forgotten (hidden) document is never claimed; the
      -- forget's sweep marks it skipped.
      AND NOT """
    + FORGOTTEN_WORK.format(work="processing_state")
    + """
"""
)

_CLAIM_DUE_ON_ROUTE = f"""
    deployment_id = :deployment_id
      AND stage = :stage
      AND lane IS NOT DISTINCT FROM :lane
      AND {_CLAIMABLE}
"""

_CLAIM_SELECT = text(
    f"""
    SELECT processing_id
    FROM processing_state
    WHERE {_CLAIM_DUE_ON_ROUTE}
    ORDER BY not_before, enqueued_at, processing_id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
    """
)

_CLAIM_SELECT_NAMED = text(
    f"""
    SELECT processing_id
    FROM processing_state
    WHERE processing_id = :processing_id
      AND {_CLAIM_DUE_ON_ROUTE}
    FOR UPDATE SKIP LOCKED
    """
)

_DUE_ROUTES = text(
    f"""
    SELECT r.ordinal
    FROM unnest(
        CAST(:stages AS pipeline_stage[]), CAST(:lanes AS processing_lane[])
    ) WITH ORDINALITY AS r(stage, lane, ordinal)
    WHERE EXISTS (
        SELECT 1
        FROM processing_state
        WHERE deployment_id = :deployment_id
          AND stage = r.stage
          AND lane IS NOT DISTINCT FROM r.lane
          AND {_CLAIMABLE}
    )
    """
)

_SELECT_ROUTE = text(
    """
    SELECT deployment_id, stage, lane
    FROM processing_state
    WHERE processing_id = :processing_id
    """
)

_CLAIM_START = text(
    """
    UPDATE processing_state
    SET status = 'running',
        defer_reason = NULL,
        attempts = attempts + 1,
        started_at = now(),
        lease_until = now() + make_interval(secs => :lease_s)
    WHERE processing_id = :processing_id
    RETURNING processing_id, deployment_id, target_kind, target_id, stage,
              component_version, content_hash, lane, attempts, payload
    """
)

_SELECT_TARGET_ID = text(
    """
    SELECT target_id FROM processing_state WHERE processing_id = :processing_id
    """
)

_VERSIONS_WITH_CLAIM_OCCURRENCE = text(
    """
    SELECT DISTINCT c.deployment_id, c.version_id, c.representation_id,
           c.chunker_version, cl.doc_id
    FROM chunk_claims cc
    JOIN chunks c ON c.chunk_id = cc.chunk_id
    JOIN claims cl ON cl.claim_id = cc.claim_id
    WHERE cc.claim_id = :claim_id
      AND c.deployment_id = :deployment_id
      AND cl.extractor_version = :extractor_version
    """
)

_SELECT_COMPLETING_ROW = text(
    """
    SELECT deployment_id, target_kind::text AS target_kind, target_id,
           stage::text AS stage, component_version
    FROM processing_state
    WHERE processing_id = :processing_id
    """
)

_COMPLETE = text(
    """
    UPDATE processing_state
    SET status = 'succeeded', finished_at = now()
    WHERE processing_id = :processing_id AND status = 'running'
      AND attempts = :attempt
    """
)

_RENEW_LEASE = text(
    """
    UPDATE processing_state
    SET lease_until = now() + make_interval(secs => :lease_s)
    WHERE processing_id = :processing_id AND status = 'running'
      AND attempts = :attempt
      AND NOT """
    + FORGOTTEN_WORK.format(work="processing_state")
)

_REAP_EXPIRED_LEASES = text(
    """
    WITH expired AS (
        SELECT processing_id
        FROM processing_state
        WHERE deployment_id = :deployment_id
          AND (
              CAST(:stages AS pipeline_stage[]) IS NULL
              OR stage = ANY(CAST(:stages AS pipeline_stage[]))
          )
          AND status = 'running'
          AND lease_until < now()
        FOR UPDATE SKIP LOCKED
    )
    UPDATE processing_state p
    SET status = CASE WHEN p.attempts < p.max_attempts
                      THEN 'pending'::processing_status
                      ELSE 'dead_letter'::processing_status END,
        not_before = CASE WHEN p.attempts < p.max_attempts THEN now()
                          ELSE p.not_before END,
        finished_at = CASE WHEN p.attempts < p.max_attempts THEN NULL
                           ELSE now() END,
        last_error = format(
            'lease expired: attempt %s of %s stopped renewing its claim at %s'
            ' (worker killed or stalled)',
            p.attempts, p.max_attempts, p.lease_until
        )
    FROM expired
    WHERE p.processing_id = expired.processing_id
    RETURNING p.processing_id, p.deployment_id, p.target_kind, p.target_id,
              p.stage, p.component_version, p.content_hash, p.lane, p.attempts,
              p.payload, p.status = 'pending' AS requeued
    """
)

_OBS_FLUSH_DEPLOYMENT = text("""
    SELECT deployment_id FROM processing_state
    WHERE processing_id=:processing_id AND stage='adjudicate_observations' AND target_kind='entity'
""")

_SELECT_FOR_FAIL = text(
    """
    SELECT status, attempts, max_attempts, deployment_id, stage, target_kind,
           target_id, component_version
    FROM processing_state
    WHERE processing_id = :processing_id
    FOR UPDATE
    """
)

_FAIL_RETRY = text(
    """
    UPDATE processing_state
    SET status = 'failed',
        defer_reason = 'retry_backoff',
        not_before = now() + make_interval(secs => :backoff_s),
        last_error = :error
    WHERE processing_id = :processing_id
    RETURNING not_before
    """
)

_FAIL_DEAD_LETTER = text(
    """
    UPDATE processing_state
    SET status = 'dead_letter',
        defer_reason = NULL,
        last_error = :error,
        finished_at = now()
    WHERE processing_id = :processing_id
    """
)

_PARK_BUDGET = text(
    """
    UPDATE processing_state
    SET status = 'pending', defer_reason = 'budget', not_before = :resume_at
    WHERE processing_id = :processing_id AND status IN ('pending', 'failed')
    """
)

_DEFER_FACT_STREAM = text("""
    UPDATE processing_state
    SET status='pending', defer_reason='scheduled',
        not_before=clock_timestamp() + interval '30 seconds', lease_until=NULL,
        max_attempts=LEAST(max_attempts+1, 32767)
    WHERE processing_id=:processing_id AND stage='adjudicate_observations'
      AND target_kind='entity' AND status='running' AND attempts=:attempt
    RETURNING not_before
""")

_SELECT_DEAD_LETTER_FOR_REPLAY = text(
    """
    SELECT status, stage, lane, attempts
    FROM processing_state
    WHERE deployment_id = :deployment_id
      AND processing_id = :processing_id
    FOR UPDATE
    """
)

_REPLAY_DEAD_LETTER = text(
    """
    UPDATE processing_state
    SET status = 'pending',
        lane = :lane,
        defer_reason = CASE
            WHEN :not_before IS NOT NULL AND :not_before > now()
                THEN 'scheduled'::processing_defer_reason
            ELSE NULL
        END,
        not_before = COALESCE(:not_before, now()),
        max_attempts = attempts + :attempt_allowance,
        finished_at = NULL
    WHERE processing_id = :processing_id
      AND status = 'dead_letter'
    RETURNING attempts, max_attempts, not_before
    """
).bindparams(bindparam("not_before", type_=DateTime(timezone=True)))

_BUDGET_WINDOW_SPEND = text(
    """
    WITH bounds AS (
        SELECT
            to_timestamp(
                floor(extract(epoch FROM now()) / :window_seconds)
                * :window_seconds
            ) AS window_started_at,
            to_timestamp(
                (floor(extract(epoch FROM now()) / :window_seconds) + 1)
                * :window_seconds
            ) AS window_ends_at
    )
    SELECT bounds.window_started_at,
           bounds.window_ends_at,
           COALESCE(sum(cost_ledger.cost_usd), 0) AS spent_usd
    FROM bounds
    LEFT JOIN cost_ledger
      ON cost_ledger.deployment_id = :deployment_id
     AND cost_ledger.stage = :stage
     AND cost_ledger.lane IS NOT DISTINCT FROM :lane
     AND cost_ledger.occurred_at >= bounds.window_started_at
     AND cost_ledger.occurred_at < bounds.window_ends_at
    GROUP BY bounds.window_started_at, bounds.window_ends_at
    """
)

_SELECT_FOR_COST = text(
    """
    SELECT deployment_id, status, stage, lane, attempts,
           target_kind, target_id, component_version
    FROM processing_state
    WHERE processing_id = :processing_id
    FOR UPDATE
    """
)

_INSERT_COST = text(
    """
    INSERT INTO cost_ledger (
        cost_id, deployment_id, processing_id, stage, lane, target_kind,
        target_id, component_version, attempt, call_key, model_name, tier,
        tokens_in, tokens_out, cost_usd, latency_ms, outcome, occurred_at
    ) VALUES (
        :cost_id, :deployment_id, :processing_id, :stage, :lane, :target_kind,
        :target_id, :component_version, :attempt, :call_key, :model_name, :tier,
        :tokens_in, :tokens_out, :cost_usd, :latency_ms,
        CAST(:outcome AS surface_cost_outcome), clock_timestamp()
    )
    ON CONFLICT (deployment_id, processing_id, attempt, call_key) DO NOTHING
    """
)

_WAKE = text(
    """
    SELECT pg_notify('queue_wake', :processing_id)
    """
)

_ADVISORY_LOCK_REPRESENTATION = text(
    """
    SELECT pg_advisory_xact_lock(
        hashtextextended('d84-representation:' || CAST(:representation_id AS text), 0)
    )
    """
)

_ADVISORY_LOCK_NORMALIZE_BARRIER = text(
    """
    SELECT pg_advisory_xact_lock(
        hashtextextended(
            'd88-normalize-barrier:' || CAST(:representation_id AS text), 0
        )
    )
    """
)

# D56: occurrence map is chunk_claims; claims.chunk_id is origin only.
_SELECT_CLAIMS_FOR_NORMALIZE_FANOUT = text(
    """
    SELECT cl.claim_id, cl.doc_id
    FROM claims cl
    JOIN chunk_claims cc ON cc.claim_id = cl.claim_id
    JOIN chunks c ON c.chunk_id = cc.chunk_id
    WHERE cl.deployment_id = :deployment_id
      AND c.deployment_id = :deployment_id
      AND c.version_id = :version_id
      AND c.representation_id = :representation_id
      AND c.chunker_version = :chunker_version
      AND cl.extractor_version = :extractor_version
    ORDER BY cl.ingested_at, cl.claim_id
    """
)

_BARRIER_EXPECTED_CLAIMS = text(
    """
    SELECT count(*)::bigint
    FROM claims cl
    JOIN chunk_claims cc ON cc.claim_id = cl.claim_id
    JOIN chunks c ON c.chunk_id = cc.chunk_id
    WHERE cl.deployment_id = :deployment_id
      AND c.deployment_id = :deployment_id
      AND c.version_id = :version_id
      AND c.representation_id = :representation_id
      AND c.chunker_version = :chunker_version
      AND cl.extractor_version = :extractor_version
    """
)

_BARRIER_READY_CLAIMS = text(
    """
    SELECT count(*)::bigint
    FROM claims cl
    JOIN chunk_claims cc ON cc.claim_id = cl.claim_id
    JOIN chunks c ON c.chunk_id = cc.chunk_id
    JOIN processing_state p
      ON p.deployment_id = :deployment_id
     AND p.target_kind = 'claim'
     AND p.target_id = cl.claim_id
     AND p.stage = CAST(:stage AS pipeline_stage)
     AND p.component_version = :normalize_version
     AND p.status = 'succeeded'
    WHERE cl.deployment_id = :deployment_id
      AND c.deployment_id = :deployment_id
      AND c.version_id = :version_id
      AND c.representation_id = :representation_id
      AND c.chunker_version = :chunker_version
      AND cl.extractor_version = :extractor_version
    """
)

_BARRIER_EXPECTED_CHUNKS = text(
    """
    SELECT count(*)::bigint
    FROM chunks
    WHERE representation_id = :representation_id
      AND chunker_version = :chunker_version
    """
)

_BARRIER_READY_CHUNKS = text(
    """
    SELECT count(*)::bigint
    FROM chunks c
    JOIN processing_state p
      ON p.deployment_id = :deployment_id
     AND p.target_kind = 'chunk'
     AND p.target_id = c.chunk_id
     AND p.stage = CAST(:stage AS pipeline_stage)
     AND p.component_version = :extractor_version
     AND p.status = 'succeeded'
    WHERE c.representation_id = :representation_id
      AND c.chunker_version = :chunker_version
      AND c.claimify_input_hash IS NOT NULL
      AND (
            EXISTS (
                SELECT 1 FROM claims cl
                WHERE cl.chunk_id = c.chunk_id
                  AND cl.extractor_version = :extractor_version
            )
            OR EXISTS (
                SELECT 1 FROM claim_extraction_decisions d
                WHERE d.chunk_id = c.chunk_id
                  AND d.extractor_version = :extractor_version
            )
            OR EXISTS (
                SELECT 1 FROM chunk_claims cc
                JOIN claims cl ON cl.claim_id = cc.claim_id
                WHERE cc.chunk_id = c.chunk_id
                  AND cl.extractor_version = :extractor_version
            )
          )
    """
)


_SELECT_STAGING_ENTITIES_FOR_FANOUT = text(
    """
    SELECT s.subject_entity_id,
           (array_agg(s.doc_id ORDER BY s.claim_id))[1] AS doc_id,
           min(c.asserted_at) AS min_asserted_at
    FROM normalize_observation_staging s
    JOIN claims c ON c.claim_id = s.claim_id
    WHERE s.deployment_id = :deployment_id
      AND s.version_id = :version_id
      AND s.normalizer_version = :normalizer_version
    GROUP BY s.subject_entity_id
    ORDER BY s.subject_entity_id
    """
)

_INSERT_OBS_FLUSH_UNIT = text(
    """
    INSERT INTO obs_flush_entity_units (
      unit_id, deployment_id, version_id, representation_id,
      normalizer_version, chunker_version, extractor_version,
      subject_entity_id, doc_id, content_hash, min_asserted_at
    ) VALUES (
      :unit_id, :deployment_id, :version_id, :representation_id,
      :normalizer_version, :chunker_version, :extractor_version,
      :subject_entity_id, :doc_id, :content_hash, :min_asserted_at
    )
    ON CONFLICT (deployment_id, version_id, normalizer_version, subject_entity_id)
    DO NOTHING
    """
)

_SELECT_OBS_FLUSH_UNIT_ID = text(
    """
    SELECT unit_id
    FROM obs_flush_entity_units
    WHERE deployment_id = :deployment_id
      AND version_id = :version_id
      AND normalizer_version = :normalizer_version
      AND subject_entity_id = :subject_entity_id
    """
)

_UPSERT_OBS_FLUSH_VERSION_STATE = text(
    """
    INSERT INTO obs_flush_version_state (
      deployment_id, version_id, normalizer_version, representation_id,
      chunker_version, extractor_version, content_hash, fanout_status,
      completed_at
    ) VALUES (
      :deployment_id, :version_id, :normalizer_version, :representation_id,
      :chunker_version, :extractor_version, :content_hash, :fanout_status,
      CASE WHEN :fanout_status IN ('empty_complete', 'barrier_complete')
           THEN now() ELSE NULL END
    )
    ON CONFLICT (deployment_id, version_id, normalizer_version) DO UPDATE
    SET fanout_status = EXCLUDED.fanout_status,
        completed_at = EXCLUDED.completed_at,
        representation_id = EXCLUDED.representation_id,
        chunker_version = EXCLUDED.chunker_version,
        extractor_version = EXCLUDED.extractor_version,
        content_hash = EXCLUDED.content_hash
    """
)

_SELECT_OBS_FLUSH_VERSION_STATE = text(
    """
    SELECT fanout_status
    FROM obs_flush_version_state
    WHERE deployment_id = :deployment_id
      AND version_id = :version_id
      AND normalizer_version = :normalizer_version
    """
)

_COUNT_LEGACY_OBS_FLUSH = text(
    """
    SELECT count(*)::bigint
    FROM processing_state
    WHERE deployment_id = :deployment_id
      AND target_kind = 'document_version'
      AND target_id = :version_id
      AND stage = 'adjudicate_observations'
      AND component_version NOT LIKE '%entity-fanout%'
      AND status IN ('pending', 'running', 'failed')
    """
)

_COUNT_OBS_FLUSH_UNITS = text(
    """
    SELECT count(*)::bigint
    FROM obs_flush_entity_units
    WHERE deployment_id = :deployment_id
      AND version_id = :version_id
      AND normalizer_version = :normalizer_version
    """
)

_COUNT_OBS_FLUSH_UNITS_SUCCEEDED = text(
    """
    SELECT count(*)::bigint
    FROM obs_flush_entity_units u
    JOIN processing_state p
      ON p.deployment_id = u.deployment_id
     AND p.target_kind = 'entity'
     AND p.target_id = u.unit_id
     AND p.stage = 'adjudicate_observations'
     AND p.component_version = :obs_flush_version
     AND p.status = 'succeeded'
    WHERE u.deployment_id = :deployment_id
      AND u.version_id = :version_id
      AND u.normalizer_version = :normalizer_version
    """
)


_SELECTION_BARRIER_MISSING = text("""
    SELECT EXISTS(
      SELECT 1 FROM chunks c
      WHERE c.representation_id=:representation_id AND c.chunker_version=:chunker_version
        AND (NOT EXISTS(SELECT 1 FROM selection_results s
                         WHERE s.deployment_id=:deployment_id AND s.chunk_id=c.chunk_id
                           AND s.extractor_version=:extractor_version
                           AND s.selection_input_hash=c.extraction_input_hash)
          OR NOT EXISTS(SELECT 1 FROM processing_state p
                         WHERE p.deployment_id=:deployment_id AND p.target_kind='chunk'
                           AND p.target_id=c.chunk_id AND p.stage='extract_claims'
                           AND p.component_version=:extractor_version AND p.status='succeeded'))
    )
""")
