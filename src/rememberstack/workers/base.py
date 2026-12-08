"""The handler-registration model and the worker runner (WP-0.3, D12/D52/D67).

A stage handler transforms one claimed unit of work and names its chain
follow-ups; the runner is the single exception boundary (core value 6): a
handler failure is logged, recorded on the row, and either retried with
backoff or dead-lettered.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from datetime import UTC
import json
import logging
import threading
import time
import traceback
from typing import Protocol
from typing import runtime_checkable
from uuid import UUID

import httpx
from pydantic import BaseModel
from pydantic import ConfigDict
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as DatabasePoolTimeout

from rememberstack.core.object_transfer import current_object_transfer
from rememberstack.core.object_transfer import object_transfer_scope
from rememberstack.model import BudgetParked
from rememberstack.model import ClaimedWork
from rememberstack.model import ConverterLaneError
from rememberstack.model import EnqueueWork
from rememberstack.model import ExpiredLease
from rememberstack.model import HandlerAlreadyRegisteredError
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProviderAccountingError
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import QueueRoute
from rememberstack.model import RecognitionJevRefusedError
from rememberstack.model import RecognitionJevUnavailableError
from rememberstack.model import RecordCall
from rememberstack.model import RunResultOutcome
from rememberstack.model import TelemetryAttribute
from rememberstack.model import TelemetryEvent
from rememberstack.model import UnknownStageHandlerError
from rememberstack.model import WorkNotRunningError
from rememberstack.model.object_store import object_store_outage_metadata
from rememberstack.model.provider_cost import bind_provider_dispatch
from rememberstack.model.provider_cost import ProviderDispatchScope
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.profile_refresher import ProfileLockBusyError
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.ports.queue import TaskQueuePort
from rememberstack.ports.telemetry import TelemetryPort
from rememberstack.spine.fact_applications import FactApplicationStreamBlocked
from rememberstack.spine.work_ledger import WorkLedger

_logger = logging.getLogger(__name__)
_TRANSIENT_HTTP_STATUS = frozenset(
    {408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}
)


def _dependency_unavailable(*, exception: BaseException) -> bool:
    """Recognize dependency outages through adapters' explicit exception causes."""
    error: BaseException | None = exception
    while error is not None:
        if isinstance(
            error,
            (
                ConnectionError,
                TimeoutError,
                DatabasePoolTimeout,
                ObjectStoreUnavailableError,
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
            ),
        ):
            return True
        if isinstance(error, RecognitionJevUnavailableError):
            # D167: any classified Jev outage, whatever its HTTP status.
            return True
        if isinstance(error, ConverterLaneError) and error.retryable:
            # Also covers remote converter refusals whose wire result identifies
            # a retryable lane but has no underlying exception object.
            return True
        if isinstance(error, httpx.HTTPStatusError):
            return error.response.status_code in _TRANSIENT_HTTP_STATUS
        if isinstance(error, ProviderCallError):
            if error.transport_unavailable:
                return True
            if error.status_code is not None:
                return error.status_code in _TRANSIENT_HTTP_STATUS
        if isinstance(error, DBAPIError) and error.connection_invalidated:
            return True
        if isinstance(error, OperationalError):
            sqlstate = getattr(error.orig, "sqlstate", None)
            if isinstance(sqlstate, str) and (
                sqlstate.startswith("08")
                or sqlstate in {"57P01", "57P02", "57P03", "53300"}
            ):
                return True
            # PgBouncer and libpq can close a connection without SQLSTATE.
            detail = str(error.orig)
            if "query_wait_timeout" in detail or "connection timeout expired" in detail:
                return True
        error = error.__cause__
    return False


def _failure_metadata(
    *, stage: PipelineStage, exception: BaseException
) -> dict[str, str | int]:
    """Keep content-bearing failure chains out of durable diagnostics."""
    metadata = object_store_outage_metadata(exception)
    if metadata or stage in {
        PipelineStage.FORGET,
        PipelineStage.DISCARD_OBJECT,
        PipelineStage.PUBLISH_CORPUS,
        PipelineStage.RECONCILE_CORPUS,
    }:
        # A local purge or verification error can quote filenames too, including
        # in the implicit context of a failure while recording a failed sweep.
        metadata["exception_type"] = type(exception).__name__
        cause = exception.__cause__ or exception.__context__
        if cause is not None:
            metadata.setdefault("cause_type", type(cause).__name__)
    return metadata


