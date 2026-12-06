"""Typed values for the full-system LoCoMo protocol and historical artifacts."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import json
from typing import Annotated
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import JsonValue
from pydantic import model_serializer
from pydantic import model_validator
from pydantic import RootModel
from pydantic import SerializerFunctionWrapHandler

from benchmarks.locomo.corpus import CorpusPublication
from remember.models import ContextBundleV2 as RememberContextBundleV2
from remember.models import Envelope as RememberEnvelope
from remember.retrieval import ContextRetrievalBudget
from rememberstack.model import ContextBundleV2 as RememberstackContextBundleV2
from rememberstack.model import Envelope as RememberstackEnvelope
from rememberstack.model import PipelineReadinessReport
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ReasoningEffort
from rememberstack.model import StructuredResponseModel
from rememberstack.model import UTCDateTime

NonEmpty = Annotated[str, Field(min_length=1)]
Category = Literal[1, 2, 3, 4, 5]
RetainedCategory = Literal[1, 2, 3, 4]
Tier = Literal["smoke", "development", "publication"]
ProtocolKey = Literal["full-v49"]
ProtocolName = NonEmpty
SourceTimezoneBasis = Literal["assumed_utc"]
AnswerAgentModel = NonEmpty
JudgeModel = NonEmpty
FailureKind = Literal[
    "readiness", "tool", "reader", "judge", "accounting", "invalid_response", "missing"
]


class FrozenModel(BaseModel):
    """Strict immutable base for every durable benchmark boundary."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class LoCoMoTurn(FrozenModel):
    """One source dialogue turn."""

    speaker: NonEmpty
    dia_id: NonEmpty
    text: str
    blip_caption: str | None = None
    image_urls: tuple[str, ...] = ()
    image_query: str | None = None


class LoCoMoQuestion(FrozenModel):
    """One question with a positional ID stable against the pinned bytes."""

    item_id: NonEmpty
    sample_id: NonEmpty
    question: NonEmpty
    answer: str | None
    evidence: tuple[str, ...]
    category: Category


class LoCoMoSession(FrozenModel):
    """One timestamped conversation session."""

    ordinal: int = Field(ge=1)
    session_id: NonEmpty
    timestamp: NonEmpty
    source_modified_at: UTCDateTime
    source_timezone_basis: SourceTimezoneBasis
    turns: Annotated[tuple[LoCoMoTurn, ...], Field(min_length=1)]


class LoCoMoSample(FrozenModel):
    """One isolated LoCoMo conversation."""

    sample_id: NonEmpty
    speaker_a: NonEmpty
    speaker_b: NonEmpty
    sessions: Annotated[tuple[LoCoMoSession, ...], Field(min_length=1)]
    questions: Annotated[tuple[LoCoMoQuestion, ...], Field(min_length=1)]


class LoCoMoDataset(FrozenModel):
    """The ordered parsed dataset."""

    sha256: NonEmpty
    samples: Annotated[tuple[LoCoMoSample, ...], Field(min_length=1)]

    def question_map(self) -> dict[str, LoCoMoQuestion]:
        """Return the globally unique positional question map."""
        return {
            question.item_id: question
            for sample in self.samples
            for question in sample.questions
        }

    def sample_map(self) -> dict[str, LoCoMoSample]:
        """Return samples by official ID."""
        return {sample.sample_id: sample for sample in self.samples}


class QuestionManifest(FrozenModel):
    """One committed exact item selection."""

    version: Literal[1] = 1
    tier: Tier
    dataset_commit: NonEmpty
    dataset_sha256: NonEmpty
    item_ids: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    item_ids_sha256: NonEmpty


class ExecutionProfile(FrozenModel):
    """Complete non-secret execution policy for an explicitly configured run."""

    ingest_model_bindings: dict[str, str]
    ingest_component_versions: dict[str, str]
    ingest_environment: dict[str, str]
    chat_provider_only: tuple[str, ...]
    api_timeout_seconds: float = Field(gt=0)


