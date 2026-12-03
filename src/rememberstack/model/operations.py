"""Typed, bounded operational inspection and dead-letter replay values."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from rememberstack.model.processing import DeferReason
from rememberstack.model.processing import ProcessingStatus
from rememberstack.model.processing import ProcessingTarget
from rememberstack.model.queue import PipelineStage
from rememberstack.model.queue import ProcessingLane
from rememberstack.model.queue import QueueRoute
from rememberstack.model.queue import UTCDateTime


class PipelineRouteStatus(BaseModel):
    """One deployment route/status aggregate; the enum vocabulary bounds its size."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: PipelineStage
    lane: ProcessingLane | None
    status: ProcessingStatus
    # Why waiting rows wait, so parked work (`no_route`, `admission`, `budget`) is not
    # counted as ordinary `pending`.
    defer_reason: DeferReason | None
    count: int = Field(ge=0)


class DeadLetterGroup(BaseModel):
    """One dead-letter aggregate used to spot a failing version or exception."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: PipelineStage
    error_class: str
    component_version: str
    count: int = Field(ge=1)
    oldest_enqueued_at: UTCDateTime
    latest_finished_at: UTCDateTime | None


class DeadLetterRecord(BaseModel):
    """One bounded DLQ sample retaining the complete diagnostic and replay input."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    processing_id: UUID
    target_kind: ProcessingTarget
    target_id: UUID
    stage: PipelineStage
    component_version: str
    content_hash: str
    lane: ProcessingLane | None
    attempts: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    error_class: str
    last_error: str | None
    payload: dict[str, object] | None
    enqueued_at: UTCDateTime
    finished_at: UTCDateTime | None


class DeadLetterReport(BaseModel):
    """Deployment DLQ totals plus independently bounded aggregate/detail samples."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total: int = Field(ge=0)
    group_total: int = Field(ge=0)
    groups: tuple[DeadLetterGroup, ...]
    items: tuple[DeadLetterRecord, ...]


class PoisonTargetRecord(BaseModel):
    """A target dead-lettered by at least two component versions for one stage."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_kind: ProcessingTarget
    target_id: UUID
    stage: PipelineStage
    component_version_total: int = Field(ge=2)
    component_versions: tuple[str, ...]
    dead_letters: int = Field(ge=2)


class PoisonTargetReport(BaseModel):
    """Total poison targets and a bounded sample."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total: int = Field(ge=0)
    items: tuple[PoisonTargetRecord, ...]


class ProjectionSnapshotState(BaseModel):
    """The current P3 CorpusFS snapshot pointer, if one exists."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_id: UUID
    plane: Literal["P3_corpusfs"]
    version: str
    store_uri: str
    row_counts: dict[str, object] | None
    built_at: UTCDateTime
    published_at: UTCDateTime | None


class CurrencyMismatch(BaseModel):
    """A claim whose cached currency differs from the append-only ledger truth."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: UUID
    cached_current: bool
    ledger_current: bool


class CurrencyLedgerAudit(BaseModel):
    """Deployment claim count and bounded currency-ledger mismatch evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: int = Field(ge=0)
    mismatch_total: int = Field(ge=0)
    mismatches: tuple[CurrencyMismatch, ...]


class ProcessingLayersReport(BaseModel):
    """D143: the layer states and the backfill gaps an operator watches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: Literal["enabled", "backfilling", "disabled"]
    facts: Literal["enabled", "backfilling", "disabled"]
    #: Gap counts by ``<layer>_<open|entered|discharged>``.
    gaps: dict[str, int] = Field(default_factory=dict)


class IdentityWorkCount(BaseModel):
    """Rows of one kind of identity work: still workable, or needing a release."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unparked: int = Field(ge=0)
    parked: int = Field(ge=0)


class IdentityRemaining(BaseModel):
    """D166 §10: every kind of work that keeps a deployment from being settled.

    Merge fact consolidation items, requested reversals and their repairs
    never park; ``parked`` is kept for a uniform shape.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    requests: IdentityWorkCount
    consolidation_items: IdentityWorkCount
    requested_reversals: IdentityWorkCount
    repairs: IdentityWorkCount


class IdentityGeneration(BaseModel):
    """D166 §4.1: the recorded target generation beside this process's own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The recorded target, or None before any setup recorded one.
    target: str | None
    #: When the target's seed completed; None while it is in progress.
    seeded_at: UTCDateTime | None
    this_process: str


class IdentityGuardRefusals(BaseModel):
    """D166 §8.3: current guard refusals, counted by the guard that refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hub: int = Field(ge=0)
    closure: int = Field(ge=0)


class IdentityConvergenceStatus(BaseModel):
    """D166: the identity work an operator watches (§10)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Requests waiting for an identity check, parked ones included.
    requests: int = Field(ge=0)
    #: Age in seconds of the oldest request, or None when the set is empty.
    oldest_request_age_s: float | None = Field(default=None, ge=0)
    remaining: IdentityRemaining
    #: Remaining rows per stable ``last_error_code``, for example an outage
    #: whose route does not serve the pinned release.
    error_codes: dict[str, int]
    generation: IdentityGeneration
    current_guard_refusals: IdentityGuardRefusals


class OperationalReport(BaseModel):
    """One coherent, deployment-scoped operational inspection snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment_id: UUID
    generated_at: UTCDateTime
    routes: tuple[PipelineRouteStatus, ...]
    dead_letters: DeadLetterReport
    poison_targets: PoisonTargetReport
    latest_projections: tuple[ProjectionSnapshotState, ...]
    currency: CurrencyLedgerAudit
    processing_layers: ProcessingLayersReport
    identity_convergence: IdentityConvergenceStatus


class DeadLetterReplayResult(BaseModel):
    """Authoritative route and due time after reopening one dead-letter row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    processing_id: UUID
    route: QueueRoute
    not_before: UTCDateTime
    attempts: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
