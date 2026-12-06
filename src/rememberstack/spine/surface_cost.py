"""D91 request-path cost recorder and request-scope helpers."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from contextvars import Token
from dataclasses import dataclass
from dataclasses import field
from enum import StrEnum
import logging
from threading import RLock
from typing import Iterator
from uuid import UUID
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.model import ProviderCallUsage

_logger = logging.getLogger(__name__)

_SCOPE: ContextVar[SurfaceRequestScope | None] = ContextVar(
    "surface_cost_scope", default=None
)
_HELD: ContextVar[_HeldReceipts | None] = ContextVar(
    "surface_cost_held_receipts", default=None
)


class SurfaceCostKind(StrEnum):
    """Request-path surface that incurred a provider call."""

    SEARCH = "search"
    OPERATION = "operation"
    LOOKUP = "lookup"
    OPEN_QUERY = "open_query"
    LIBRARY = "library"


class SurfaceCostOutcome(StrEnum):
    """Whether the provider call succeeded or billed then failed validation."""

    OK = "ok"
    PROVIDER_ERROR = "provider_error"


class SurfaceCallSite(StrEnum):
    """Closed call-site vocabulary; never interpolated from query text."""

    SEARCH_CLAIMS = "search_claims"
    SEARCH_CHUNKS = "search_chunks"
    LOOKUP_OBSERVATIONS = "lookup_observations"
    CLAIMS_AND_SOURCES_CLAIMS = "claims_and_sources_claims"
    CLAIMS_AND_SOURCES_CHUNKS = "claims_and_sources_chunks"
    FACTS_CONTEXT = "facts_context"
    RESOLVE_ENTITY = "resolve_entity"
    CLAIMS_ABOUT = "claims_about"
    CLAIMS_AS_OF = "claims_as_of"
    NOMINATE_CLAIMS = "nominate_claims"
    NOMINATE_CHUNKS = "nominate_chunks"
    OPEN_QUERY_SQL = "open_query_sql"
    PROFILE_BACKFILL = "profile_backfill"
    PROFILE_REVIEW = "profile_review"
    PROFILE_FORGET_RECOVERY = "profile_forget_recovery"
    PROFILE_ARCHIVE = "profile_archive"
    PROFILE_UNARCHIVE = "profile_unarchive"
    PROFILE_IDENTITY_DECISION = "profile_identity_decision"
    IDENTITY_CONVERGENCE = "identity_convergence"


@dataclass(slots=True)
class SurfaceRequestWork:
    """Mutable work shared by nested callers of one request scope."""

    embedding_vectors: dict[tuple[object, UUID, str, str, int], tuple[float, ...]] = (
        field(default_factory=dict, compare=False, repr=False)
    )
    embedding_lock: RLock = field(default_factory=RLock, compare=False, repr=False)
    ordinal: int = 0


@dataclass(frozen=True, slots=True)
class SurfaceRequestScope:
    """Immutable identity with work retained only for this request's lifetime."""

    request_id: UUID
    surface: SurfaceCostKind
    work: SurfaceRequestWork = field(
        default_factory=SurfaceRequestWork, compare=False, repr=False
    )


class SurfaceCostUnrecordedError(RuntimeError):
    """Neither a receipt nor a durable loss signal could be written."""


@dataclass(slots=True)
class _HeldReceipts:
    """Receipts recorded while the caller holds a database session.

    Nested holders and inherited thread contexts share this buffer; the
    outermost holder writes ``receipts`` when it releases. A receipt
    recorded after that (a thread that outlived its holder) is written at
    once.
    """

    lock: RLock = field(default_factory=RLock)
    released: bool = False
    receipts: list[tuple[SqlSurfaceCostRecorder, dict[str, object]]] = field(
        default_factory=list
    )


@contextmanager
def receipts_after_release() -> Iterator[None]:
    """Write the receipts recorded inside this block only after it ends.

    A receipt is written in its own short transaction on the spine engine,
    never on the caller's connection (design §4.1). A provider call made
    while the caller holds a database session (a retrieval snapshot, the SQL
    sandbox's transaction) would then need a second session at once; with
    a fixed session budget per database, requests that each hold one and
    wait for another can exhaust it. Every holder wraps its session in this
    block, outside the session's own context, so the receipts are written
    after the session is released. Nested and inherited holders share one
    buffer; the outermost release writes it, and raises
    :class:`SurfaceCostUnrecordedError` if any receipt could neither be
    written nor marked lost (the same rule as an immediate receipt).
    """
    outer = _HELD.get()
    if outer is not None and not outer.released:
        yield
        return
    held = _HeldReceipts()
    token = _HELD.set(held)
    try:
        yield
    finally:
        _HELD.reset(token)
        with held.lock:
            held.released = True
            receipts = list(held.receipts)
            held.receipts.clear()
        _write_held(receipts=receipts)