class RetainedIngestionOrigin(FrozenModel):
    """Original paid processing behind a separately prepared serving execution."""

    sample_id: NonEmpty
    processing_revision: NonEmpty
    protocol_fingerprint: NonEmpty
    configuration_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    state_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class RunConfiguration(FrozenModel):
    """Immutable identity of one prepared benchmark run."""

    protocol_name: ProtocolName = "RS-LoCoMo-Full-v49"
    adapter_version: NonEmpty
    prepared_at: datetime
    repository_revision: NonEmpty
    dataset_path: NonEmpty
    dataset_commit: NonEmpty
    dataset_sha256: NonEmpty
    tier: Tier
    manifest_sha256: NonEmpty
    item_ids_sha256: NonEmpty
    documents_sha256: NonEmpty
    image_inputs_sha256: NonEmpty | None = None
    item_count: int = Field(ge=1)
    sample_ids: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    max_tool_calls_per_question: Literal[8] = 8
    max_agent_calls_per_question: Literal[9] = 9
    answer_reader_retry_budget: Literal[2] = 2
    api_timeout_seconds: float = Field(default=300.0, gt=0)
    knowledge_mode: Literal["not_composed"] = "not_composed"
    document_binding_generation: Literal["document-t0-v1", "document-t0-v2"] = (
        "document-t0-v1"
    )
    """``document-t0-v1`` through Full-v48; D167's Full-v49 pins ``document-t0-v2``."""
    answer_agent_model: AnswerAgentModel = "openai/gpt-6-luna"
    answer_agent_reasoning_effort: ReasoningEffort | None = "high"
    answer_word_cap: int | None = Field(default=None, ge=1)
    retrieval_budget: ContextRetrievalBudget = Field(
        default_factory=ContextRetrievalBudget
    )
    judge_model: JudgeModel = "openai/gpt-6-luna"
    judge_reasoning_effort: ReasoningEffort | None = "high"
    answer_agent_temperature: float | None = Field(default=0.0, ge=0, le=2)
    judge_temperature: float | None = Field(default=0.0, ge=0, le=2)
    judge_repetitions: Literal[1] = 1
    surface_manifest_hash: NonEmpty
    tool_catalog_sha256: NonEmpty
    answer_prompt_sha256: NonEmpty
    judge_prompt_sha256: NonEmpty
    answer_schema_sha256: NonEmpty
    judge_schema_sha256: NonEmpty
    protocol_fingerprint: NonEmpty
    execution_profile: ExecutionProfile | None = None
    retained_ingestion: RetainedIngestionOrigin | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    identity_settle_max_wait_s: int | None = Field(
        default=None, ge=1, exclude_if=lambda value: value is None
    )
    """The §5.1 settle step's pinned ``--max-wait-s``; absent before Full-v48."""


class PreparedDocument(FrozenModel):
    """One rendered session ready for public SDK ingestion."""

    sample_id: NonEmpty
    session_id: NonEmpty
    session_ordinal: int = Field(ge=1)
    timestamp: NonEmpty
    source_modified_at: UTCDateTime
    source_timezone_basis: SourceTimezoneBasis
    relative_path: NonEmpty
    filename: NonEmpty
    content_sha256: NonEmpty
    byte_size: int = Field(ge=0)
    source_kind: Literal["locomo"] = "locomo"
    source_ref: NonEmpty
    source_version_ref: NonEmpty


class IngestRecord(FrozenModel):
    """One successful public SDK ingestion response."""

    sample_id: NonEmpty
    session_id: NonEmpty
    source_ref: NonEmpty
    content_sha256: NonEmpty
    source_modified_at: UTCDateTime
    source_timezone_basis: SourceTimezoneBasis
    deployment_id: UUID
    doc_id: UUID
    version_id: UUID
    created: bool


class RetrievedClaim(FrozenModel):
    """One rank-preserving public evidence-grain result."""

    rank: int = Field(ge=1)
    claim_id: UUID
    doc_id: UUID
    chunk_id: UUID
    claim_text: str
    source_span: str
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    is_attributed: bool
    is_current_testimony: bool
    session_id: str | None = None


class BenchmarkFailure(FrozenModel):
    """A bounded, denominator-preserving per-item failure."""

    kind: FailureKind
    message: NonEmpty