@dataclass(frozen=True)
class _HandlerFailure:
    """Keep only safe metadata for failures that can expose stored content."""

    exception_type: str
    retryable: bool
    dependency_unavailable: bool
    metadata: dict[str, str | int]
    exception: Exception | None
    usage: ProviderCallUsage | None


def _failure_diagnostic(*, failure: _HandlerFailure) -> str:
    """Keep the ledger's exception-class prefix for ops inspection and grouping."""
    if failure.exception is not None:
        return "".join(traceback.format_exception(failure.exception))
    fields = {
        name: value
        for name, value in failure.metadata.items()
        if name != "exception_type"
    }
    if fields:
        return f"{failure.exception_type}: {json.dumps(fields)}"
    return failure.exception_type


class NoRouteHandlerError(Exception):
    """Convert found no configured route before any I/O or provider work (D117)."""

    def __init__(self, message: str, *, mime: str) -> None:
        """Keep the stored MIME the handler found unroutable."""
        super().__init__(message)
        self.mime = mime


class AdmissionPendingError(Exception):
    """Convert measured a metered version and must wait for the meter's approval."""


class ExtractChunkBarrier(BaseModel):
    """D84: after a chunk extract succeeds, complete+barrier in one ledger txn."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    version_id: UUID
    representation_id: UUID
    chunker_version: str
    extractor_version: str
    content_hash: str
    lane: ProcessingLane | None
    normalize_component_version: str


class SelectionChunkBarrier(ExtractChunkBarrier):
    """Complete Selection before any chunk consumes the shared source references."""


class ClaimNormalizeBarrier(BaseModel):
    """D88: after a claim normalize succeeds, complete+barrier in one ledger txn."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    version_id: UUID
    representation_id: UUID
    doc_id: UUID
    chunker_version: str
    extractor_version: str
    content_hash: str
    lane: ProcessingLane | None
    normalize_component_version: str
    obs_flush_component_version: str


class EntityObsFlushBarrier(BaseModel):
    """D90: after an entity obs-flush unit succeeds, complete+barrier in one txn."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    version_id: UUID
    representation_id: UUID
    unit_id: UUID
    subject_entity_id: UUID
    normalizer_version: str
    chunker_version: str
    extractor_version: str
    content_hash: str
    lane: ProcessingLane | None
    obs_flush_component_version: str
    doc_id: UUID | None = None


class EmptyObsFlushComplete(BaseModel):
    """D90: true-empty observation set — durable empty_complete + super/embed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    version_id: UUID
    representation_id: UUID
    doc_id: UUID | None
    normalizer_version: str
    chunker_version: str
    extractor_version: str
    content_hash: str
    lane: ProcessingLane | None


class ClaimsBoundary(BaseModel):
    """D143: ``embed_chunk`` finished; the ledger decides the claims layer.

    The handler still names its ordinary follow-ups (the per-chunk extract jobs
    or the D90 empty path); an unconfigured deployment runs exactly those, and
    a configured one records a gap and lets the lineage order decide.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    version_id: UUID
    lane: ProcessingLane | None


class HandlerOutcome(BaseModel):
    """What a successful handler produced: the chain follow-ups to enqueue."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    follow_up: tuple[EnqueueWork, ...] = ()
    selection_chunk_barrier: SelectionChunkBarrier | None = None
    extract_chunk_barrier: ExtractChunkBarrier | None = None
    claim_normalize_barrier: ClaimNormalizeBarrier | None = None
    entity_obs_flush_barrier: EntityObsFlushBarrier | None = None
    empty_obs_flush: EmptyObsFlushComplete | None = None
    claims_boundary: ClaimsBoundary | None = None