def _write_held(
    *, receipts: list[tuple[SqlSurfaceCostRecorder, dict[str, object]]]
) -> None:
    """Write every held receipt; raise once if any could not be accounted for."""
    unrecorded: SurfaceCostUnrecordedError | None = None
    for recorder, parameters in receipts:
        try:
            recorder.persist(parameters=parameters)
        except SurfaceCostUnrecordedError as error:
            unrecorded = unrecorded or error
    if unrecorded is not None:
        raise unrecorded


@contextmanager
def bind_surface_scope(
    *, request_id: UUID, surface: SurfaceCostKind
) -> Iterator[SurfaceRequestScope]:
    """Bind an already-minted request id (SQL sandbox audit id)."""
    existing = _SCOPE.get()
    if existing is not None:
        yield existing
        return
    scope = SurfaceRequestScope(request_id=request_id, surface=surface)
    scope_token: Token[SurfaceRequestScope | None] = _SCOPE.set(scope)
    try:
        yield scope
    finally:
        with scope.work.embedding_lock:
            scope.work.embedding_vectors.clear()
        _SCOPE.reset(scope_token)


@contextmanager
def open_surface_scope(*, surface: SurfaceCostKind) -> Iterator[SurfaceRequestScope]:
    """Reuse a nested scope or open a new request id for this surface."""
    existing = _SCOPE.get()
    if existing is not None:
        yield existing
        return
    scope = SurfaceRequestScope(request_id=uuid4(), surface=surface)
    scope_token: Token[SurfaceRequestScope | None] = _SCOPE.set(scope)
    try:
        yield scope
    finally:
        with scope.work.embedding_lock:
            scope.work.embedding_vectors.clear()
        _SCOPE.reset(scope_token)


def current_surface_scope() -> SurfaceRequestScope | None:
    """Return the active scope, if any."""
    return _SCOPE.get()


def next_surface_ordinal() -> int:
    """Increment the request's ordinal, including inherited thread contexts."""
    scope = _SCOPE.get()
    if scope is None:
        return 1
    with scope.work.embedding_lock:
        scope.work.ordinal += 1
        return scope.work.ordinal


class SqlSurfaceCostRecorder:
    """Persist one request-path provider call on ``surface_cost_ledger``."""

    def __init__(self, *, engine: Engine, deployment_id: UUID) -> None:
        """Bind the recorder to one deployment's spine engine."""
        self._engine = engine
        self._deployment_id = deployment_id

    def record(
        self,
        *,
        usage: ProviderCallUsage,
        outcome: SurfaceCostOutcome,
        call_site: SurfaceCallSite,
        deployment_id: UUID,
    ) -> None:
        """Insert one allowlisted receipt or raise if no loss signal is durable."""
        # The two anomaly counters below (wiring corruption, a missing scope)
        # are written at once even inside receipts_after_release(); a valid
        # read always has a scope and its own deployment.
        if deployment_id != self._deployment_id:
            _logger.exception(
                "surface_cost_deployment_mismatch",
                extra={"error_code": "surface_cost_deployment_mismatch"},
            )
            self._bump_counter(column="persist_failures")
            return
        scope = _SCOPE.get()
        if scope is None:
            _logger.exception(
                "surface_cost_scope_missing",
                extra={"error_code": "surface_cost_scope_missing"},
            )
            self._bump_counter(column="scope_missing")
            scope = SurfaceRequestScope(
                request_id=uuid4(), surface=SurfaceCostKind.LIBRARY
            )
        parameters: dict[str, object] = {
            "cost_id": uuid4(),
            "deployment_id": deployment_id,
            "request_id": scope.request_id,
            "surface": scope.surface.value,
            "call_site": call_site.value,
            "ordinal": next_surface_ordinal(),
            "outcome": outcome.value,
            "model_name": usage.model_name,
            "tokens_in": usage.tokens_in,
            "tokens_out": usage.tokens_out,
            "cost_usd": usage.cost_usd,
            "latency_ms": usage.latency_ms,
        }
        held = _HELD.get()
        if held is not None:
            with held.lock:
                if not held.released:
                    held.receipts.append((self, parameters))
                    return
        self.persist(parameters=parameters)

    def persist(self, *, parameters: dict[str, object]) -> None:
        """Insert one prepared receipt in its own short transaction (design §4.1).

        On failure, mark the loss durably; raise only if that fails too.
        """
        try:
            with self._engine.begin() as connection:
                connection.execute(text("SET LOCAL statement_timeout = '15s'"))
                connection.execute(
                    text("SET LOCAL idle_in_transaction_session_timeout = '15s'")
                )
                connection.execute(_INSERT_SURFACE_COST, parameters)
        except Exception:
            _logger.exception(
                "surface_cost_record_failed",
                extra={"error_code": "surface_cost_record_failed"},
            )
            self._bump_counter(column="persist_failures")

    def _bump_counter(self, *, column: str) -> None:
        """Increment a meter-state counter or raise if that write also fails."""
        if column not in {"persist_failures", "scope_missing"}:
            raise ValueError(f"unknown meter-state column {column}")
        try:
            with self._engine.begin() as connection:
                connection.execute(text("SET LOCAL statement_timeout = '15s'"))
                connection.execute(
                    text("SET LOCAL idle_in_transaction_session_timeout = '15s'")
                )
                connection.execute(
                    _UPSERT_METER_STATE,
                    {"deployment_id": self._deployment_id, "column": column},
                )
        except Exception as error:
            raise SurfaceCostUnrecordedError(
                "surface cost could not be recorded or marked lost"
            ) from error