class AnswerAgentStep(FrozenModel):
    """One bounded answer-agent decision: call a public read tool or finish.

    Tool arguments travel as `arguments_json` — one JSON object encoded as a
    string — because OpenAI-compatible strict mode requires every object in the
    schema to be closed (`additionalProperties: false` with enumerated
    properties), which makes a free-form arguments object unrepresentable: Azure
    rejects the schema outright with HTTP 400. A string field is
    strict-representable and carries arbitrary tool arguments.
    """

    action: Literal["tool", "answer"]
    tool_name: str | None = None
    arguments_json: str = "{}"
    answer: str | None = None

    def parsed_arguments(self) -> tuple[dict[str, object], str]:
        """Decode the first JSON object in `arguments_json`, with any trailing text.

        Lenient on trailing junk by design: at temperature 0 the answer model was
        observed appending a sentence period after the closing brace. The parse
        takes the first complete JSON value, requires it to be an object, and
        returns the leftover text so the caller can record it — syntax noise in
        the agent's tool-call envelope must not masquerade as a retrieval
        failure, but it must not vanish either.
        """
        return _parse_arguments_json(raw=self.arguments_json)

    @model_validator(mode="after")
    def require_one_action_shape(self) -> "AnswerAgentStep":
        """Make tool and answer decisions mutually exclusive and complete.

        `arguments_json` is not validated on answer steps: strict mode forces
        the field to be present on every step, so its content is meaningful only
        when a tool is called.
        """
        if self.action == "tool":
            if not self.tool_name or self.answer is not None:
                raise ValueError("a tool step requires tool_name and no answer")
            self.parsed_arguments()
        elif not self.answer or self.tool_name is not None:
            raise ValueError("an answer step requires only a non-empty answer")
        return self


def _parse_arguments_json(*, raw: str) -> tuple[dict[str, object], str]:
    """Decode the first JSON object in a tool-arguments string, keeping the rest."""
    stripped = raw.strip()
    if not stripped:
        return {}, ""
    decoded, end = json.JSONDecoder().raw_decode(stripped)
    if not isinstance(decoded, dict):
        raise ValueError("arguments_json must encode a JSON object")
    return decoded, stripped[end:].strip()


class ToolStep(FrozenModel):
    """The tool branch of a discriminated answer-agent step."""

    action: Literal["tool"]
    tool_name: NonEmpty
    arguments_json: str


class AnswerStep(FrozenModel):
    """The answer branch of a discriminated answer-agent step."""

    action: Literal["answer"]
    answer: NonEmpty


class DiscriminatedAnswerAgentStep(
    RootModel[Annotated[ToolStep | AnswerStep, Field(discriminator="action")]]
):
    """`AnswerAgentStep` as a two-branch union, for order-enforcing decoders.

    Same decision, same field names, same reading interface as
    `AnswerAgentStep`; only the JSON *shape* differs. Some constrained decoders
    (observed on Google's managed Gemma route, 2026-09-04) emit object keys in
    alphabetical order and demand every required key, so the flat step forces
    the model to fill `answer` before `tool_name`; the model then writes the
    tool name into `answer` and dead-ends on the missing key, padding
    whitespace until the output cap. A union whose branches each carry only the
    keys that branch needs has no key the model must invent, so it completes.
    Protocols pin whichever shape their answer model completes reliably; the
    prompt is unchanged because the key names are unchanged.
    """

    @property
    def action(self) -> Literal["tool", "answer"]:
        """The branch the model chose."""
        return self.root.action

    @property
    def tool_name(self) -> str | None:
        """The requested tool on a tool step; None on an answer step."""
        return self.root.tool_name if isinstance(self.root, ToolStep) else None

    @property
    def arguments_json(self) -> str:
        """The encoded tool arguments on a tool step; "{}" on an answer step."""
        return self.root.arguments_json if isinstance(self.root, ToolStep) else "{}"

    @property
    def answer(self) -> str | None:
        """The final answer on an answer step; None on a tool step."""
        return self.root.answer if isinstance(self.root, AnswerStep) else None

    def parsed_arguments(self) -> tuple[dict[str, object], str]:
        """Decode the tool arguments exactly as `AnswerAgentStep` does."""
        return _parse_arguments_json(raw=self.arguments_json)

    @model_validator(mode="after")
    def require_parseable_tool_arguments(self) -> "DiscriminatedAnswerAgentStep":
        """Reject a tool step whose arguments are not a JSON object up front."""
        if isinstance(self.root, ToolStep):
            self.parsed_arguments()
        return self


AnswerStepSchema = type[AnswerAgentStep] | type[DiscriminatedAnswerAgentStep]
"""The step shapes a protocol may pin; both expose the same reading interface."""


class ToolCallRecord(FrozenModel):
    """One public read call and its complete typed or JSON response."""

    name: NonEmpty
    arguments: dict[str, object]
    arguments_trailing: str = ""
    latency_ms: int = Field(ge=0)
    succeeded: bool = True
    response: Annotated[
        RememberEnvelope
        | RememberstackEnvelope
        | RememberContextBundleV2
        | RememberstackContextBundleV2
        | JsonValue,
        Field(union_mode="left_to_right"),
    ]