def run_profile_refresh(
    *, action: Callable[[], object], call_key: str, profiles_kept: bool = False
) -> None:
    """Run an evidence worker's profile refresh; contention completes the work.

    Evidence workers (E3, the P1 fact-label stage) refresh entity profiles
    after the authoritative fact change has committed. Optimistic exhaustion
    cleared every stale profile before its first provider call. A busy lock
    (:class:`ProfileLockBusyError`) may have stopped the refresh before it
    cleared anything; that is fail-closed only because the fact change itself
    cleared the affected profiles, and a later evidence mutation owns another
    refresh attempt. Either way the work completes instead of replaying paid
    work or dead-lettering.

    A fact change that kept the stored profiles (``profiles_kept``: the
    single-fact repair form of D140 window reviews, which D166 merge
    consolidation also uses by design) re-raises a busy lock, because its
    stale profile would otherwise stay readable. The work then retries.
    """
    try:
        action()
    except ProfileRefreshContendedError as error:
        if profiles_kept and isinstance(error, ProfileLockBusyError):
            raise
        _logger.warning(
            "profile.refresh_contended call_key=%s; profile remains fail-closed",
            call_key,
        )


@runtime_checkable
class TerminalFailureFinalizer(Protocol):
    """Optional handler capability: finalize domain state on exhausted retries.

    A retryable failure that dead-letters on its final attempt ends the work,
    but the stage's domain row (e.g. a document version left `converting`)
    would otherwise keep claiming in-flight progress forever. A handler that
    implements this gets one call to make that state truthful.
    """

    def finalize_terminal_failure(self, *, work: ClaimedWork, error: str) -> None:
        """Record the terminal failure on the stage's domain state."""
        ...


@runtime_checkable
class StageHandler(Protocol):
    """One stage's transformation over one claimed unit of work."""

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Process the claimed work and return its chain follow-ups.

        Raise `NonRetryableHandlerError` for permanent failures (the work
        dead-letters immediately); any other exception is a retryable failure.
        """
        ...


class _LedgerCostMeter:
    """Bind provider accounting to one claimed processing attempt."""

    def __init__(self, *, ledger: WorkLedger, work: ClaimedWork) -> None:
        """Bind every call record to the claimed attempt of its row."""
        self._ledger = ledger
        self._work = work

    def record(
        self,
        *,
        call_key: str,
        tier: str | None,
        usage: ProviderCallUsage,
        outcome: str = "ok",
    ) -> None:
        """Persist one provider-reported call through the spine attribution path."""
        self._ledger.record_call(
            call=RecordCall(
                processing_id=self._work.processing_id,
                attempt=self._work.attempt,
                call_key=call_key,
                model_name=usage.model_name,
                tier=tier,
                tokens_in=usage.tokens_in,
                tokens_out=usage.tokens_out,
                cost_usd=usage.cost_usd,
                latency_ms=usage.latency_ms,
                outcome=outcome,
            )
        )


class _LeaseRenewal:
    """Renew one claimed attempt's lease from a background thread while it runs.

    A failed renewal is logged and retried at the next interval; a refused one
    (the reaper already took the row back) stops renewing, and the attempt's
    complete or fail is refused later for the same reason.
    """

    def __init__(self, *, ledger: WorkLedger, work: ClaimedWork) -> None:
        """Bind the renewal to one attempt; nothing runs until entered."""
        self._ledger = ledger
        self._work = work
        self._stopped = threading.Event()
        self._thread = threading.Thread(
            target=self._renew, name=f"lease-{work.processing_id}", daemon=True
        )

    def __enter__(self) -> None:
        """Start renewing."""
        self._thread.start()

    def __exit__(self, *_: object) -> None:
        """Stop renewing and wait for an in-progress renewal to finish."""
        self._stopped.set()
        self._thread.join()

    def _renew(self) -> None:
        while not self._stopped.wait(self._ledger.lease_renewal_interval_s):
            try:
                renewed = self._ledger.renew_lease(
                    processing_id=self._work.processing_id, attempt=self._work.attempt
                )
            except Exception:  # noqa: BLE001 — retry at the next interval
                _logger.exception(
                    "lease renewal failed",
                    extra={
                        "error_code": "worker_lease_renewal_failed",
                        "processing_id": str(self._work.processing_id),
                        "stage": self._work.stage.value,
                        "attempt": self._work.attempt,
                    },
                )
                continue
            if not renewed:
                _logger.warning(
                    "lease renewal refused; the claim was taken back",
                    extra={
                        "error_code": "worker_lease_renewal_refused",
                        "processing_id": str(self._work.processing_id),
                        "stage": self._work.stage.value,
                        "attempt": self._work.attempt,
                    },
                )
                return


class RunResult(BaseModel):
    """What one runner pass did: which row it ran and how the attempt ended."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    processing_id: UUID | None
    outcome: RunResultOutcome