class SurfaceCostMeter:
    """Adapt one fixed operational call site to ``CostMeterPort``.

    Profile refreshes can run outside a claimed worker attempt during setup,
    human review, and hard-forget readiness replay. Those calls belong in the
    request/operation ledger rather than disappearing or inventing a worker
    ``processing_id``.
    """

    def __init__(
        self,
        *,
        recorder: SqlSurfaceCostRecorder,
        deployment_id: UUID,
        call_site: SurfaceCallSite,
    ) -> None:
        """Bind provider receipts to one deployment and allowlisted call site."""
        self._recorder = recorder
        self._deployment_id = deployment_id
        self._call_site = call_site

    def record(
        self,
        *,
        call_key: str,
        tier: str | None,
        usage: ProviderCallUsage,
        outcome: str = "ok",
    ) -> None:
        """Persist one provider call through the operational surface ledger.

        ``call_key`` and ``tier`` belong to worker-attempt accounting. This
        adapter deliberately discards them: operational receipt identity is
        the request id, allowlisted call site, and monotonically assigned
        ordinal recorded by ``SqlSurfaceCostRecorder``.
        """
        del call_key, tier
        try:
            surface_outcome = SurfaceCostOutcome(outcome)
        except ValueError as error:
            raise ValueError(f"unknown surface cost outcome {outcome!r}") from error
        self._recorder.record(
            usage=usage,
            outcome=surface_outcome,
            call_site=self._call_site,
            deployment_id=self._deployment_id,
        )


_INSERT_SURFACE_COST = text(
    """
    INSERT INTO surface_cost_ledger (
        cost_id, deployment_id, request_id, surface, call_site, ordinal,
        outcome, model_name, tokens_in, tokens_out, cost_usd, latency_ms,
        occurred_at
    ) VALUES (
        :cost_id, :deployment_id, :request_id, CAST(:surface AS surface_cost_kind),
        :call_site, :ordinal, CAST(:outcome AS surface_cost_outcome),
        :model_name, :tokens_in, :tokens_out, :cost_usd, :latency_ms,
        clock_timestamp()
    )
    """
)

_UPSERT_METER_STATE = text(
    """
    INSERT INTO surface_cost_meter_state (
        deployment_id, persist_failures, scope_missing, last_failure_at
    ) VALUES (
        :deployment_id,
        CASE WHEN :column = 'persist_failures' THEN 1 ELSE 0 END,
        CASE WHEN :column = 'scope_missing' THEN 1 ELSE 0 END,
        clock_timestamp()
    )
    ON CONFLICT (deployment_id) DO UPDATE SET
        persist_failures = surface_cost_meter_state.persist_failures
            + CASE WHEN EXCLUDED.persist_failures = 1 THEN 1 ELSE 0 END,
        scope_missing = surface_cost_meter_state.scope_missing
            + CASE WHEN EXCLUDED.scope_missing = 1 THEN 1 ELSE 0 END,
        last_failure_at = EXCLUDED.last_failure_at
    """
)