class JudgeOutput(FrozenModel):
    """The complete strict judge response."""

    label: Literal["CORRECT", "WRONG"]


class AnswerRecord(FrozenModel):
    """Bounded public-tool trace plus answer-agent outcome for one item."""

    item_id: NonEmpty
    sample_id: NonEmpty
    category: RetainedCategory
    question: NonEmpty
    gold_answer: str
    gold_evidence: tuple[str, ...]
    claims: tuple[RetrievedClaim, ...] = ()
    tool_calls: tuple[ToolCallRecord, ...] = ()
    dropped_by_hydration: int = Field(default=0, ge=0)
    retrieval_succeeded: bool
    retrieval_latency_ms: int = Field(ge=0)
    reader_called: bool
    agent_call_count: int = Field(default=0, ge=0)
    reader_attempts: int = Field(default=0, ge=0)
    first_step_retries: int = Field(default=0, ge=0)
    unknown_guard_retries: int = Field(default=0, ge=0)
    reader_latency_ms: int | None = Field(default=None, ge=0)
    generated_answer: str | None = None
    reader_usage: ProviderCallUsage | None = None
    failure: BenchmarkFailure | None = None

    @model_validator(mode="after")
    def require_answer_xor_failure(self) -> "AnswerRecord":
        """A terminal record is either a generated answer or a visible failure."""
        if (self.generated_answer is None) == (self.failure is None):
            raise ValueError("answer record requires exactly one of answer or failure")
        if self.generated_answer == "":
            raise ValueError("generated answer must be non-empty")
        if self.generated_answer is not None and not self.reader_called:
            raise ValueError("a generated answer requires a reader call")
        if self.reader_usage is not None and not self.reader_called:
            raise ValueError("reader usage requires a reader call")
        if self.reader_called != (self.agent_call_count > 0):
            raise ValueError("reader_called must match agent_call_count")
        if self.reader_attempts > self.agent_call_count:
            raise ValueError("reader attempts cannot exceed agent calls")
        if self.first_step_retries > self.agent_call_count:
            raise ValueError("first-step retries cannot exceed agent calls")
        if self.unknown_guard_retries > self.agent_call_count:
            raise ValueError("Unknown-guard retries cannot exceed agent calls")
        if self.generated_answer is not None and self.reader_attempts < 1:
            raise ValueError("a generated answer requires a reader attempt")
        return self


class JudgeRecord(FrozenModel):
    """One terminal judge result, including local wrongs for upstream failures."""

    item_id: NonEmpty
    label: Literal["CORRECT", "WRONG"]
    model_called: bool
    usage: ProviderCallUsage | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    failure: BenchmarkFailure | None = None

    @model_validator(mode="after")
    def usage_matches_call(self) -> "JudgeRecord":
        """Usage requires a call; a failed attempted call may have no usage."""
        if self.usage is not None and not self.model_called:
            raise ValueError("judge usage requires a model call")
        if self.failure is None and self.model_called and self.usage is None:
            raise ValueError("a successful judge call requires usage")
        return self


class MergedPair(FrozenModel):
    """One merge event: the survivor and the entity it absorbed."""

    survivor_id: UUID
    survivor: str
    absorbed_id: UUID
    absorbed: str
    decided_by: str
    reversed: bool


class GuardPair(FrozenModel):
    """One pair a hub or closure guard tripped on, and Jev's ``p_same``."""

    entity_id_low: UUID
    low: str
    entity_id_high: UUID
    high: str
    guard_kind: str
    p_same: float


class ProviderCalls(FrozenModel):
    """Provider calls of one ledger, stage and metering tier."""

    ledger: str
    stage: str
    tier: str
    calls: Annotated[int, Field(ge=0)]
    retried_attempt_calls: Annotated[int, Field(ge=0)]
    failed_calls: Annotated[int, Field(ge=0)]
    cost_usd: Decimal | None
    latency_ms_p50: float | None
    latency_ms_p95: float | None


class IdentitySnapshot(FrozenModel):
    """What ``identity_report.identity_report_sql`` prints for one deployment."""

    deployment_id: UUID
    active_entities: Annotated[int, Field(ge=0)]
    merged_entities: Annotated[int, Field(ge=0)]
    recognition_basis: dict[str, Annotated[int, Field(ge=0)]]
    merges: tuple[MergedPair, ...]
    guard_merged: tuple[GuardPair, ...]
    current_guard_refusals: tuple[GuardPair, ...]
    provider_calls: tuple[ProviderCalls, ...]