class HandlerRegistry:
    """Exactly one handler per stage; registration conflicts are typed errors."""

    def __init__(self) -> None:
        """Start empty; stages register at composition time (profiles own wiring)."""
        self._handlers: dict[PipelineStage, StageHandler] = {}

    def register(self, *, stage: PipelineStage, handler: StageHandler) -> None:
        """Bind a handler to a stage; a second binding for the stage is an error."""
        if stage in self._handlers:
            raise HandlerAlreadyRegisteredError(
                f"stage {stage} already has a registered handler"
            )
        self._handlers[stage] = handler

    @property
    def stages(self) -> tuple[PipelineStage, ...]:
        """The stages with a registered handler, in registration order."""
        return tuple(self._handlers)

    def handler_for(self, *, stage: PipelineStage) -> StageHandler:
        """Return the stage's handler; an unregistered stage is a typed error."""
        handler = self._handlers.get(stage)
        if handler is None:
            raise UnknownStageHandlerError(f"no handler registered for stage {stage}")
        return handler


class Worker:
    """Claims due work on one route and runs its handler behind one error boundary."""

    def __init__(
        self,
        *,
        ledger: WorkLedger,
        registry: HandlerRegistry,
        queue: TaskQueuePort | None = None,
        telemetry: TelemetryPort | None = None,
        provider_dispatch: Callable[[ClaimedWork], ProviderDispatchScope | None]
        | None = None,
    ) -> None:
        """Bind the runner to its ledger, handler registry, and optional queue port.

        When a queue port is provided, scheduled retries are re-announced
        through it (packaging §3: retry paths call the port in both profiles).
        """
        self._ledger = ledger
        self._registry = registry
        self._queue = queue
        self._telemetry = telemetry
        self._provider_dispatch = provider_dispatch

    def run_one(
        self,
        *,
        deployment_id: UUID,
        stage: PipelineStage,
        lane: ProcessingLane | None,
        processing_id: UUID | None = None,
        on_claimed: Callable[[], None] | None = None,
    ) -> RunResult:
        """Claim and run at most one due unit of work on the route.

        ``processing_id`` restricts the claim to that one row (D147).
        ``on_claimed`` is called after a claim succeeds and before the handler
        runs (a concurrent worker loop uses it to wake another slot).
        """
        started_ns = time.monotonic_ns()
        self._registry.handler_for(stage=stage)  # before any claim:
        # an unregistered stage must never strand a claimed row as running.
        claimed = self._ledger.claim_one(
            deployment_id=deployment_id,
            stage=stage,
            lane=lane,
            processing_id=processing_id,
        )
        if claimed is None:
            return RunResult(processing_id=None, outcome=RunResultOutcome.NO_WORK)
        if isinstance(claimed, BudgetParked):
            if self._queue is not None:
                self._queue.announce(
                    processing_id=claimed.processing_id,
                    route_snapshot=QueueRoute(
                        deployment_id=deployment_id, stage=stage, lane=lane
                    ),
                    not_before_snapshot=claimed.resume_at,
                )
            self._export_event(
                event=_worker_event(
                    deployment_id=deployment_id,
                    processing_id=claimed.processing_id,
                    stage=stage,
                    lane=lane,
                    attempt=None,
                    outcome=RunResultOutcome.BUDGET_PARKED,
                    started_ns=started_ns,
                )
            )
            return RunResult(
                processing_id=claimed.processing_id,
                outcome=RunResultOutcome.BUDGET_PARKED,
            )
        if on_claimed is not None:
            on_claimed()
        return self.run_claimed(claimed=claimed, started_ns=started_ns)

    def run_claimed(self, *, claimed: ClaimedWork, started_ns: int) -> RunResult:
        """Run one claimed attempt and record how it ended.

        This is the worker's single catch-to-log boundary (core value 6).
        The ledger records a traceback or content-free failure metadata. A
        `NonRetryableHandlerError` dead-letters immediately, and other
        retryable failures back off until the attempt limit. The attempt's
        ``worker.run`` event carries the object-storage bytes it moved.
        """
        with object_transfer_scope():
            return self._run_claimed(claimed=claimed, started_ns=started_ns)

    def _run_claimed(self, *, claimed: ClaimedWork, started_ns: int) -> RunResult:
        handler = self._registry.handler_for(stage=claimed.stage)
        meter = _LedgerCostMeter(ledger=self._ledger, work=claimed)
        failure: (
            _HandlerFailure
            | AdmissionPendingError
            | NoRouteHandlerError
            | FactApplicationStreamBlocked
        )
        try:
            scope = (
                self._provider_dispatch(claimed) if self._provider_dispatch else None
            )
            with (
                _LeaseRenewal(ledger=self._ledger, work=claimed),
                bind_provider_dispatch(scope=scope),
            ):
                outcome = handler.handle(work=claimed, meter=meter)
        except WorkNotRunningError:
            return self._lease_lost(claimed=claimed, started_ns=started_ns)
        except (
            AdmissionPendingError,
            NoRouteHandlerError,
            FactApplicationStreamBlocked,
        ) as error:
            failure = error
        except Exception as error:  # error-contract: exempt _fail_claimed
            metadata = _failure_metadata(stage=claimed.stage, exception=error)
            retryable = not isinstance(
                error,
                (
                    NonRetryableHandlerError,
                    ProviderAccountingError,
                    RecognitionJevRefusedError,
                ),
            )
            failure = _HandlerFailure(
                exception_type=type(error).__name__,
                retryable=retryable,
                dependency_unavailable=retryable
                and _dependency_unavailable(exception=error),
                metadata=metadata,
                exception=None if metadata else error,
                usage=error.usage
                if metadata and retryable and isinstance(error, ProviderCallError)
                else None,
            )
        else:
            return self._complete_claimed(
                claimed=claimed, outcome=outcome, started_ns=started_ns
            )

        # A bookkeeping traceback can capture frame locals as well as chained
        # exceptions. Protected failures carry only metadata past this point.
        if isinstance(
            failure,
            (AdmissionPendingError, NoRouteHandlerError, FactApplicationStreamBlocked),
        ):
            return self._park_claimed(
                claimed=claimed, started_ns=started_ns, exception=failure
            )
        return self._fail_claimed(
            handler=handler,
            claimed=claimed,
            started_ns=started_ns,
            meter=meter,
            failure=failure,
        )

    def _park_claimed(
        self,
        *,
        claimed: ClaimedWork,
        started_ns: int,
        exception: AdmissionPendingError
        | NoRouteHandlerError
        | FactApplicationStreamBlocked,
    ) -> RunResult:
        attempt = None
        try:
            if isinstance(exception, AdmissionPendingError):
                self._ledger.park_for_admission(
                    processing_id=claimed.processing_id, attempt=claimed.attempt
                )
                outcome = RunResultOutcome.ADMISSION_PARKED
            elif isinstance(exception, NoRouteHandlerError):
                self._ledger.park_no_route(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    mime=exception.mime,
                )
                outcome = RunResultOutcome.NO_ROUTE_PARKED
            else:
                attempt = claimed.attempt
                retry_at = self._ledger.defer_fact_stream(
                    processing_id=claimed.processing_id, attempt=attempt
                )
                if self._queue is not None:
                    self._queue.announce(
                        processing_id=claimed.processing_id,
                        route_snapshot=QueueRoute(
                            deployment_id=claimed.deployment_id,
                            stage=claimed.stage,
                            lane=claimed.lane,
                        ),
                        not_before_snapshot=retry_at,
                    )
                outcome = RunResultOutcome.RETRY_SCHEDULED
        except WorkNotRunningError:
            return self._lease_lost(claimed=claimed, started_ns=started_ns)
        self._export_event(
            event=_worker_event(
                deployment_id=claimed.deployment_id,
                processing_id=claimed.processing_id,
                stage=claimed.stage,
                lane=claimed.lane,
                attempt=attempt,
                outcome=outcome,
                started_ns=started_ns,
            )
        )
        return RunResult(processing_id=claimed.processing_id, outcome=outcome)

    def _fail_claimed(
        self,
        *,
        handler: StageHandler,
        claimed: ClaimedWork,
        started_ns: int,
        meter: CostMeterPort,
        failure: _HandlerFailure,
    ) -> RunResult:
        if failure.retryable:
            self._record_failed_provider_usage(
                meter=meter, exception=failure.exception, usage=failure.usage
            )
        diagnostic = _failure_diagnostic(failure=failure)
        try:
            retry_at = self._ledger.fail(
                processing_id=claimed.processing_id,
                attempt=claimed.attempt,
                error=diagnostic,
                retryable=failure.retryable,
                dependency_unavailable=failure.dependency_unavailable,
            )
        except WorkNotRunningError:
            # The reaper owns the outcome and logs its own ERROR if it
            # dead-letters the item.
            return self._lease_lost(
                claimed=claimed,
                started_ns=started_ns,
                exception_type=failure.exception_type,
            )

        # D158: retries log a WARNING. The terminal transition is the item's
        # one ERROR. Provider text can quote the document.
        if retry_at is None:
            outcome = RunResultOutcome.DEAD_LETTERED
            _logger.error(
                "worker item failed with no retry left"
                if failure.retryable
                else "non-retryable worker item failure",
                extra={
                    "error_code": "worker_item_failed",
                    "exception_type": failure.exception_type,
                    "processing_id": str(claimed.processing_id),
                    "stage": claimed.stage.value,
                    "attempt": claimed.attempt,
                },
            )
            self._finalize_terminal_failure(
                handler=handler,
                claimed=claimed,
                error=(
                    diagnostic if failure.exception is None else str(failure.exception)
                ),
            )
        else:
            outcome = RunResultOutcome.RETRY_SCHEDULED
            _logger.warning(
                "retryable worker item failure",
                extra={
                    "error_code": "worker_item_retry",
                    "exception_type": failure.exception_type,
                    "processing_id": str(claimed.processing_id),
                    "stage": claimed.stage.value,
                    "attempt": claimed.attempt,
                },
            )
            if self._queue is not None:
                self._queue.announce(
                    processing_id=claimed.processing_id,
                    route_snapshot=QueueRoute(
                        deployment_id=claimed.deployment_id,
                        stage=claimed.stage,
                        lane=claimed.lane,
                    ),
                    not_before_snapshot=retry_at,
                )
        self._export_failure(
            event=_worker_event(
                deployment_id=claimed.deployment_id,
                processing_id=claimed.processing_id,
                stage=claimed.stage,
                lane=claimed.lane,
                attempt=claimed.attempt,
                outcome=outcome,
                started_ns=started_ns,
            ),
            failure=failure,
        )
        return RunResult(processing_id=claimed.processing_id, outcome=outcome)

    def _complete_claimed(
        self, *, claimed: ClaimedWork, outcome: HandlerOutcome, started_ns: int
    ) -> RunResult:
        try:
            if outcome.claims_boundary is not None:
                self._ledger.complete_at_claims_boundary(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    boundary=outcome.claims_boundary,
                    follow_up=outcome.follow_up,
                    empty=outcome.empty_obs_flush,
                )
            elif outcome.selection_chunk_barrier is not None:
                self._ledger.complete_chunk_selection(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    barrier=outcome.selection_chunk_barrier,
                    follow_up=outcome.follow_up,
                )
            elif outcome.extract_chunk_barrier is not None:
                self._ledger.complete_chunk_extract(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    barrier=outcome.extract_chunk_barrier,
                    follow_up=outcome.follow_up,
                )
            elif outcome.claim_normalize_barrier is not None:
                self._ledger.complete_claim_normalize(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    barrier=outcome.claim_normalize_barrier,
                    follow_up=outcome.follow_up,
                )
            elif outcome.entity_obs_flush_barrier is not None:
                self._ledger.complete_entity_obs_flush(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    barrier=outcome.entity_obs_flush_barrier,
                    follow_up=outcome.follow_up,
                )
            elif outcome.empty_obs_flush is not None:
                self._ledger.complete_empty_obs_flush(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    empty=outcome.empty_obs_flush,
                    follow_up=outcome.follow_up,
                )
            else:
                self._ledger.complete(
                    processing_id=claimed.processing_id,
                    attempt=claimed.attempt,
                    follow_up=outcome.follow_up,
                )
        except WorkNotRunningError:
            return self._lease_lost(claimed=claimed, started_ns=started_ns)
        self._export_event(
            event=_worker_event(
                deployment_id=claimed.deployment_id,
                processing_id=claimed.processing_id,
                stage=claimed.stage,
                lane=claimed.lane,
                attempt=claimed.attempt,
                outcome=RunResultOutcome.SUCCEEDED,
                started_ns=started_ns,
            )
        )
        return RunResult(
            processing_id=claimed.processing_id, outcome=RunResultOutcome.SUCCEEDED
        )

    def reap_expired_leases(self, *, deployment_id: UUID) -> tuple[ExpiredLease, ...]:
        """Take back expired claims on this worker's stages and act on each.

        A requeued row is announced like a scheduled retry; a dead-lettered one
        gets its handler's terminal-failure finalizer, like any other attempt
        that ended the work.
        """
        expired = self._ledger.reap_expired_leases(
            deployment_id=deployment_id, stages=self._registry.stages
        )
        for lease in expired:
            work = lease.work
            if not lease.requeued:
                _logger.error(
                    "expired lease dead-lettered",
                    extra={
                        "error_code": "worker_lease_expired",
                        "processing_id": str(work.processing_id),
                        "stage": work.stage.value,
                        "attempt": work.attempt,
                    },
                )
                self._finalize_terminal_failure(
                    handler=self._registry.handler_for(stage=work.stage),
                    claimed=work,
                    error="lease expired on the last attempt",
                )
                continue
            _logger.warning(
                "expired lease requeued",
                extra={
                    "error_code": "worker_lease_expired_retry",
                    "processing_id": str(work.processing_id),
                    "stage": work.stage.value,
                    "attempt": work.attempt,
                },
            )
            if self._queue is None:
                continue
            try:
                self._queue.announce(
                    processing_id=work.processing_id,
                    route_snapshot=QueueRoute(
                        deployment_id=work.deployment_id,
                        stage=work.stage,
                        lane=work.lane,
                    ),
                    not_before_snapshot=datetime.now(UTC),
                )
            except Exception:  # noqa: BLE001 — one failed wake must not stop the sweep
                _logger.exception(
                    "requeue wake failed",
                    extra={
                        "error_code": "worker_requeue_announce_failed",
                        "processing_id": str(work.processing_id),
                        "stage": work.stage.value,
                    },
                )
        return expired

    def _lease_lost(
        self,
        *,
        claimed: ClaimedWork,
        started_ns: int,
        exception_type: str | None = None,
    ) -> RunResult:
        """The attempt's claim was taken back while it ran; record nothing.

        The reaper owns the item's outcome, so the handler's result only
        produces a WARNING here.
        """
        _logger.warning(
            "attempt finished after losing its lease; its result is discarded",
            extra={
                "error_code": "worker_lease_lost",
                "exception_type": exception_type,
                "processing_id": str(claimed.processing_id),
                "stage": claimed.stage.value,
                "attempt": claimed.attempt,
            },
        )
        self._export_event(
            event=_worker_event(
                deployment_id=claimed.deployment_id,
                processing_id=claimed.processing_id,
                stage=claimed.stage,
                lane=claimed.lane,
                attempt=claimed.attempt,
                outcome=RunResultOutcome.LEASE_LOST,
                started_ns=started_ns,
            )
        )
        return RunResult(
            processing_id=claimed.processing_id, outcome=RunResultOutcome.LEASE_LOST
        )

    def _finalize_terminal_failure(
        self, *, handler: StageHandler, claimed: ClaimedWork, error: str
    ) -> None:
        """Every terminal failure lets the handler make domain state truthful."""
        if not isinstance(handler, TerminalFailureFinalizer):
            return
        try:
            handler.finalize_terminal_failure(work=claimed, error=error)
        except Exception as failure:  # noqa: BLE001 — finalization must not mask the DLQ
            # The finalizer's own failure can quote the document (D158).
            _logger.error(
                "terminal-failure finalizer failed",
                extra={
                    "error_code": "worker_finalizer_failed",
                    "exception_type": type(failure).__name__,
                    "processing_id": str(claimed.processing_id),
                    "stage": claimed.stage.value,
                },
            )

    @staticmethod
    def _record_failed_provider_usage(
        *,
        meter: CostMeterPort,
        exception: Exception | None,
        usage: ProviderCallUsage | None = None,
    ) -> None:
        """Meter a billable call whose response failed after usage was parsed."""
        if isinstance(exception, ProviderCallError):
            usage = exception.usage
        if usage is None:
            return
        try:
            meter.record(
                call_key="provider_failure",
                tier="failed_response",
                usage=usage,
                outcome="provider_error",
            )
        except Exception as accounting_exception:  # pragma: no cover - DB outage path
            if exception is not None:
                exception.add_note(
                    "failed to persist usage from the failed provider response:"
                    f" {accounting_exception}"
                )
            # Accounting errors may carry provider content (D158).
            _logger.error(
                "failed to meter a usage-bearing provider exception",
                extra={
                    "error_code": "provider_usage_unrecorded",
                    "exception_type": type(accounting_exception).__name__,
                },
            )

    def _export_event(self, *, event: TelemetryEvent) -> None:
        """Export one completed transition when telemetry is configured."""
        if self._telemetry is not None:
            self._telemetry.export_event(event=event)

    def _export_failure(
        self, *, event: TelemetryEvent, failure: _HandlerFailure
    ) -> None:
        """Export metadata alone for failures whose exception can carry content."""
        if self._telemetry is None:
            return
        if failure.exception is None:
            attributes = tuple(
                TelemetryAttribute(name=name, value=value)
                for name, value in failure.metadata.items()
            )
            self._telemetry.export_event(
                event=event.model_copy(
                    update={"attributes": event.attributes + attributes}
                )
            )
        else:
            self._telemetry.export_exception(event=event, exception=failure.exception)


