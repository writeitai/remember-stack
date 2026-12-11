"""Typed records for the D67 work ledger: enqueue, claim, attempt, and cost rows."""

from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from rememberstack.model.queue import PipelineStage
from rememberstack.model.queue import ProcessingLane
from rememberstack.model.queue import UTCDateTime


class ProcessingTarget(StrEnum):
    """Exact values of the binding Postgres ``processing_target`` enum."""

    DOCUMENT = "document"
    DOCUMENT_VERSION = "document_version"
    DOCUMENT_SECTION = "document_section"
    CHUNK = "chunk"
    CLAIM = "claim"
    FACT_APPLICATION = "fact_application"
    RELATION = "relation"
    OBSERVATION = "observation"
    ENTITY = "entity"
    SNAPSHOT = "snapshot"
    KNOWLEDGE_ARTIFACT = "knowledge_artifact"
    KNOWLEDGE_DISPATCH = "knowledge_dispatch"
    CORPUS_PUBLICATION = "corpus_publication"
    FORGET = "forget"
    IDENTITY_CONVERGENCE = "identity_convergence"  # appended by D166
    RAW_OBJECT = "raw_object"
    STORED_VALUES = "stored_values"  # appended by D181


class ProcessingStatus(StrEnum):
    """Exact values of the binding Postgres ``processing_status`` enum."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"
    SKIPPED = "skipped"


class DeferReason(StrEnum):
    """Exact values of the binding Postgres ``processing_defer_reason`` enum (D67)."""

    SCHEDULED = "scheduled"
    RETRY_BACKOFF = "retry_backoff"
    BUDGET = "budget"
    NO_ROUTE = "no_route"
    """Convert work for input this deployment has no converter for (D117).

    Parked at enqueue, so no attempt is ever spent and the row never reaches
    the dead-letter queue: nothing is broken, the format is simply not
    supported yet. Registering the converter and resuming releases the
    backlog."""
    ADMISSION = "admission"
    """Convert work of a metered deployment waiting for the control plane's holds.

    The convert stage measured the version (a PDF's pages before OCR, or a
    read document's characters before any paid stage) and parks until the
    meter drain records the approval, which releases it. No attempt is spent
    while it waits."""


class EnqueueWork(BaseModel):
    """One unit of work to insert into ``processing_state`` (D12 idempotency key)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    target_kind: ProcessingTarget
    target_id: UUID
    stage: PipelineStage
    component_version: str
    content_hash: str
    lane: ProcessingLane | None
    payload: dict[str, object] | None = None
    not_before: UTCDateTime | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=32_767)
    """Handler attempts before the row dead-letters; ``None`` is the ledger default.

    A forget sweep sets the ceiling: a sweep whose worker keeps dying must be
    retried for as long as it takes (D159 §3.4)."""
    defer_reason: DeferReason | None = None
    """Land the row already deferred rather than immediately claimable.

    Only `no_route` is enqueued this way: the other reasons describe things
    that happen to work already in the ledger (a caller's schedule, a retry
    backoff, a budget window), whereas an absent converter is knowable before
    the row is created and would otherwise cost a guaranteed failed attempt."""


class EnqueueOutcome(BaseModel):
    """What an enqueue did: created a row, promoted its lane, or found it existing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    processing_id: UUID
    created: bool
    promoted_to_steady: bool


class BackfillSeedRequest(BaseModel):
    """One version-bump campaign to enumerate into the backfill lane."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    stage: PipelineStage
    component_version: str = Field(min_length=1)


class BackfillSeedResult(BaseModel):
    """Outcome of one bounded, restartable seeder transaction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    selected: int = Field(ge=0)
    created: int = Field(ge=0)
    already_present: int = Field(ge=0)
    complete: bool


class ClaimedWork(BaseModel):
    """A claimed ``processing_state`` row, running its ``attempt``-th handler execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    processing_id: UUID
    deployment_id: UUID
    target_kind: ProcessingTarget
    target_id: UUID
    stage: PipelineStage
    component_version: str
    content_hash: str
    lane: ProcessingLane | None
    attempt: int = Field(ge=1)
    payload: dict[str, object] | None


class ExpiredLease(BaseModel):
    """A running attempt whose lease ran out, as the reaper left it.

    ``requeued`` rows went back to ``pending`` for another attempt; the others
    had used their last attempt and were dead-lettered.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    work: ClaimedWork
    requeued: bool


class CostBudget(BaseModel):
    """One explicit spend ceiling for a deployment, stage, lane, and fixed window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    stage: PipelineStage
    lane: ProcessingLane | None
    window_seconds: int = Field(gt=0)
    ceiling_usd: Decimal = Field(gt=Decimal(0))


class BudgetParked(BaseModel):
    """A due work row parked before its next handler attempt because spend is exhausted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    processing_id: UUID
    resume_at: UTCDateTime
    spent_usd: Decimal = Field(ge=Decimal(0))
    ceiling_usd: Decimal = Field(gt=Decimal(0))


class RecordCall(BaseModel):
    """One billed model/provider call to attribute to the claimed row's attempt.

    Attribution fields (stage, lane, target) are copied from the locked
    ``processing_state`` row by the spine and can never be supplied here (D67).
    ``attempt`` is the caller's claim: the call is recorded only while that
    attempt still holds the row (D145).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    processing_id: UUID
    attempt: int = Field(ge=1)
    call_key: str
    model_name: str | None = None
    tier: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: Decimal | None = None
    latency_ms: int | None = None
    outcome: str = "ok"  # "ok" | "provider_error"; written by the meter caller


class RunResultOutcome(StrEnum):
    """How one worker pass ended for the row it claimed (or that none was due)."""

    NO_WORK = "no_work"
    BUDGET_PARKED = "budget_parked"
    NO_ROUTE_PARKED = "no_route_parked"
    ADMISSION_PARKED = "admission_parked"
    SUCCEEDED = "succeeded"
    RETRY_SCHEDULED = "retry_scheduled"
    DEAD_LETTERED = "dead_lettered"
    LEASE_LOST = "lease_lost"


class WorkLedgerError(Exception):
    """Base error for work-ledger operations."""


class LaneRouteError(WorkLedgerError):
    """A lane value that is illegal for the stage's route (D67 pairing rule)."""


class WorkNotFoundError(WorkLedgerError):
    """A ``processing_id`` that does not exist in ``processing_state``."""


class WorkNotRunningError(WorkLedgerError):
    """An operation that requires a running attempt hit a non-running row."""


class WorkNotDeadLetterError(WorkLedgerError):
    """An operation that requires a dead-letter row hit another status."""


class NonRetryableHandlerError(Exception):
    """A handler failure classified as permanent: the work dead-letters immediately."""


class HandlerAlreadyRegisteredError(Exception):
    """A second handler registration for a stage that already has one."""


class UnknownStageHandlerError(Exception):
    """A claimed stage with no registered handler."""