class IdentitySettlement(FrozenModel):
    """One sample's settled ``remember ops converge-identities`` report (§5.1).

    ``report`` is the command's JSON as printed and ``report_sha256`` the
    SHA-256 of those exact bytes. ``pre_settle`` and ``post_settle`` are the
    deployment's identity snapshots just before and just after the command
    (LoCoMo design §8.2).
    """

    report: dict[str, JsonValue]
    report_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    pre_settle: IdentitySnapshot
    post_settle: IdentitySnapshot


class RunState(BaseModel):
    """Atomically replaced mutable checkpoint for one immutable run."""

    model_config = ConfigDict(extra="forbid")

    protocol_name: ProtocolName
    protocol_fingerprint: NonEmpty
    ingests: dict[str, IngestRecord] = Field(default_factory=dict)
    preflight_usages: list[ProviderCallUsage] = Field(default_factory=list)
    corpus_publications: dict[str, tuple[CorpusPublication, ...]] = Field(
        default_factory=dict
    )
    corpus_inventories: dict[str, dict[str, str]] = Field(default_factory=dict)
    readiness: dict[str, PipelineReadinessReport] = Field(default_factory=dict)
    identity_settlements: dict[str, IdentitySettlement] = Field(default_factory=dict)
    answers: dict[str, AnswerRecord] = Field(default_factory=dict)
    judges: dict[str, JudgeRecord] = Field(default_factory=dict)
    interrupted_usages: list[ProviderCallUsage] = Field(default_factory=list)
    interrupted_answer_calls: int = Field(default=0, ge=0)
    interrupted_judge_calls: int = Field(default=0, ge=0)
    evaluator_cost_usd: Decimal = Field(default=Decimal(0), ge=Decimal(0))


class CategorySummary(FrozenModel):
    """One retained category's transparent numerator/denominator metrics."""

    category: RetainedCategory
    questions: int = Field(ge=0)
    judge_correct: int = Field(ge=0)
    judge_percent: float = Field(ge=0, le=100)
    official_f1: float = Field(ge=0, le=1)


class SessionDiagnosticSummary(FrozenModel):
    """Coarse session-grain retrieval diagnostic."""

    scorable_questions: int = Field(ge=0)
    malformed_evidence_fields: int = Field(ge=0)
    mean_session_recall: float = Field(ge=0, le=1)
    complete_session_success: float = Field(ge=0, le=1)
    warning: Literal[
        "session-grain diagnostic; envelope evidence only; not turn Recall@k"
    ] = "session-grain diagnostic; envelope evidence only; not turn Recall@k"


class RunSummary(FrozenModel):
    """Publication-ready local aggregate with no hidden denominator."""

    protocol_name: ProtocolName = "RS-LoCoMo-Full-v49"
    protocol_fingerprint: NonEmpty
    tier: Tier
    questions: int = Field(ge=1)
    judge_correct: int = Field(ge=0)
    judge_percent: float = Field(ge=0, le=100)
    official_f1: float = Field(ge=0, le=1)
    categories: tuple[CategorySummary, ...]
    session_diagnostic: SessionDiagnosticSummary
    failures: dict[str, int]
    answer_agent_calls: int = Field(ge=0)
    total_reader_retries: int = Field(ge=0)
    total_first_step_retries: int = Field(default=0, ge=0)
    total_unknown_guard_retries: int = Field(default=0, ge=0)
    judge_calls: int = Field(ge=0)
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    evaluator_cost_usd: Decimal = Field(ge=Decimal(0))
    ingestion_cost_source: Literal[
        "deployment cost ledger; not available through benchmark SDK"
    ] = "deployment cost ledger; not available through benchmark SDK"
    merged_run_count: int = Field(default=1, ge=1)
    missing_sample_ids: list[NonEmpty] = Field(default_factory=list)
    retained_ingestion_origins: tuple[RetainedIngestionOrigin, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    identity_settlements: dict[str, IdentitySettlement] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    """Each settled sample's settle report and identity snapshots (§5.1, §8.2)."""

    @model_serializer(mode="wrap")
    def omit_single_run_merge_fields(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        """Keep the pre-sharding single-run JSON representation byte-identical."""
        serialized: dict[str, object] = handler(self)
        if self.merged_run_count == 1:
            serialized.pop("merged_run_count", None)
            serialized.pop("missing_sample_ids", None)
        return serialized


class PreflightProbe(StructuredResponseModel):
    """Smallest possible structured reply proving the chat model answers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