def _worker_event(
    *,
    deployment_id: UUID,
    processing_id: UUID,
    stage: PipelineStage,
    lane: ProcessingLane | None,
    attempt: int | None,
    outcome: RunResultOutcome,
    started_ns: int,
) -> TelemetryEvent:
    """Build the one stable provider-neutral worker event vocabulary.

    Inside a claimed attempt it also carries the object-storage bytes the
    attempt read and wrote so far.
    """
    transfer = current_object_transfer()
    moved = (
        ()
        if transfer is None
        else (
            TelemetryAttribute(name="object_bytes_read", value=transfer.bytes_read),
            TelemetryAttribute(
                name="object_bytes_written", value=transfer.bytes_written
            ),
        )
    )
    return TelemetryEvent(
        name="worker.run",
        occurred_at=datetime.now(UTC),
        attributes=(
            TelemetryAttribute(name="deployment_id", value=str(deployment_id)),
            TelemetryAttribute(name="processing_id", value=str(processing_id)),
            TelemetryAttribute(name="stage", value=stage.value),
            TelemetryAttribute(name="lane", value=None if lane is None else lane.value),
            TelemetryAttribute(name="attempt", value=attempt),
            TelemetryAttribute(name="outcome", value=outcome.value),
            TelemetryAttribute(
                name="duration_ms", value=(time.monotonic_ns() - started_ns) / 1e6
            ),
            *moved,
        ),
    )
