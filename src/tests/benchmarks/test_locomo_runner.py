"""Synthetic full-system tool-loop, readiness, cost, and denominator proofs."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
from types import ModuleType
from types import SimpleNamespace
from typing import Self
from typing import TypeVar
from uuid import UUID

from benchmarks.locomo import runner
from benchmarks.locomo.dataset import DATASET_COMMIT
from benchmarks.locomo.dataset import DATASET_SHA256
from benchmarks.locomo.dataset import item_ids_hash
from benchmarks.locomo.model import AnswerAgentStep
from benchmarks.locomo.model import AnswerRecord
from benchmarks.locomo.model import DiscriminatedAnswerAgentStep
from benchmarks.locomo.model import IdentitySettlement
from benchmarks.locomo.model import IdentitySnapshot
from benchmarks.locomo.model import IngestRecord
from benchmarks.locomo.model import JudgeOutput
from benchmarks.locomo.model import JudgeRecord
from benchmarks.locomo.model import LoCoMoDataset
from benchmarks.locomo.model import LoCoMoQuestion
from benchmarks.locomo.model import LoCoMoSample
from benchmarks.locomo.model import LoCoMoSession
from benchmarks.locomo.model import LoCoMoTurn
from benchmarks.locomo.model import ProtocolKey
from benchmarks.locomo.model import QuestionManifest
from benchmarks.locomo.model import RunConfiguration
from benchmarks.locomo.model import RunState
from benchmarks.locomo.model import ToolCallRecord
from benchmarks.locomo.protocol import ANSWER_AGENT_MODEL
from benchmarks.locomo.protocol import EXPECTED_DOCUMENT_BINDING_GENERATION
from benchmarks.locomo.protocol import EXPECTED_INGEST_COMPONENT_VERSIONS
from benchmarks.locomo.protocol import EXPECTED_INGEST_MODEL_BINDINGS
from benchmarks.locomo.protocol import EXPECTED_PIPELINE_STAGES
from benchmarks.locomo.protocol import EXPECTED_SURFACE_MANIFEST_HASH
from benchmarks.locomo.protocol import IDENTITY_SETTINGS
from benchmarks.locomo.protocol import JUDGE_MODEL
from benchmarks.locomo.protocol import PROTOCOL_NAME
from benchmarks.locomo.protocol import PROTOCOL_REGISTRY
from benchmarks.locomo.retrieval import answer_tool_catalog
from benchmarks.locomo.retrieval import assured_tool_catalog
from benchmarks.locomo.retrieval import P3Mount
from benchmarks.locomo.retrieval import tool_catalog_sha256
from benchmarks.locomo.runner import _answer_one
from benchmarks.locomo.runner import _judge_one
from benchmarks.locomo.runner import answer_sample
from benchmarks.locomo.runner import attest_sample
from benchmarks.locomo.runner import BenchmarkRunError
from benchmarks.locomo.runner import ExecutionGuardError
from benchmarks.locomo.runner import ingest_sample
from benchmarks.locomo.runner import judge_sample
from benchmarks.locomo.runner import preflight_provider
from benchmarks.locomo.runner import prepare_run
from benchmarks.locomo.runner import ProviderInfrastructureError
from benchmarks.locomo.runner import ProviderPreflightError
from benchmarks.locomo.runner import run_protocol
from benchmarks.locomo.runner import settle_sample
from benchmarks.locomo.runner import summarize_run
from benchmarks.locomo.runner import summarize_runs
import httpx
import pytest

from remember.client import MemoryClient
from remember.errors import MemoryApiError
from remember.retrieval import ContextRetrievalBudget
from rememberstack.adapters.openrouter import OpenRouterInvalidResponseError
from rememberstack.adapters.openrouter import OpenRouterProviderError
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.vertex import VertexAccessError
from rememberstack.adapters.vertex import VertexProviderError
from rememberstack.model import ChunkEvidenceResult
from rememberstack.model import current_temporal_scope
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.model import Envelope
from rememberstack.model import Freshness
from rememberstack.model import GeneratedResponse
from rememberstack.model import Grain
from rememberstack.model import ModelRequest
from rememberstack.model import ProviderCallUsage
from rememberstack.model import StructuredResponseModel
from rememberstack.model import ToolDescriptor
from rememberstack.ports import ModelProviderPort
from tests.benchmarks.corpus_support import publications
from tests.benchmarks.corpus_support import write_corpus

ResponseT = TypeVar("ResponseT", bound=StructuredResponseModel)


def _query_result_payload(**updates: object) -> dict[str, object]:
    """Return one complete synthetic QueryResult/v1 wire payload."""
    payload: dict[str, object] = {
        "contract": "QueryResult/v1",
        "request_id": "57000000-0000-0000-0000-000000000030",
        "deployment_id": "57000000-0000-0000-0000-000000000001",
        "surface_manifest_hash": EXPECTED_SURFACE_MANIFEST_HASH,
        "query_hash": "a" * 64,
        "limits": {
            "row_cap": 100,
            "byte_cap": 1_000_000,
            "statement_timeout_ms": 5_000,
            "analytical_tier": False,
        },
        "execution_started_at": "2026-08-07T00:00:00Z",
        "elapsed_ms": 1.0,
        "termination_reason": "completed",
    }
    payload.update(updates)
    return payload


def test_agent_calls_public_recipe_then_answers() -> None:
    client, raw_client = _memory_client()
    provider = FakeModelProvider(generate_router=_tool_then_answer)
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.retrieval_succeeded is True
    assert answer.generated_answer == "Prague"
    assert answer.agent_call_count == 2
    assert answer.first_step_retries == 0
    assert [call.name for call in answer.tool_calls] == ["claims_and_sources_context"]
    assert len(provider.generated_prompts) == 2


def test_unknown_after_identity_only_forces_one_content_read() -> None:
    """V17 mechanically rejects Unknown after identity-only metadata."""
    calls = 0

    def decide(prompt: str, type_name: str) -> dict[str, object]:
        nonlocal calls
        assert type_name == "AnswerAgentStep"
        calls += 1
        if calls == 1:
            return {
                "action": "tool",
                "tool_name": "resolve_entity",
                "arguments_json": '{"name":"Caroline"}',
                "answer": None,
            }
        if calls == 2:
            return {
                "action": "answer",
                "tool_name": None,
                "arguments_json": "{}",
                "answer": "Unknown",
            }
        if calls == 3:
            assert "GUARD FEEDBACK" in prompt
            return {
                "action": "tool",
                "tool_name": "claims_and_sources_context",
                "arguments_json": '{"query":"Caroline"}',
                "answer": None,
            }
        assert "GUARD FEEDBACK" not in prompt
        return {
            "action": "answer",
            "tool_name": None,
            "arguments_json": "{}",
            "answer": "Unknown",
        }

    client, raw_client = _memory_client()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=FakeModelProvider(generate_router=decide),
            tools=(_identity_tool(), _tool()),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.generated_answer == "Unknown"
    assert answer.agent_call_count == 4
    assert answer.reader_attempts == 2
    assert answer.unknown_guard_retries == 1
    assert [call.name for call in answer.tool_calls] == [
        "resolve_entity",
        "claims_and_sources_context",
    ]


def test_ablation_guard_requires_content_before_a_substantive_answer() -> None:
    """The optional experiment guard cannot score identity-only retrieval."""
    calls = 0

    def decide(prompt: str, type_name: str) -> dict[str, object]:
        nonlocal calls
        assert type_name == "AnswerAgentStep"
        calls += 1
        if calls == 1:
            return {
                "action": "tool",
                "tool_name": "resolve_entity",
                "arguments_json": '{"name":"Caroline"}',
                "answer": None,
            }
        if calls == 2:
            return {
                "action": "answer",
                "tool_name": None,
                "arguments_json": "{}",
                "answer": "Prague",
            }
        if calls == 3:
            assert "GUARD FEEDBACK" in prompt
            return {
                "action": "tool",
                "tool_name": "claims_and_sources_context",
                "arguments_json": '{"query":"Caroline Prague"}',
                "answer": None,
            }
        return {
            "action": "answer",
            "tool_name": None,
            "arguments_json": "{}",
            "answer": "Prague",
        }

    client, raw_client = _memory_client()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=FakeModelProvider(generate_router=decide),
            tools=(_identity_tool(), _tool()),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            require_content_before_answer=True,
        )
    finally:
        raw_client.close()

    assert answer.generated_answer == "Prague"
    assert answer.agent_call_count == 4
    assert answer.unknown_guard_retries == 0
    assert [call.name for call in answer.tool_calls] == [
        "resolve_entity",
        "claims_and_sources_context",
    ]


def test_unknown_guard_respects_the_ordinary_agent_call_cap() -> None:
    """A final guarded Unknown is retained when no ordinary call remains."""
    calls = 0

    def decide(_prompt: str, type_name: str) -> dict[str, object]:
        nonlocal calls
        assert type_name == "AnswerAgentStep"
        calls += 1
        if calls == 1:
            return {
                "action": "tool",
                "tool_name": "resolve_entity",
                "arguments_json": '{"name":"Caroline"}',
                "answer": None,
            }
        return {
            "action": "answer",
            "tool_name": None,
            "arguments_json": "{}",
            "answer": "Unknown.",
        }

    client, raw_client = _memory_client()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=FakeModelProvider(generate_router=decide),
            tools=(_identity_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=2,
            max_agent_calls_per_question=2,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.generated_answer == "Unknown."
    assert answer.reader_attempts == 1
    assert answer.unknown_guard_retries == 1
    assert answer.agent_call_count == 2


def test_agent_can_recover_from_rejected_sql_and_answer_from_open_query() -> None:
    """A normal exploratory 4xx is visible to the agent, not a forced zero."""
    calls = 0

    def decide(_prompt: str, type_name: str) -> dict[str, object]:
        nonlocal calls
        assert type_name == "AnswerAgentStep"
        calls += 1
        if calls == 1:
            return {
                "action": "tool",
                "tool_name": "query_sql",
                "arguments_json": '{"sql":"SELECT broken"}',
                "answer": None,
            }
        if calls == 2:
            return {
                "action": "tool",
                "tool_name": "query_sql",
                "arguments_json": '{"sql":"SELECT \'Prague\' AS answer"}',
                "answer": None,
            }
        return {
            "action": "answer",
            "tool_name": None,
            "arguments_json": "{}",
            "answer": "Prague",
        }

    def query(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["sql"] == "SELECT broken":
            return httpx.Response(
                200,
                json=_query_result_payload(
                    termination_reason="rejected",
                    error_code="parse_error",
                    error_message="SQL could not be parsed",
                ),
            )
        return httpx.Response(
            200,
            json=_query_result_payload(
                columns=[{"name": "answer", "type": "text", "nullable": False}],
                rows=[["Prague"]],
                termination_reason="completed",
                truncated=False,
            ),
        )

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(query)
    )
    client = MemoryClient(client=raw_client)
    tool = ToolDescriptor(
        name="query_sql",
        description="Run SQL",
        input_schema={"type": "object"},
        result_schema={"type": "object"},
        result_contract="QueryResult/v1",
        output_grain="exploratory_tabular",
        answer_intent="query_infrastructure",
    )
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=FakeModelProvider(generate_router=decide),
            tools=(tool,),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.generated_answer == "Prague"
    assert answer.retrieval_succeeded is True
    assert [call.succeeded for call in answer.tool_calls] == [False, True]
    rejected_response = answer.tool_calls[0].response
    assert isinstance(rejected_response, dict)
    assert rejected_response["contract"] == "QueryResult/v1"
    assert rejected_response["termination_reason"] == "rejected"
    assert rejected_response["error_code"] == "parse_error"
    assert rejected_response["error_message"] == "SQL could not be parsed"
    query_response = answer.tool_calls[1].response
    assert isinstance(query_response, dict)
    assert query_response["rows"] == [["Prague"]]


@pytest.mark.parametrize(
    ("status_code", "body"),
    (
        (
            200,
            _query_result_payload(
                termination_reason="rejected",
                error_code="quota_exceeded",
                error_message="query budget exhausted",
            ),
        ),
        (
            409,
            {"detail": {"code": "quota_exceeded", "message": "query budget exhausted"}},
        ),
        (404, {"detail": "query endpoint unavailable"}),
    ),
)
def test_query_transport_and_quota_failures_are_terminal(
    status_code: int, body: dict[str, object]
) -> None:
    """Quota failure never masquerades as retrieval or spends a correction call."""

    def decide(_prompt: str, type_name: str) -> dict[str, object]:
        assert type_name == "AnswerAgentStep"
        return {
            "action": "tool",
            "tool_name": "query_sql",
            "arguments_json": '{"sql":"SELECT 1"}',
            "answer": None,
        }

    raw_client = httpx.Client(
        base_url="http://memory.test",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(status_code, json=body)
        ),
    )
    try:
        answer = _answer_one(
            question=_question(),
            client=MemoryClient(client=raw_client),
            provider=FakeModelProvider(generate_router=decide),
            tools=(
                ToolDescriptor(
                    name="query_sql",
                    description="Run SQL",
                    input_schema={"type": "object"},
                    result_schema={"type": "object"},
                    result_contract="QueryResult/v1",
                    output_grain="exploratory_tabular",
                    answer_intent="query_infrastructure",
                ),
            ),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.generated_answer is None
    assert answer.failure is not None
    assert answer.failure.kind == "tool"
    assert answer.retrieval_succeeded is False
    assert answer.agent_call_count == 1
    assert len(answer.tool_calls) == 1
    assert answer.tool_calls[0].succeeded is False


def test_p3_io_failure_is_a_checkpointed_terminal_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mount failure scores one item zero without aborting the answer command."""

    def decide(_prompt: str, type_name: str) -> dict[str, object]:
        assert type_name == "AnswerAgentStep"
        return {
            "action": "tool",
            "tool_name": "p3_list",
            "arguments_json": "{}",
            "answer": None,
        }

    root = _published_p3(root=tmp_path)
    mount = P3Mount(root=root, publications=publications("test-v1"))
    original_iterdir = Path.iterdir

    def unreadable(path: Path):  # noqa: ANN202
        if path == root:
            raise OSError(f"private host path: {root}")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", unreadable)
    client, raw_client = _memory_client()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=FakeModelProvider(generate_router=decide),
            tools=tuple(
                tool for tool in answer_tool_catalog() if tool.name == "p3_list"
            ),
            p3=mount,
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "tool"
    assert answer.agent_call_count == 1
    assert answer.tool_calls[0].succeeded is False
    assert str(root) not in answer.failure.message


def test_missing_p3_mount_is_checkpointed_without_calling_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A required mount setup failure becomes one durable zero, not a run abort."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    client = MemoryClient(client=raw_client)
    provider = FakeModelProvider(generate_router=_tool_answer_and_judge)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        _record_settlement(run_dir=run_dir, sample_id="conv-test")
        answers = answer_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_questions=1,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            p3_root=tmp_path / "operator-private" / "missing",
            client=client,
            provider=provider,
        )
    finally:
        raw_client.close()

    assert len(answers) == 1
    assert answers[0].failure is not None
    assert answers[0].failure.kind == "tool"
    assert answers[0].agent_call_count == 0
    assert str(tmp_path) not in answers[0].failure.message
    assert provider.generated_prompts == []
    checkpoint = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert checkpoint.answers[answers[0].item_id] == answers[0]


def test_reader_retries_two_invalid_completions_then_succeeds() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal(0), invalid_reader_completions=2)
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is None
    assert answer.generated_answer == "Prague"
    assert answer.reader_attempts == 3
    assert answer.agent_call_count == 4
    assert provider.answer_calls == 4
    assert answer.reader_usage is not None
    assert answer.reader_usage.tokens_in == 40


def test_reader_fails_after_three_invalid_completions() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal(0), invalid_reader_completions=3)
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "reader"
    assert answer.failure.message == (
        "AnswerAgentStep: completion content is not JSON (synthetic)"
    )
    assert answer.reader_attempts == 3
    assert answer.agent_call_count == 4
    assert provider.answer_calls == 4


def test_reader_retry_stops_when_run_agent_call_budget_is_exhausted() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal(0), invalid_reader_completions=3)
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=3,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.message == (
        "AnswerAgentStep: completion content is not JSON (synthetic)"
    )
    assert answer.reader_attempts == 2
    assert answer.agent_call_count == 3
    assert provider.answer_calls == 3


def test_first_step_invalid_completion_retries_then_succeeds_within_budgets() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal("0.10"), invalid_first_step_completions=1)
    state = _run_state()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=3,
            max_evaluator_cost_usd=Decimal("1"),
            max_agent_calls_per_question=3,
        )
    finally:
        raw_client.close()

    assert answer.failure is None
    assert answer.generated_answer == "Prague"
    assert answer.reader_attempts == 1
    assert answer.first_step_retries == 1
    assert answer.agent_call_count == 3
    assert provider.answer_calls == 3
    assert state.evaluator_cost_usd == Decimal("0.30")
    assert answer.reader_usage is not None
    assert answer.reader_usage.tokens_in == 30


def test_first_step_invalid_completion_fails_after_shared_retry_budget() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal(0), invalid_first_step_completions=3)
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "reader"
    assert answer.failure.message == (
        "AnswerAgentStep: completion content is not JSON (synthetic)"
    )
    assert answer.reader_attempts == 0
    assert answer.first_step_retries == 2
    assert answer.agent_call_count == 3
    assert provider.answer_calls == 3


def test_first_step_provider_outage_is_not_retried() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal(0), first_step_provider_outage=True)
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "reader"
    assert answer.first_step_retries == 0
    assert answer.agent_call_count == 1
    assert provider.answer_calls == 1


@pytest.mark.parametrize("capacity", [False, True])
def test_provider_rejection_stops_without_an_answer_checkpoint(capacity: bool) -> None:
    client, raw_client = _memory_client()
    state = _run_state()
    provider = _UnavailableProvider(
        message="Flex processing is temporarily unavailable"
        if capacity
        else "OpenRouter /chat/completions returned 402: synthetic credits",
        retryable_unbilled=capacity,
    )
    try:
        with pytest.raises(ProviderInfrastructureError, match="unavailable"):
            _answer_one(
                question=_question(),
                client=client,
                provider=provider,
                tools=(_tool(),),
                doc_sessions={},
                state=state,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
            )
    finally:
        raw_client.close()

    assert state.answers == {}
    assert state.interrupted_answer_calls == 1
    assert state.interrupted_usages == []
    assert state.evaluator_cost_usd == 0


@pytest.mark.parametrize("capacity", [False, True])
def test_provider_rejection_stops_without_a_judge_checkpoint(capacity: bool) -> None:
    state = _run_state()
    with pytest.raises(ProviderInfrastructureError, match="unavailable"):
        _judge_one(
            question=_question(),
            answer=AnswerRecord(
                item_id="conv-test/qa/0000",
                sample_id="conv-test",
                category=4,
                question="Where?",
                gold_answer="Prague",
                gold_evidence=("D1:1",),
                retrieval_succeeded=True,
                retrieval_latency_ms=1,
                generated_answer="Prague",
                reader_called=True,
                agent_call_count=1,
                reader_attempts=1,
            ),
            provider=_UnavailableProvider(
                message="Flex processing is temporarily unavailable"
                if capacity
                else "OpenRouter /chat/completions returned 402: synthetic credits",
                retryable_unbilled=capacity,
            ),
            state=state,
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
        )

    assert state.judges == {}
    assert state.interrupted_judge_calls == 1
    assert state.interrupted_usages == []
    assert state.evaluator_cost_usd == 0


def test_retrieval_provider_outage_checkpoints_usage_then_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retrieval 503 pauses the question without losing paid agent usage."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    def outage_transport(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.startswith("/operations/"):
            return httpx.Response(503, json={"detail": "model provider unavailable"})
        return _run_transport(request)

    outage_raw = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(outage_transport)
    )
    outage_client = MemoryClient(client=outage_raw)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=outage_client,
            provider=_PreflightProvider(),
        )
        with pytest.raises(
            ProviderInfrastructureError, match="retrieval infrastructure unavailable"
        ):
            _record_settlement(run_dir=run_dir, sample_id="conv-test")
            answer_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_questions=1,
                max_agent_calls=10,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                p3_root=_published_p3(root=tmp_path),
                client=outage_client,
                provider=_CostProvider(cost=Decimal("0.01")),
            )
    finally:
        outage_raw.close()

    interrupted = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert interrupted.answers == {}
    assert interrupted.interrupted_answer_calls == 1
    assert len(interrupted.interrupted_usages) == 1
    assert interrupted.evaluator_cost_usd == Decimal("0.01")

    healthy_raw = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    healthy_client = MemoryClient(client=healthy_raw)
    try:
        _record_settlement(run_dir=run_dir, sample_id="conv-test")
        answers = answer_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_questions=1,
            max_agent_calls=10,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            p3_root=_published_p3(root=tmp_path),
            client=healthy_client,
            provider=_CostProvider(cost=Decimal("0.01")),
        )
    finally:
        healthy_raw.close()

    assert answers[0].generated_answer == "Prague"
    resumed = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert resumed.interrupted_answer_calls == 1
    assert resumed.evaluator_cost_usd == Decimal("0.03")
    summary = summarize_run(run_dir=run_dir)
    assert summary.answer_agent_calls == 3
    assert summary.tokens_in == 32


def test_answer_without_consulting_memory_is_rejected() -> None:
    client, raw_client = _memory_client()
    provider = FakeModelProvider(
        generate_payload={
            "action": "answer",
            "tool_name": None,
            "arguments_json": "{}",
            "answer": "Prague",
        }
    )
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "invalid_response"
    assert answer.agent_call_count == 1


@pytest.mark.parametrize(
    ("word_count", "answer_word_cap", "expected_failure"),
    ((30, None, None), (20, 20, None), (21, 20, "invalid_response")),
)
def test_answer_word_cap_is_optional_and_guarded_when_set(
    word_count: int, answer_word_cap: int | None, expected_failure: str | None
) -> None:
    answer_text = " ".join(f"word-{index}" for index in range(1, word_count + 1))

    def tool_then_sized_answer(prompt: str, type_name: str) -> dict[str, object]:
        step = _tool_then_answer(prompt, type_name)
        if step["action"] == "answer":
            step["answer"] = answer_text
        return step

    client, raw_client = _memory_client()
    provider = FakeModelProvider(generate_router=tool_then_sized_answer)
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            answer_word_cap=answer_word_cap,
        )
    finally:
        raw_client.close()

    if expected_failure is None:
        assert answer.failure is None
        assert answer.generated_answer == answer_text
    else:
        assert answer.failure is not None
        assert answer.failure.kind == expected_failure
        assert answer.failure.message == (
            f"answer agent exceeded the {answer_word_cap}-word answer limit"
        )


def test_agent_and_judge_share_one_run_absolute_cost_threshold() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal("0.30"))
    state = _run_state()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("0.60"),
        )
    finally:
        raw_client.close()

    assert state.evaluator_cost_usd == Decimal("0.60")
    with pytest.raises(ExecutionGuardError, match="reached run threshold"):
        _judge_one(
            question=_question(),
            answer=answer,
            provider=provider,
            state=state,
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("0.60"),
        )
    assert provider.models == [ANSWER_AGENT_MODEL, ANSWER_AGENT_MODEL]


def test_a_call_that_crosses_the_cost_threshold_is_recorded_then_stops() -> None:
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal("0.70"))
    state = _run_state()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("0.60"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "accounting"
    assert answer.reader_usage is not None
    assert answer.reader_usage.cost_usd == Decimal("0.70")
    assert state.evaluator_cost_usd == Decimal("0.70")
    assert provider.models == [ANSWER_AGENT_MODEL]


def test_tool_call_that_exactly_reaches_cost_threshold_is_terminal() -> None:
    """Billed work is returned as a record instead of being lost on the next loop."""
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal("0.30"))
    state = _run_state()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("0.30"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "accounting"
    assert answer.agent_call_count == 1
    assert answer.reader_usage is not None
    assert answer.reader_usage.cost_usd == Decimal("0.30")
    assert state.evaluator_cost_usd == Decimal("0.30")
    assert provider.models == [ANSWER_AGENT_MODEL]


def test_answer_and_judge_refuse_provider_resolved_model_drift() -> None:
    """Both Luna seats verify the model identity returned with billed usage."""
    client, raw_client = _memory_client()
    answer_provider = _CostProvider(
        cost=Decimal("0.01"), resolved_model="openai/not-luna"
    )
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=answer_provider,
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()
    assert answer.failure is not None
    assert answer.failure.kind == "accounting"
    assert "not-luna" in answer.failure.message
    assert answer_provider.requests[0].reasoning_effort == "high"

    judge_provider = _CostProvider(
        cost=Decimal("0.01"), resolved_model="openai/not-luna"
    )
    judge = _judge_one(
        question=_question(),
        answer=AnswerRecord(
            item_id="conv-test/qa/0000",
            sample_id="conv-test",
            category=4,
            question="Where?",
            gold_answer="Prague",
            gold_evidence=("D1:1",),
            retrieval_succeeded=True,
            retrieval_latency_ms=1,
            generated_answer="Prague",
            reader_called=True,
            agent_call_count=1,
            reader_attempts=1,
        ),
        provider=judge_provider,
        state=_run_state(),
        max_judge_calls=1,
        max_evaluator_cost_usd=Decimal("1"),
    )
    assert judge.failure is not None
    assert judge.failure.kind == "accounting"
    assert "not-luna" in judge.failure.message


def test_answer_persists_usage_when_provider_drifts_after_tool_call() -> None:
    """A later model drift remains a costed terminal result, not a lost run."""
    client, raw_client = _memory_client()
    provider = _CostProvider(cost=Decimal("0.01"), drift_answer_call=2)
    state = _run_state()
    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert answer.failure is not None
    assert answer.failure.kind == "accounting"
    assert "not-luna" in answer.failure.message
    assert answer.agent_call_count == 2
    assert answer.reader_usage is not None
    assert answer.reader_usage.model_name == ("mixed:openai/gpt-6-luna|openai/not-luna")
    assert answer.reader_usage.cost_usd == Decimal("0.02")
    assert state.evaluator_cost_usd == Decimal("0.02")


@pytest.mark.parametrize(
    (
        "protocol",
        "answer_agent_model",
        "judge_model",
        "reasoning_effort",
        "temperature",
        "invalid_first_step_completions",
        "invalid_reader_completions",
    ),
    (("full-v49", "openai/gpt-6-luna", "openai/gpt-6-luna", "high", 0.0, 0, 2),),
)
def test_staged_mock_run_uses_prepared_protocol_and_resumes(
    protocol: ProtocolKey,
    answer_agent_model: str,
    judge_model: str,
    reasoning_effort: str | None,
    temperature: float | None,
    invalid_first_step_completions: int,
    invalid_reader_completions: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(
        dataset_path=tmp_path / "synthetic.json",
        tier="smoke",
        output=run_dir,
        protocol=protocol,
    )
    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    client = MemoryClient(client=raw_client)
    preflight_provider = _PreflightProvider()
    provider = _CostProvider(
        cost=Decimal(0),
        invalid_first_step_completions=invalid_first_step_completions,
        invalid_reader_completions=invalid_reader_completions,
    )
    try:
        ingests = ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=preflight_provider,
        )
        _record_settlement(run_dir=run_dir, sample_id="conv-test")
        first_answers = answer_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_questions=1,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            p3_root=_published_p3(root=tmp_path),
            client=client,
            provider=provider,
        )
        _record_settlement(run_dir=run_dir, sample_id="conv-test")
        second_answers = answer_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_questions=1,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            p3_root=_published_p3(root=tmp_path),
            client=client,
            provider=provider,
        )
        first_judges = judge_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            provider=provider,
        )
        second_judges = judge_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            provider=provider,
        )
    finally:
        raw_client.close()

    assert len(ingests) == 1
    assert first_answers == second_answers
    assert first_judges == second_judges
    assert preflight_provider.models == [answer_agent_model]
    assert preflight_provider.requests[0].reasoning_effort == reasoning_effort
    assert preflight_provider.requests[0].temperature == temperature
    expected_answer_calls = (
        2 + invalid_first_step_completions + invalid_reader_completions
    )
    assert provider.models == [
        *([answer_agent_model] * expected_answer_calls),
        judge_model,
    ]
    answer_payloads = [
        request.model_dump(exclude_none=True)
        for request in provider.requests[:expected_answer_calls]
    ]
    assert [payload.get("reasoning_effort") for payload in answer_payloads] == (
        [reasoning_effort] * expected_answer_calls
    )
    assert all(
        "reasoning_effort" in request.model_fields_set
        for request in provider.requests[:expected_answer_calls]
    )
    assert provider.requests[expected_answer_calls].reasoning_effort == reasoning_effort
    assert (
        "reasoning_effort" in provider.requests[expected_answer_calls].model_fields_set
    )
    summary = summarize_run(run_dir=run_dir)
    assert summary.judge_correct == 1
    assert summary.official_f1 == 1
    assert summary.answer_agent_calls == expected_answer_calls
    assert summary.total_reader_retries == invalid_reader_completions
    assert summary.total_first_step_retries == invalid_first_step_completions


class _FakeLangfuseObservation:
    """Capture one fake observation's updates and end state."""

    def __init__(self, *, started: dict[str, object]) -> None:
        self.started = started
        self.updates: list[dict[str, object]] = []
        self.ended = False

    def update(self, **values: object) -> Self:
        self.updates.append(values)
        return self

    def end(self) -> Self:
        self.ended = True
        return self


class _FakeLangfuseContext:
    """Context manager for a fake root observation."""

    def __init__(self, *, observation: _FakeLangfuseObservation) -> None:
        self._observation = observation

    def __enter__(self) -> _FakeLangfuseObservation:
        return self._observation

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: object | None,
    ) -> None:
        del exception_type, exception, traceback
        self._observation.end()


class _FakeLangfuseClient:
    """Fake transport exposing the Langfuse tracing surface used by the shim."""

    def __init__(self) -> None:
        self.observations: list[_FakeLangfuseObservation] = []
        self.flushes = 0

    def create_trace_id(self, *, seed: str | None = None) -> str:
        return hashlib.sha256((seed or "").encode()).hexdigest()[:32]

    def start_as_current_observation(self, **values: object) -> _FakeLangfuseContext:
        observation = self._start(values=values)
        return _FakeLangfuseContext(observation=observation)

    def start_observation(self, **values: object) -> _FakeLangfuseObservation:
        return self._start(values=values)

    def flush(self) -> None:
        self.flushes += 1

    def _start(self, *, values: dict[str, object]) -> _FakeLangfuseObservation:
        observation = _FakeLangfuseObservation(started=values)
        self.observations.append(observation)
        return observation


def test_langfuse_fake_transport_is_observer_only_and_content_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Configured traces emit every call while persisted protocol output is identical."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    monkeypatch.setattr(runner, "_elapsed_ms", lambda _started: 1)
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delitem(sys.modules, "benchmarks.locomo.tracing", raising=False)
    monkeypatch.delitem(sys.modules, "langfuse", raising=False)

    plain_dir = tmp_path / "plain"
    traced_dir = tmp_path / "traced"
    for run_dir in (plain_dir, traced_dir):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )

    raw_clients: list[httpx.Client] = []

    def execute_run(*, run_dir: Path, provider: FakeModelProvider) -> None:
        raw_client = httpx.Client(
            base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
        )
        raw_clients.append(raw_client)
        client = MemoryClient(client=raw_client)
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        _record_settlement(run_dir=run_dir, sample_id="conv-test")
        answer_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_questions=1,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            p3_root=_published_p3(root=tmp_path),
            client=client,
            provider=provider,
        )
        judge_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            provider=provider,
        )

    try:
        execute_run(
            run_dir=plain_dir,
            provider=FakeModelProvider(generate_router=_private_tool_answer_and_judge),
        )
        immutable_before = {
            name: (traced_dir / name).read_bytes()
            for name in ("run.json", "manifest.json", "documents.json")
        }
        fake_client = _FakeLangfuseClient()
        constructor_calls: list[dict[str, object]] = []
        module = ModuleType("langfuse")

        def construct_langfuse(**values: object) -> _FakeLangfuseClient:
            constructor_calls.append(values)
            return fake_client

        module.Langfuse = construct_langfuse  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "langfuse", module)
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public-test-key")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "secret-test-key")
        monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.test")
        execute_run(
            run_dir=traced_dir,
            provider=FakeModelProvider(generate_router=_private_tool_answer_and_judge),
        )
    finally:
        for raw_client in raw_clients:
            raw_client.close()

    assert json.loads((plain_dir / "state.json").read_text()) == json.loads(
        (traced_dir / "state.json").read_text()
    )
    assert immutable_before == {
        name: (traced_dir / name).read_bytes() for name in immutable_before
    }
    assert len(constructor_calls) == 2
    assert fake_client.flushes == 2
    names = [observation.started["name"] for observation in fake_client.observations]
    assert names == [
        "locomo.answer",
        "locomo.answer-agent",
        "locomo.tool",
        "locomo.answer-agent",
        "locomo.judge",
        "locomo.judge",
    ]
    roots = [
        observation
        for observation in fake_client.observations
        if observation.started["name"] in {"locomo.answer", "locomo.judge"}
        and "trace_context" in observation.started
    ]
    assert len(roots) == 2
    assert roots[0].started["trace_context"] == roots[1].started["trace_context"]
    assert all(observation.ended for observation in fake_client.observations)
    wire = json.dumps(
        [
            {"started": observation.started, "updates": observation.updates}
            for observation in fake_client.observations
        ],
        sort_keys=True,
    )
    assert "Alpha lives in Prague." not in wire
    assert "PRIVATE_TOOL_ARGUMENT_BODY" not in wire
    assert "TOOL TRACE SO FAR" not in wire
    assert "Gold answer" not in wire
    assert '"question": "Where?"' in wire
    assert '"final_answer": "Prague"' in wire
    assert '"verdict": "CORRECT"' in wire
    assert '"usage_details"' in wire
    assert '"cost_details"' in wire


class _RaisingLangfuseObservation(_FakeLangfuseObservation):
    """Record cleanup attempts while raising from update and end."""

    def update(self, **values: object) -> Self:
        super().update(**values)
        raise RuntimeError("observation update unavailable")

    def end(self) -> Self:
        self.ended = True
        raise RuntimeError("observation end unavailable")


class _RaisingLangfuseClient(_FakeLangfuseClient):
    """Fail across start, finish, context cleanup, and flush lifecycle points."""

    def __init__(self) -> None:
        super().__init__()
        self.trace_ids = 0

    def create_trace_id(self, *, seed: str | None = None) -> str:
        self.trace_ids += 1
        if self.trace_ids > 1:
            raise RuntimeError("observation start unavailable")
        return super().create_trace_id(seed=seed)

    def flush(self) -> None:
        self.flushes += 1
        raise RuntimeError("observation flush unavailable")

    def _start(self, *, values: dict[str, object]) -> _FakeLangfuseObservation:
        observation = _RaisingLangfuseObservation(started=values)
        self.observations.append(observation)
        return observation


def test_raising_langfuse_lifecycle_cannot_change_outputs_or_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Answer/judge outputs and checkpoints ignore every observer failure."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    monkeypatch.setattr(runner, "_elapsed_ms", lambda _started: 1)
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delitem(sys.modules, "benchmarks.locomo.tracing", raising=False)
    monkeypatch.delitem(sys.modules, "langfuse", raising=False)

    plain_dir = tmp_path / "plain-errors"
    traced_dir = tmp_path / "traced-errors"
    for run_dir in (plain_dir, traced_dir):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )

    raw_clients: list[httpx.Client] = []

    def execute_run(*, run_dir: Path) -> tuple[tuple[object, ...], tuple[object, ...]]:
        raw_client = httpx.Client(
            base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
        )
        raw_clients.append(raw_client)
        client = MemoryClient(client=raw_client)
        provider = FakeModelProvider(generate_router=_private_tool_answer_and_judge)
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        _record_settlement(run_dir=run_dir, sample_id="conv-test")
        answers = answer_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_questions=1,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            p3_root=_published_p3(root=tmp_path),
            client=client,
            provider=provider,
        )
        judges = judge_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            provider=provider,
        )
        return answers, judges

    try:
        plain_outputs = execute_run(run_dir=plain_dir)
        raising_client = _RaisingLangfuseClient()
        module = ModuleType("langfuse")
        module.Langfuse = lambda **_: raising_client  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "langfuse", module)
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public-test-key")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "secret-test-key")
        monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.test")
        traced_outputs = execute_run(run_dir=traced_dir)
    finally:
        for raw_client in raw_clients:
            raw_client.close()

    assert traced_outputs == plain_outputs
    assert json.loads((traced_dir / "state.json").read_text()) == json.loads(
        (plain_dir / "state.json").read_text()
    )
    assert raising_client.flushes == 2
    assert raising_client.trace_ids == 2
    assert raising_client.observations
    assert all(observation.ended for observation in raising_client.observations)


def test_readiness_flag_cannot_hide_an_incomplete_pipeline_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The protocol verifies the report structure instead of trusting one bool."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    def incomplete_readiness(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/readiness":
            payload = _complete_readiness_payload()
            payload["versions"] = []
            return httpx.Response(200, json=payload)
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test",
        transport=httpx.MockTransport(incomplete_readiness),
    )
    client = MemoryClient(client=raw_client)
    provider = FakeModelProvider(generate_router=_tool_answer_and_judge)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        with pytest.raises(ExecutionGuardError, match="exact completed"):
            _record_settlement(run_dir=run_dir, sample_id="conv-test")
            answer_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_questions=1,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                p3_root=_published_p3(root=tmp_path),
                client=client,
                provider=provider,
            )
    finally:
        raw_client.close()

    assert provider.generated_prompts == []


@pytest.mark.parametrize(
    ("drift_kind", "message"),
    (
        ("pre_d163_manifest", "query surface"),
        ("operations", "canonical four-operation surface"),
        ("layers", "processing layers are not all enabled"),
    ),
)
def test_answer_refuses_non_current_query_surface_before_model_calls(
    drift_kind: str, message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A healthy deployment still cannot be scored under the wrong surface."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    clean_surface = True

    def drifted_surface(request: httpx.Request) -> httpx.Response:
        if (
            not clean_surface
            and drift_kind == "pre_d163_manifest"
            and request.url.path == "/query/space"
        ):
            # the surface Full-v47 pinned, before D163
            return httpx.Response(
                200,
                json={
                    "surface_manifest_hash": (
                        "8e526b54aca2bbac954a0b008156ff1ccb7bf498a9e1b384bd450ccd81b6301d"
                    )
                },
            )
        if (
            not clean_surface
            and drift_kind == "operations"
            and request.url.path == "/operations"
        ):
            return httpx.Response(200, json=[])
        if (
            not clean_surface
            and drift_kind == "layers"
            and request.url.path == "/processing-layers"
        ):
            return httpx.Response(200, json={"claims": "enabled", "facts": "disabled"})
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(drifted_surface)
    )
    client = MemoryClient(client=raw_client)
    provider = FakeModelProvider(generate_router=_tool_answer_and_judge)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        clean_surface = False
        with pytest.raises(ExecutionGuardError, match=message):
            _record_settlement(run_dir=run_dir, sample_id="conv-test")
            answer_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_questions=1,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                p3_root=_published_p3(root=tmp_path),
                client=client,
                provider=provider,
            )
    finally:
        raw_client.close()

    assert provider.generated_prompts == []


@pytest.mark.parametrize(
    ("drift_kind", "message"),
    (
        ("manifest", "query surface"),
        ("operations", "canonical four-operation surface"),
        ("layers", "processing layers are not all enabled"),
    ),
)
def test_ingest_refuses_non_current_query_surface_before_provider_or_upload(
    drift_kind: str, message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mismatched deployment costs nothing and receives no benchmark data."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    uploads = 0

    def drifted_surface(request: httpx.Request) -> httpx.Response:
        nonlocal uploads
        if request.url.path == "/ingest":
            uploads += 1
        if drift_kind == "manifest" and request.url.path == "/query/space":
            return httpx.Response(200, json={"surface_manifest_hash": "0" * 64})
        if drift_kind == "operations" and request.url.path == "/operations":
            return httpx.Response(200, json=[])
        if drift_kind == "layers" and request.url.path == "/processing-layers":
            return httpx.Response(
                200, json={"claims": "enabled", "facts": "backfilling"}
            )
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(drifted_surface)
    )
    client = MemoryClient(client=raw_client)
    provider = _PreflightProvider()
    try:
        with pytest.raises(ExecutionGuardError, match=message):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=provider,
            )
    finally:
        raw_client.close()

    assert provider.generate_calls == 0
    assert provider.embed_calls == 0
    assert uploads == 0


@pytest.mark.parametrize(
    ("binding", "drifted"),
    (
        ("claim_extraction", "openai/another-model"),
        # D167: another resolver identity is another protocol (design §8.2)
        ("resolver_version", "resolver-2026.11a"),
        ("t4_match_accept", "0.52"),
        ("entity_resolution", "openai/gpt-6-luna"),
    ),
)
def test_ingest_refuses_model_binding_drift_before_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binding: str, drifted: str
) -> None:
    """Current code with different ingest models or another recognition
    identity is not the prepared system."""

    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    uploads = 0

    def drifted_binding(request: httpx.Request) -> httpx.Response:
        nonlocal uploads
        if request.url.path == "/deployment":
            payload = _deployment_payload()
            payload["model_bindings"] = {
                **EXPECTED_INGEST_MODEL_BINDINGS,
                binding: drifted,
            }
            return httpx.Response(200, json=payload)
        if request.url.path == "/ingest":
            uploads += 1
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(drifted_binding)
    )
    try:
        with pytest.raises(ExecutionGuardError, match=binding):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=MemoryClient(client=raw_client),
                provider=_PreflightProvider(),
            )
    finally:
        raw_client.close()

    assert uploads == 0


@pytest.mark.parametrize("generation", (None, "document-t0-v1"))
def test_ingest_refuses_document_binding_generation_drift_before_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, generation: str | None
) -> None:
    """Full-v49 processes only under D167's ``document-t0-v2``: neither with
    document-local T0 disabled nor on a pre-D167 (v1) deployment."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    uploads = 0

    def disabled_binding(request: httpx.Request) -> httpx.Response:
        nonlocal uploads
        if request.url.path == "/deployment":
            payload = _deployment_payload()
            payload["document_binding_generation"] = generation
            return httpx.Response(200, json=payload)
        if request.url.path == "/ingest":
            uploads += 1
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(disabled_binding)
    )
    try:
        with pytest.raises(ExecutionGuardError, match="document binding generation"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=MemoryClient(client=raw_client),
                provider=_PreflightProvider(),
            )
    finally:
        raw_client.close()

    assert uploads == 0


def test_ingest_refuses_a_deduplicated_document_as_not_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A v10 run cannot reuse a version processed by an earlier run."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    def deduplicated_ingest(request: httpx.Request) -> httpx.Response:
        response = _run_transport(request)
        if request.method == "POST" and request.url.path == "/ingest":
            payload = response.json()
            payload["created"] = False
            return httpx.Response(200, json=payload)
        return response

    raw_client = httpx.Client(
        base_url="http://memory.test",
        transport=httpx.MockTransport(deduplicated_ingest),
    )
    client = MemoryClient(client=raw_client)
    try:
        with pytest.raises(ExecutionGuardError, match="deduplicated"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_PreflightProvider(),
            )
    finally:
        raw_client.close()

    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert state["ingests"] == {}


def test_answer_refuses_extra_live_documents_before_model_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the prepared sample may be visible in the deployment being scored."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    document_checks = 0

    def contaminated_deployment(request: httpx.Request) -> httpx.Response:
        nonlocal document_checks
        if request.method == "POST" and request.url.path == "/query/sql":
            document_checks += 1
            rows = (
                []
                if document_checks <= 2
                else [
                    [
                        "57000000-0000-0000-0000-000000000001",
                        f"{DATASET_COMMIT}/conv-test/D1",
                        "57000000-0000-0000-0000-000000000002",
                        "57000000-0000-0000-0000-000000000003",
                    ],
                    [
                        "57000000-0000-0000-0000-000000000001",
                        "unrelated/extra/document",
                        "57000000-0000-0000-0000-000000000004",
                        "57000000-0000-0000-0000-000000000005",
                    ],
                ]
            )
            return httpx.Response(200, json=_query_result_payload(rows=rows))
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test",
        transport=httpx.MockTransport(contaminated_deployment),
    )
    client = MemoryClient(client=raw_client)
    provider = FakeModelProvider(generate_router=_tool_answer_and_judge)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        with pytest.raises(ExecutionGuardError, match="checkpointed versions"):
            _record_settlement(run_dir=run_dir, sample_id="conv-test")
            answer_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_questions=1,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                p3_root=_published_p3(root=tmp_path),
                client=client,
                provider=provider,
            )
    finally:
        raw_client.close()

    assert provider.generated_prompts == []
    assert document_checks == 3


def test_ingest_attestation_uses_visible_version_before_readiness() -> None:
    """A durable upload is attestable before its ready pointer is published."""
    captured_sql = ""

    def visible_version(request: httpx.Request) -> httpx.Response:
        nonlocal captured_sql
        body = json.loads(request.content)
        captured_sql = body["sql"]
        return httpx.Response(
            200,
            json=_query_result_payload(
                rows=[
                    [
                        "57000000-0000-0000-0000-000000000001",
                        f"{DATASET_COMMIT}/conv-test/D1",
                        "57000000-0000-0000-0000-000000000002",
                        "57000000-0000-0000-0000-000000000003",
                    ]
                ]
            ),
        )

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(visible_version)
    )
    client = MemoryClient(client=raw_client)
    try:
        runner._require_exact_live_ingests(
            client=client,
            expected_surface_manifest_hash=EXPECTED_SURFACE_MANIFEST_HASH,
            expected=(
                IngestRecord(
                    sample_id="conv-test",
                    session_id="D1",
                    source_ref=f"{DATASET_COMMIT}/conv-test/D1",
                    content_sha256="a" * 64,
                    source_modified_at=datetime(2023, 5, 1, tzinfo=timezone.utc),
                    source_timezone_basis="assumed_utc",
                    deployment_id=UUID("57000000-0000-0000-0000-000000000001"),
                    doc_id=UUID("57000000-0000-0000-0000-000000000002"),
                    version_id=UUID("57000000-0000-0000-0000-000000000003"),
                    created=True,
                ),
            ),
        )
    finally:
        raw_client.close()

    assert "JOIN document_versions_visible AS v" in captured_sql
    assert "v.deployment_id = d.deployment_id" in captured_sql
    assert "v.doc_id = d.doc_id" in captured_sql
    assert "current_version_id" not in captured_sql


def test_missing_records_remain_in_full_manifest_denominator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    summary = summarize_run(run_dir=run_dir)

    assert summary.questions == 1
    assert summary.judge_correct == 0
    assert summary.official_f1 == 0
    assert summary.failures == {"missing_answer": 1, "missing_judge": 1}


def test_single_run_summary_json_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepared = prepare_run(
        dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
    )

    serialized = summarize_run(run_dir=run_dir).model_dump_json()

    assert serialized == (
        '{"protocol_name":"RS-LoCoMo-Full-v49","protocol_fingerprint":'
        f'"{prepared.protocol_fingerprint}",'
        '"tier":"smoke","questions":1,"judge_correct":0,"judge_percent":0.0,'
        '"official_f1":0.0,"categories":[{"category":1,"questions":0,'
        '"judge_correct":0,"judge_percent":0.0,"official_f1":0.0},{"category":2,'
        '"questions":0,"judge_correct":0,"judge_percent":0.0,"official_f1":0.0},'
        '{"category":3,"questions":0,"judge_correct":0,"judge_percent":0.0,'
        '"official_f1":0.0},{"category":4,"questions":1,"judge_correct":0,'
        '"judge_percent":0.0,"official_f1":0.0}],"session_diagnostic":'
        '{"scorable_questions":1,"malformed_evidence_fields":0,'
        '"mean_session_recall":0.0,"complete_session_success":0.0,'
        '"warning":"session-grain diagnostic; envelope evidence only; not turn '
        'Recall@k"},'
        '"failures":{"missing_answer":1,"missing_judge":1},'
        '"answer_agent_calls":0,"total_reader_retries":0,'
        '"total_first_step_retries":0,"total_unknown_guard_retries":0,'
        '"judge_calls":0,'
        '"tokens_in":0,"tokens_out":0,"evaluator_cost_usd":"0",'
        '"ingestion_cost_source":"deployment cost ledger; not available through '
        'benchmark SDK"}'
    )


def test_merge_rejects_protocol_fingerprint_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = _patch_two_sample_inputs(monkeypatch=monkeypatch)
    first = tmp_path / "first"
    second = tmp_path / "second"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=first)
    monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=second)
    _write_terminal_records(run_dir=first, questions=(questions[0],))
    _write_terminal_records(run_dir=second, questions=(questions[1],))

    with pytest.raises(BenchmarkRunError, match="protocol_fingerprint differs"):
        summarize_runs(run_dirs=(first, second))


def test_merge_rejects_overlapping_recorded_samples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = _patch_two_sample_inputs(monkeypatch=monkeypatch)
    first = tmp_path / "first"
    second = tmp_path / "second"
    for run_dir in (first, second):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )
        _write_terminal_records(run_dir=run_dir, questions=(questions[0],))

    with pytest.raises(BenchmarkRunError, match="overlapping sample 'conv-a'"):
        summarize_runs(run_dirs=(first, second))


def test_merge_recomputes_reference_single_run_from_combined_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = _patch_two_sample_inputs(monkeypatch=monkeypatch)
    first = tmp_path / "first"
    second = tmp_path / "second"
    reference_dir = tmp_path / "reference"
    for run_dir in (first, second, reference_dir):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )
    _write_terminal_records(run_dir=first, questions=(questions[0],))
    _write_terminal_records(run_dir=second, questions=(questions[1],))
    _write_terminal_records(run_dir=reference_dir, questions=questions)

    merged = summarize_runs(run_dirs=(first, second))
    reference = summarize_run(run_dir=reference_dir)

    excluded = {"merged_run_count", "missing_sample_ids"}
    assert merged.model_dump(exclude=excluded) == reference.model_dump(exclude=excluded)
    assert merged.merged_run_count == 2
    assert merged.missing_sample_ids == []


def test_merge_preserves_interrupted_call_accounting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = _patch_two_sample_inputs(monkeypatch=monkeypatch)
    first = tmp_path / "first"
    second = tmp_path / "second"
    for run_dir, question in zip((first, second), questions, strict=True):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )
        _write_terminal_records(run_dir=run_dir, questions=(question,))

    state = RunState.model_validate_json(
        (first / "state.json").read_text(encoding="utf-8")
    )
    interrupted = ProviderCallUsage(
        model_name=ANSWER_AGENT_MODEL,
        tokens_in=7,
        tokens_out=1,
        cost_usd=Decimal("0.005"),
        latency_ms=1,
    )
    state.interrupted_usages.append(interrupted)
    state.interrupted_answer_calls += 1
    state.evaluator_cost_usd += interrupted.cost_usd
    runner._save_state(run_dir=first, state=state)  # noqa: SLF001

    merged = summarize_runs(run_dirs=(first, second))

    assert merged.answer_agent_calls == 3
    assert merged.tokens_in == 38
    assert merged.evaluator_cost_usd == Decimal("0.065")


def test_merge_preserves_ingests_for_chunk_session_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chunk-only retrieval keeps its source-session mapping after shard merge."""
    questions = _patch_two_sample_inputs(monkeypatch=monkeypatch)
    first = tmp_path / "first"
    second = tmp_path / "second"
    for run_dir, question in zip((first, second), questions, strict=True):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )
        _write_terminal_records(run_dir=run_dir, questions=(question,))

    state = RunState.model_validate_json(
        (first / "state.json").read_text(encoding="utf-8")
    )
    doc_id = UUID("57000000-0000-0000-0000-000000000010")
    version_id = UUID("57000000-0000-0000-0000-000000000011")
    source_ref = f"{DATASET_COMMIT}/conv-a/D1"
    source_time = datetime(2023, 5, 1, 13, tzinfo=timezone.utc)
    state.ingests[source_ref] = IngestRecord(
        sample_id="conv-a",
        session_id="D1",
        source_ref=source_ref,
        content_sha256=next(
            document.content_sha256
            for document in runner._load_run(run_dir=first).documents  # noqa: SLF001
            if document.source_ref == source_ref
        ),
        source_modified_at=source_time,
        source_timezone_basis="assumed_utc",
        deployment_id=UUID("57000000-0000-0000-0000-000000000001"),
        doc_id=doc_id,
        version_id=version_id,
        created=True,
    )
    answer = state.answers[questions[0].item_id]
    state.answers[questions[0].item_id] = answer.model_copy(
        update={
            "tool_calls": (
                ToolCallRecord(
                    name="claims_and_sources_context",
                    arguments={"query": "Where?"},
                    latency_ms=1,
                    response=Envelope(
                        grain=Grain.EVIDENCE,
                        temporal_scope=current_temporal_scope(evaluated_at=source_time),
                        chunks=(
                            ChunkEvidenceResult(
                                chunk_id=UUID("57000000-0000-0000-0000-000000000012"),
                                doc_id=doc_id,
                                version_id=version_id,
                                representation_id=UUID(
                                    "57000000-0000-0000-0000-000000000013"
                                ),
                                chunk_text="Evidence for conv-a.",
                                char_start=0,
                                char_end=20,
                                section_role="body",
                                source_kind="locomo",
                                source_modified_at=source_time,
                            ),
                        ),
                        freshness=Freshness(pg_live_ts=source_time),
                    ),
                ),
            )
        }
    )
    (first / "state.json").write_text(state.model_dump_json(), encoding="utf-8")

    merged = summarize_runs(run_dirs=(first, second))

    assert merged.session_diagnostic.mean_session_recall == 0.5
    assert merged.session_diagnostic.complete_session_success == 0.5


def test_merge_lists_manifest_samples_without_any_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = _patch_two_sample_inputs(monkeypatch=monkeypatch)
    first = tmp_path / "first"
    empty = tmp_path / "empty"
    for run_dir in (first, empty):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )
    _write_terminal_records(run_dir=first, questions=(questions[0],))

    summary = summarize_runs(run_dirs=(first, empty))

    assert summary.missing_sample_ids == ["conv-b"]
    serialized = json.loads(summary.model_dump_json())
    assert serialized["merged_run_count"] == 2
    assert serialized["missing_sample_ids"] == ["conv-b"]


def test_prepared_protocol_pins_current_surface_and_luna(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"

    prepared = prepare_run(
        dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
    )

    assert prepared.protocol_name == "RS-LoCoMo-Full-v49"
    assert prepared.answer_agent_model == "openai/gpt-6-luna"
    assert prepared.answer_agent_reasoning_effort == "high"
    assert prepared.answer_reader_retry_budget == 2
    assert prepared.surface_manifest_hash == EXPECTED_SURFACE_MANIFEST_HASH
    assert prepared.tool_catalog_sha256 == tool_catalog_sha256()

    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert (state.protocol_name, state.protocol_fingerprint) == (
        prepared.protocol_name,
        prepared.protocol_fingerprint,
    )
    assert summarize_run(run_dir=run_dir).protocol_name == prepared.protocol_name

    identity = prepared.model_dump(
        mode="json", exclude={"prepared_at", "dataset_path", "protocol_fingerprint"}
    )
    for field, changed_value in (
        ("answer_reader_retry_budget", 1),
        ("surface_manifest_hash", "0" * 64),
        ("tool_catalog_sha256", "1" * 64),
        ("answer_word_cap", 20),
    ):
        changed = {**identity, field: changed_value}
        assert runner._canonical_hash(changed) != prepared.protocol_fingerprint


def test_protocol_mutation_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    run_path = run_dir / "run.json"
    payload = json.loads(run_path.read_text(encoding="utf-8"))
    payload["answer_prompt_sha256"] = "0" * 64
    run_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(BenchmarkRunError, match="fingerprint"):
        summarize_run(run_dir=run_dir)


def test_recorded_run_preserves_identity_before_retrieval_budget_was_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Historical comparisons hash recorded fields without inventing new inputs."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "recorded"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    run_path = run_dir / "run.json"
    payload = json.loads(run_path.read_text())
    del payload["retrieval_budget"]
    payload["adapter_version"] = "recorded-before-configurable-retrieval"
    identity = {
        key: value
        for key, value in payload.items()
        if key not in {"prepared_at", "dataset_path", "protocol_fingerprint"}
    }
    payload["protocol_fingerprint"] = runner._canonical_hash(identity)
    run_path.write_text(json.dumps(payload))
    state_path = run_dir / "state.json"
    state = json.loads(state_path.read_text())
    state["protocol_fingerprint"] = payload["protocol_fingerprint"]
    state_path.write_text(json.dumps(state))

    assert (
        runner.load_recorded_run(run_dir=run_dir).configuration.protocol_fingerprint
        == (payload["protocol_fingerprint"])
    )
    assert (
        summarize_run(run_dir=run_dir).protocol_fingerprint
        == payload["protocol_fingerprint"]
    )
    with pytest.raises(BenchmarkRunError, match="adapter version"):
        runner._load_run(run_dir=run_dir)


def test_remote_stage_requires_explicit_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    client, raw_client = _memory_client()
    try:
        with pytest.raises(ExecutionGuardError, match="--execute"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=False,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_PreflightProvider(),
            )
    finally:
        raw_client.close()


def _memory_client() -> tuple[MemoryClient, httpx.Client]:
    raw = httpx.Client(
        base_url="http://memory.test",
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(200, json=_empty_envelope().model_dump(mode="json"))
                if request.url.path.startswith("/operations/")
                else httpx.Response(404, text="unexpected")
            )
        ),
    )
    return MemoryClient(client=raw), raw


def _empty_envelope() -> Envelope:
    evaluated_at = datetime(2026, 7, 23, tzinfo=timezone.utc)
    return Envelope(
        grain=Grain.EVIDENCE,
        temporal_scope=current_temporal_scope(evaluated_at=evaluated_at),
        freshness=Freshness(pg_live_ts=evaluated_at),
    )


def _tool() -> ToolDescriptor:
    return ToolDescriptor(
        name="claims_and_sources_context",
        description="What sources asserted",
        input_schema={"type": "object"},
        result_schema={"type": "object"},
        result_contract="envelope",
        output_grain="evidence",
        answer_intent="assertion_history",
    )


def _identity_tool() -> ToolDescriptor:
    """Return the identity-only assured operation used by v17 guard proofs."""
    return ToolDescriptor(
        name="resolve_entity",
        description="Resolve one entity name",
        input_schema={"type": "object"},
        result_schema={"type": "object"},
        result_contract="envelope",
        output_grain="entity_identity",
        answer_intent="identity_resolution",
    )


def _tool_then_answer(prompt: str, type_name: str) -> dict[str, object]:
    assert type_name == "AnswerAgentStep"
    if "TOOL TRACE SO FAR:\n[]" in prompt:
        return {
            "action": "tool",
            "tool_name": "claims_and_sources_context",
            "arguments_json": '{"query": "Where?"}',
            "answer": None,
        }
    return {
        "action": "answer",
        "tool_name": None,
        "arguments_json": "{}",
        "answer": "Prague",
    }


def _tool_answer_and_judge(prompt: str, type_name: str) -> dict[str, object]:
    if type_name == "JudgeOutput":
        return {"label": "CORRECT"}
    return _tool_then_answer(prompt, type_name)


def _private_tool_answer_and_judge(prompt: str, type_name: str) -> dict[str, object]:
    """Use a sentinel argument body that tracing must summarize, never copy."""
    if type_name == "JudgeOutput":
        return {"label": "CORRECT"}
    if "TOOL TRACE SO FAR:\n[]" in prompt:
        return {
            "action": "tool",
            "tool_name": "claims_and_sources_context",
            "arguments_json": '{"query": "PRIVATE_TOOL_ARGUMENT_BODY"}',
            "answer": None,
        }
    return {
        "action": "answer",
        "tool_name": None,
        "arguments_json": "{}",
        "answer": "Prague",
    }


def _question() -> LoCoMoQuestion:
    return LoCoMoQuestion(
        item_id="conv-test/qa/0000",
        sample_id="conv-test",
        question="Where?",
        answer="Prague",
        evidence=("D1:1",),
        category=4,
    )


class _PreflightProvider:
    """Minimal provider that only answers the pre-ingest connectivity probe."""

    def __init__(
        self,
        *,
        fail: bool = False,
        resolved_model: str | None = None,
        cost: Decimal = Decimal(0),
    ) -> None:
        """Optionally simulate an unusable credential."""
        self.fail = fail
        self.resolved_model = resolved_model
        self.cost = cost
        self.embed_calls = 0
        self.generate_calls = 0
        self.models: list[str] = []
        self.requests: list[ModelRequest] = []

    def generate(
        self, *, request: ModelRequest, response_type: type[ResponseT]
    ) -> GeneratedResponse[ResponseT]:
        """Return the tiny structured probe answer."""
        self.generate_calls += 1
        self.models.append(request.model)
        self.requests.append(request)
        if self.fail:
            raise OpenRouterProviderError("OpenRouter /chat/completions returned 401")
        return GeneratedResponse(
            output=response_type.model_validate({"ok": True}),
            usage=ProviderCallUsage(
                model_name=self.resolved_model or request.model,
                tokens_in=1,
                tokens_out=1,
                cost_usd=self.cost,
                latency_ms=1,
            ),
        )

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        """Return one zero vector so the embedding path is exercised."""
        self.embed_calls += 1
        return EmbeddingResponse(
            vectors=((0.0,),),
            usage=ProviderCallUsage(
                model_name=request.model,
                tokens_in=1,
                tokens_out=0,
                cost_usd=self.cost,
                latency_ms=1,
            ),
        )


class _CostProvider:
    """Structured provider with exact non-zero usage for shared-ledger tests."""

    def __init__(
        self,
        *,
        cost: Decimal,
        invalid_reader_completions: int = 0,
        invalid_first_step_completions: int = 0,
        first_step_provider_outage: bool = False,
        resolved_model: str | None = None,
        drift_answer_call: int | None = None,
    ) -> None:
        self.cost = cost
        self.invalid_reader_completions = invalid_reader_completions
        self.invalid_first_step_completions = invalid_first_step_completions
        self.first_step_provider_outage = first_step_provider_outage
        self.resolved_model = resolved_model
        self.drift_answer_call = drift_answer_call
        self.models: list[str] = []
        self.requests: list[ModelRequest] = []
        self.answer_calls = 0
        self.first_step_invalid_calls = 0
        self.reader_invalid_calls = 0

    def generate(
        self, *, request: ModelRequest, response_type: type[ResponseT]
    ) -> GeneratedResponse[ResponseT]:
        self.models.append(request.model)
        self.requests.append(request)
        if response_type is AnswerAgentStep:
            self.answer_calls += 1
            empty_trace = "TOOL TRACE SO FAR:\n[]" in request.prompt
            if self.first_step_provider_outage and self.answer_calls == 1:
                raise OpenRouterProviderError(
                    "OpenRouter /chat/completions returned 503 (synthetic)"
                )
            invalid_first_step = (
                empty_trace
                and self.first_step_invalid_calls < self.invalid_first_step_completions
            )
            invalid_reader = (
                not empty_trace
                and self.reader_invalid_calls < self.invalid_reader_completions
            )
            if invalid_first_step or invalid_reader:
                if invalid_first_step:
                    self.first_step_invalid_calls += 1
                else:
                    self.reader_invalid_calls += 1
                raise OpenRouterInvalidResponseError(
                    "AnswerAgentStep: completion content is not JSON (synthetic)",
                    usage=ProviderCallUsage(
                        model_name=self.resolved_model or request.model,
                        tokens_in=10,
                        tokens_out=1,
                        cost_usd=self.cost,
                        latency_ms=1,
                    ),
                )
            payload = (
                {
                    "action": "tool",
                    "tool_name": "claims_and_sources_context",
                    "arguments_json": '{"query": "Where?"}',
                    "answer": None,
                }
                if empty_trace
                else {
                    "action": "answer",
                    "tool_name": None,
                    "arguments_json": "{}",
                    "answer": "Prague",
                }
            )
        elif response_type is JudgeOutput:
            payload = {"label": "CORRECT"}
        else:  # pragma: no cover
            raise AssertionError(response_type)
        return GeneratedResponse(
            output=response_type.model_validate(payload),
            usage=ProviderCallUsage(
                model_name=(
                    "openai/not-luna"
                    if response_type is AnswerAgentStep
                    and self.answer_calls == self.drift_answer_call
                    else self.resolved_model or request.model
                ),
                tokens_in=10,
                tokens_out=1,
                cost_usd=self.cost,
                latency_ms=1,
            ),
        )

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        raise AssertionError(f"unexpected embed call: {request.model}")


class _UnavailableProvider:
    """Provider that fails before returning any reported usage."""

    def __init__(self, *, message: str, retryable_unbilled: bool = False) -> None:
        self.message = message
        self.retryable_unbilled = retryable_unbilled

    def generate(
        self, *, request: ModelRequest, response_type: type[ResponseT]
    ) -> GeneratedResponse[ResponseT]:
        del request, response_type
        raise OpenRouterProviderError(
            self.message, retryable_unbilled=self.retryable_unbilled
        )

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        raise AssertionError(f"unexpected embed call: {request.model}")


def _settle_report(**updates: object) -> bytes:
    """A ``remember ops converge-identities --until-settled`` report (§5.1)."""
    generation = IDENTITY_SETTINGS.generation()
    report: dict[str, object] = {
        "runs": 2,
        "merges": 1,
        "cannot_links": 3,
        "jev_calls": 12,
        "cost_usd": 0.0004,
        "verdicts": {"merged": 1, "pair_different": 3},
        "current_guard_refusals": {"hub": 0, "closure": 0},
        "generation": {
            "target": generation,
            "seeded_at": "2026-12-06T10:00:00+00:00",
            "this_process": generation,
        },
        "remaining": {"unparked": 0, "parked": 0},
        "settled": True,
        "stopped_because": None,
        **updates,
    }
    return json.dumps(report, sort_keys=True).encode()


_SNAPSHOT_DEPLOYMENT = "57000000-0000-0000-0000-000000000001"
"""The deployment ``_ingested_run`` ingests ``conv-test`` into."""


def _identity_snapshot(**updates: object) -> dict[str, object]:
    """An ``identity-report-sql`` result as psql prints it (design §8.2)."""
    joanna, jo = (
        "57000000-0000-0000-0000-00000000000a",
        "57000000-0000-0000-0000-00000000000b",
    )
    return {
        "deployment_id": _SNAPSHOT_DEPLOYMENT,
        "active_entities": 9,
        "merged_entities": 1,
        "recognition_basis": {"t4_match": 3, "mint_no_candidates": 7},
        "merges": [
            {
                "survivor_id": joanna,
                "survivor": "Joanna",
                "absorbed_id": jo,
                "absorbed": "Jo",
                "decided_by": "auto",
                "reversed": False,
            }
        ],
        "guard_merged": [],
        "current_guard_refusals": [],
        "provider_calls": [
            {
                "ledger": "worker",
                "stage": "normalize_relations",
                "tier": "T4_small",
                "calls": 3,
                "retried_attempt_calls": 1,
                "failed_calls": 0,
                "cost_usd": 0.0003,
                "latency_ms_p50": 410.0,
                "latency_ms_p95": 820.5,
            }
        ],
        **updates,
    }


def _snapshot_files(
    *, directory: Path, pre: dict[str, object], post: dict[str, object]
) -> tuple[Path, Path]:
    """Write the pre- and post-settle snapshots as the operator's psql would."""
    paths = (directory / "pre-settle.json", directory / "post-settle.json")
    for path, snapshot in zip(paths, (pre, post), strict=True):
        path.write_text(json.dumps(snapshot) + "\n", encoding="utf-8")
    return paths


def _record_settlement(*, run_dir: Path, sample_id: str) -> None:
    """Checkpoint a settled identity report, as the settle command does."""
    path = run_dir / "state.json"
    state = RunState.model_validate_json(path.read_text(encoding="utf-8"))
    raw = _settle_report()
    state.identity_settlements[sample_id] = IdentitySettlement(
        report=json.loads(raw),
        report_sha256=hashlib.sha256(raw).hexdigest(),
        pre_settle=IdentitySnapshot.model_validate(
            _identity_snapshot(active_entities=10, merged_entities=0, merges=[])
        ),
        post_settle=IdentitySnapshot.model_validate(_identity_snapshot()),
    )
    path.write_text(state.model_dump_json(), encoding="utf-8")


def _run_state() -> RunState:
    return RunState(
        protocol_name=PROTOCOL_NAME, protocol_fingerprint="synthetic-test-fingerprint"
    )


def _patch_prepared_inputs(*, monkeypatch: pytest.MonkeyPatch) -> None:
    dataset = _synthetic_dataset()
    item_ids = ("conv-test/qa/0000",)
    manifest = QuestionManifest(
        tier="smoke",
        dataset_commit=DATASET_COMMIT,
        dataset_sha256=DATASET_SHA256,
        item_ids=item_ids,
        item_ids_sha256=item_ids_hash(item_ids=item_ids),
    )
    monkeypatch.setattr(runner, "load_dataset", lambda _path: dataset)
    monkeypatch.setattr(runner, "load_manifest", lambda _tier: manifest)
    monkeypatch.setattr(runner, "_repository_revision", lambda: "a" * 40)
    monkeypatch.setattr(runner, "_repository_dirty", lambda: False)


def _patch_two_sample_inputs(
    *, monkeypatch: pytest.MonkeyPatch
) -> tuple[LoCoMoQuestion, LoCoMoQuestion]:
    questions = (
        LoCoMoQuestion(
            item_id="conv-a/qa/0000",
            sample_id="conv-a",
            question="Where?",
            answer="Prague",
            evidence=("D1:1",),
            category=1,
        ),
        LoCoMoQuestion(
            item_id="conv-b/qa/0000",
            sample_id="conv-b",
            question="Who?",
            answer="Beta",
            evidence=("D1:1",),
            category=4,
        ),
    )
    samples = tuple(
        LoCoMoSample(
            sample_id=question.sample_id,
            speaker_a="Alpha",
            speaker_b="Beta",
            sessions=(
                LoCoMoSession(
                    ordinal=1,
                    session_id="D1",
                    timestamp="1:00 pm on 1 May, 2023",
                    source_modified_at=datetime(2023, 5, 1, 13, tzinfo=timezone.utc),
                    source_timezone_basis="assumed_utc",
                    turns=(
                        LoCoMoTurn(
                            speaker="Alpha",
                            dia_id="D1:1",
                            text=f"Evidence for {question.sample_id}.",
                        ),
                    ),
                ),
            ),
            questions=(question,),
        )
        for question in questions
    )
    dataset = LoCoMoDataset(sha256=DATASET_SHA256, samples=samples)
    item_ids = tuple(question.item_id for question in questions)
    manifest = QuestionManifest(
        tier="smoke",
        dataset_commit=DATASET_COMMIT,
        dataset_sha256=DATASET_SHA256,
        item_ids=item_ids,
        item_ids_sha256=item_ids_hash(item_ids=item_ids),
    )
    monkeypatch.setattr(runner, "load_dataset", lambda _path: dataset)
    monkeypatch.setattr(runner, "load_manifest", lambda _tier: manifest)
    monkeypatch.setattr(runner, "_repository_revision", lambda: "a" * 40)
    monkeypatch.setattr(runner, "_repository_dirty", lambda: False)
    return questions


def _write_terminal_records(
    *, run_dir: Path, questions: tuple[LoCoMoQuestion, ...]
) -> None:
    answers: dict[str, AnswerRecord] = {}
    judges: dict[str, JudgeRecord] = {}
    cost = Decimal(0)
    for question in questions:
        prediction = question.answer if question.sample_id == "conv-a" else "wrong"
        answer_usage = ProviderCallUsage(
            model_name=ANSWER_AGENT_MODEL,
            tokens_in=10 if question.sample_id == "conv-a" else 11,
            tokens_out=2,
            cost_usd=Decimal("0.01"),
            latency_ms=1,
        )
        judge_usage = ProviderCallUsage(
            model_name=JUDGE_MODEL,
            tokens_in=5,
            tokens_out=1,
            cost_usd=Decimal("0.02"),
            latency_ms=1,
        )
        answers[question.item_id] = AnswerRecord(
            item_id=question.item_id,
            sample_id=question.sample_id,
            category=1 if question.category == 1 else 4,
            question=question.question,
            gold_answer=question.answer or "",
            gold_evidence=question.evidence,
            retrieval_succeeded=True,
            retrieval_latency_ms=1,
            reader_called=True,
            agent_call_count=1,
            reader_attempts=1,
            reader_latency_ms=1,
            generated_answer=prediction,
            reader_usage=answer_usage,
        )
        judges[question.item_id] = JudgeRecord(
            item_id=question.item_id,
            label="CORRECT" if prediction == question.answer else "WRONG",
            model_called=True,
            usage=judge_usage,
            latency_ms=1,
        )
        cost += answer_usage.cost_usd + judge_usage.cost_usd
    configuration = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    state = RunState(
        protocol_name=configuration["protocol_name"],
        protocol_fingerprint=configuration["protocol_fingerprint"],
        answers=answers,
        judges=judges,
        evaluator_cost_usd=cost,
    )
    (run_dir / "state.json").write_text(state.model_dump_json(), encoding="utf-8")


def _synthetic_dataset() -> LoCoMoDataset:
    question = _question()
    session = LoCoMoSession(
        ordinal=1,
        session_id="D1",
        timestamp="1:00 pm on 1 May, 2023",
        source_modified_at=datetime(2023, 5, 1, 13, tzinfo=timezone.utc),
        source_timezone_basis="assumed_utc",
        turns=(
            LoCoMoTurn(speaker="Alpha", dia_id="D1:1", text="Alpha lives in Prague."),
        ),
    )
    return LoCoMoDataset(
        sha256=DATASET_SHA256,
        samples=(
            LoCoMoSample(
                sample_id="conv-test",
                speaker_a="Alpha",
                speaker_b="Beta",
                sessions=(session,),
                questions=(question,),
            ),
        ),
    )


def _deployment_payload(*, build_revision: str = "a" * 40) -> dict[str, object]:
    """Provenance the deployment reports before any work is submitted."""
    return {
        "build_revision": build_revision,
        "model_bindings": dict(EXPECTED_INGEST_MODEL_BINDINGS),
        "document_binding_generation": EXPECTED_DOCUMENT_BINDING_GENERATION,
    }


def _run_transport(request: httpx.Request) -> httpx.Response:
    if request.method == "GET" and request.url.path == "/deployment":
        return httpx.Response(200, json=_deployment_payload())
    if request.method == "POST" and request.url.path == "/ingest":
        return httpx.Response(
            200,
            json={
                "deployment_id": str(UUID("57000000-0000-0000-0000-000000000001")),
                "doc_id": str(UUID("57000000-0000-0000-0000-000000000002")),
                "version_id": str(UUID("57000000-0000-0000-0000-000000000003")),
                "content_hash": hashlib.sha256(request.content).hexdigest(),
                "created": True,
                "mime": "text/markdown",
                "title": None,
                "versioning_mode": "snapshot",
            },
        )
    if request.method == "POST" and request.url.path == "/documents/search":
        publication = publications("test-v1")[0]
        return httpx.Response(
            200,
            json={
                "documents": [
                    {
                        "doc_id": str(publication.doc_id),
                        "version_id": str(publication.version_id),
                        "representation_id": str(publication.representation_id),
                        "version_no": 1,
                        "status": "ready",
                        "family": "markdown",
                        "p3_path": publication.path,
                        "served_version": True,
                    }
                ],
                "as_of": "2026-07-23T12:00:00Z",
            },
        )
    if request.method == "POST" and request.url.path == "/readiness":
        return httpx.Response(200, json=_complete_readiness_payload())
    if request.method == "GET" and request.url.path == "/processing-layers":
        return httpx.Response(200, json={"claims": "enabled", "facts": "enabled"})
    if request.method == "GET" and request.url.path == "/operations":
        return httpx.Response(
            200, json=[tool.model_dump(mode="json") for tool in _stock_tools()]
        )
    if request.method == "GET" and request.url.path == "/query/space":
        return httpx.Response(
            200, json={"surface_manifest_hash": EXPECTED_SURFACE_MANIFEST_HASH}
        )
    if request.method == "POST" and request.url.path == "/query/sql":
        body = json.loads(request.content)
        rows = (
            []
            if body["max_rows"] == 1
            else [
                [
                    "57000000-0000-0000-0000-000000000001",
                    f"{DATASET_COMMIT}/conv-test/D1",
                    "57000000-0000-0000-0000-000000000002",
                    "57000000-0000-0000-0000-000000000003",
                ]
            ]
        )
        return httpx.Response(200, json=_query_result_payload(rows=rows))
    if request.method == "POST" and request.url.path.startswith("/operations/"):
        return httpx.Response(200, json=_empty_envelope().model_dump(mode="json"))
    return httpx.Response(404, text="unexpected synthetic request")


def _complete_readiness_payload() -> dict[str, object]:
    timestamp = "2026-07-23T12:00:00Z"
    return {
        "ready": True,
        "versions": [
            {
                "version_id": "57000000-0000-0000-0000-000000000003",
                "ready": True,
                "stages": [
                    {
                        "stage": stage,
                        "component_version": EXPECTED_INGEST_COMPONENT_VERSIONS[stage],
                        "status": "succeeded",
                        "finished_at": timestamp,
                    }
                    for stage in EXPECTED_PIPELINE_STAGES
                ],
            }
        ],
        "capabilities": {
            capability: {
                "required": True,
                "ready": True,
                "checked_at": timestamp,
                "reason": "ready",
                **(
                    {"version": "test-v1", "built_at": None, "published_at": None}
                    if capability == "p3"
                    else {}
                ),
            }
            for capability in ("pipeline", "p1", "live_graph", "p3")
        },
        "document_binding_generation": EXPECTED_DOCUMENT_BINDING_GENERATION,
        "model_bindings": dict(EXPECTED_INGEST_MODEL_BINDINGS),
        # Must equal the revision the tests prepare with, or the serving-revision
        # guard rejects the run.
        "build_revision": "a" * 40,
    }


def _stock_tools() -> tuple[ToolDescriptor, ...]:
    return assured_tool_catalog()


def _published_p3(*, root: Path) -> Path:
    """Create the smallest mount matching the synthetic readiness payload."""
    p3 = root / "p3"
    p3.mkdir(exist_ok=True)
    write_corpus(p3, "test-v1")
    (p3 / "llms.txt").write_text("# Synthetic P3\n", encoding="utf-8")
    return p3


def test_ingest_forwards_and_records_assumed_utc_session_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The LoCoMo wall time reaches E0 as explicit, auditable UTC metadata."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    observed_source_times: list[str] = []

    def capture_ingest(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/ingest":
            observed_source_times.append(request.url.params["source_modified_at"])
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(capture_ingest)
    )
    client = MemoryClient(client=raw_client)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
    finally:
        raw_client.close()

    documents = json.loads((run_dir / "documents.json").read_text(encoding="utf-8"))
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    ingest = next(iter(state["ingests"].values()))
    assert observed_source_times == ["2023-05-01T13:00:00+00:00"]
    assert documents[0]["source_modified_at"] == "2023-05-01T13:00:00Z"
    assert documents[0]["source_timezone_basis"] == "assumed_utc"
    assert ingest["source_modified_at"] == "2023-05-01T13:00:00Z"
    assert ingest["source_timezone_basis"] == "assumed_utc"

    ingest["source_modified_at"] = "2023-05-02T13:00:00Z"
    (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(BenchmarkRunError, match="ingest state changed"):
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )


def test_partial_ingest_resumes_only_from_exact_checkpointed_versions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stopped upload resumes from its own first durable lineage and version."""
    dataset = _synthetic_dataset()
    first_sample = dataset.samples[0]
    second_session = LoCoMoSession(
        ordinal=2,
        session_id="D2",
        timestamp="2:00 pm on 2 May, 2023",
        source_modified_at=datetime(2023, 5, 2, 14, tzinfo=timezone.utc),
        source_timezone_basis="assumed_utc",
        turns=(LoCoMoTurn(speaker="Beta", dia_id="D2:1", text="Beta visits Prague."),),
    )
    two_session_dataset = dataset.model_copy(
        update={
            "samples": (
                first_sample.model_copy(
                    update={"sessions": (*first_sample.sessions, second_session)}
                ),
            )
        }
    )
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    monkeypatch.setattr(runner, "load_dataset", lambda _path: two_session_dataset)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    deployment_id = UUID("57000000-0000-0000-0000-000000000001")
    live: list[list[str]] = []
    ingest_attempts = 0
    document_checks = 0

    def interrupted_transport(request: httpx.Request) -> httpx.Response:
        nonlocal ingest_attempts
        nonlocal document_checks
        if request.method == "POST" and request.url.path == "/query/sql":
            document_checks += 1
            return httpx.Response(
                200,
                json=_query_result_payload(
                    rows=sorted(live, key=lambda row: (row[1], row[2]))
                ),
            )
        if request.method == "POST" and request.url.path == "/ingest":
            ingest_attempts += 1
            if ingest_attempts == 2:
                return httpx.Response(503, json={"detail": "synthetic interruption"})
            ordinal = len(live) + 1
            doc_id = UUID(f"57000000-0000-0000-0000-{ordinal * 2:012d}")
            version_id = UUID(f"57000000-0000-0000-0000-{ordinal * 2 + 1:012d}")
            source_ref = request.url.params["source_ref"]
            live.append([str(deployment_id), source_ref, str(doc_id), str(version_id)])
            return httpx.Response(
                200,
                json={
                    "deployment_id": str(deployment_id),
                    "doc_id": str(doc_id),
                    "version_id": str(version_id),
                    "content_hash": hashlib.sha256(request.content).hexdigest(),
                    "created": True,
                    "mime": "text/markdown",
                    "title": None,
                    "versioning_mode": "snapshot",
                },
            )
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test",
        transport=httpx.MockTransport(interrupted_transport),
    )
    client = MemoryClient(client=raw_client)
    try:
        with pytest.raises(MemoryApiError, match="synthetic interruption"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=2,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_PreflightProvider(),
            )
        ingests = ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=2,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
    finally:
        raw_client.close()

    assert len(ingests) == 2
    assert ingest_attempts == 3
    assert document_checks == 5
    assert len(live) == 2


def test_preflight_failure_stops_before_any_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unusable credential must fail before documents reach the deployment.

    Ingest makes no provider calls, so without this the run uploads everything
    and only discovers the problem when stages dead-letter one retry budget at a
    time, which reads like partial progress rather than a misconfiguration.
    """
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    client = MemoryClient(client=raw_client)
    provider = _PreflightProvider(fail=True)
    try:
        with pytest.raises(ProviderPreflightError, match="chat model"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=provider,
            )
    finally:
        raw_client.close()
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert state["ingests"] == {}


def test_preflight_usage_is_checkpointed_in_the_shared_cost_ledger(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Both successful probes survive in state before document processing."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    client = MemoryClient(client=raw_client)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(cost=Decimal("0.01")),
        )
    finally:
        raw_client.close()

    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert len(state.preflight_usages) == 2
    assert state.evaluator_cost_usd == Decimal("0.02")


def test_preflight_cost_cap_stops_before_the_next_probe_or_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A paid chat probe at the cap prevents embedding and ingestion."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    uploads = 0

    def count_uploads(request: httpx.Request) -> httpx.Response:
        nonlocal uploads
        if request.method == "POST" and request.url.path == "/ingest":
            uploads += 1
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(count_uploads)
    )
    client = MemoryClient(client=raw_client)
    provider = _PreflightProvider(cost=Decimal("0.10"))
    try:
        with pytest.raises(ExecutionGuardError, match="reached run threshold"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("0.10"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=provider,
            )
    finally:
        raw_client.close()

    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert len(state.preflight_usages) == 1
    assert state.evaluator_cost_usd == Decimal("0.10")
    assert provider.generate_calls == 1
    assert provider.embed_calls == 0
    assert uploads == 0


def test_preflight_refuses_a_provider_resolved_to_another_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A model alias cannot silently change the model seat being measured."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    client = MemoryClient(client=raw_client)
    try:
        with pytest.raises(ProviderPreflightError, match="not the pinned"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_PreflightProvider(resolved_model="openai/not-luna"),
            )
    finally:
        raw_client.close()


def test_serving_revision_mismatch_is_refused_before_processing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Work is never processed by an image built from other code.

    Checking only at answer time would leave a hole: process under the wrong
    image, fail, rebuild without re-ingesting, and the answer stage then passes
    over data produced by code that is no longer running.
    """
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    def other_revision(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/deployment":
            return httpx.Response(
                200, json=_deployment_payload(build_revision="b" * 40)
            )
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(other_revision)
    )
    client = MemoryClient(client=raw_client)
    try:
        with pytest.raises(ExecutionGuardError, match="ingest time"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_PreflightProvider(),
            )
    finally:
        raw_client.close()
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert state["ingests"] == {}


def test_unstamped_image_is_refused_rather_than_assumed_to_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An image with no revision stamp is unknown provenance, not agreement."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    def unstamped(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/deployment":
            return httpx.Response(200, json=_deployment_payload(build_revision=""))
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(unstamped)
    )
    client = MemoryClient(client=raw_client)
    try:
        with pytest.raises(ExecutionGuardError, match="did not report a build"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_PreflightProvider(),
            )
    finally:
        raw_client.close()


def test_answer_rechecks_revision_after_a_clean_ingest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Swapping the image between ingest and answer is still caught."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    def drifting(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/readiness":
            payload = _complete_readiness_payload()
            payload["build_revision"] = "c" * 40
            return httpx.Response(200, json=payload)
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(drifting)
    )
    client = MemoryClient(client=raw_client)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        with pytest.raises(ExecutionGuardError, match="answer time"):
            _record_settlement(run_dir=run_dir, sample_id="conv-test")
            answer_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_questions=1,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                p3_root=_published_p3(root=tmp_path),
                client=client,
                provider=_CostProvider(cost=Decimal("0.001")),
            )
    finally:
        raw_client.close()


def test_answer_refuses_changed_version_under_the_same_source_ref(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A familiar source name cannot hide different current document bytes."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    def changed_version(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/query/sql":
            body = json.loads(request.content)
            if body["max_rows"] != 1:
                return httpx.Response(
                    200,
                    json=_query_result_payload(
                        rows=[
                            [
                                "57000000-0000-0000-0000-000000000001",
                                f"{DATASET_COMMIT}/conv-test/D1",
                                "57000000-0000-0000-0000-000000000002",
                                "57000000-0000-0000-0000-000000000099",
                            ]
                        ]
                    ),
                )
        return _run_transport(request)

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(changed_version)
    )
    client = MemoryClient(client=raw_client)
    try:
        ingest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        with pytest.raises(ExecutionGuardError, match="checkpointed versions"):
            _record_settlement(run_dir=run_dir, sample_id="conv-test")
            answer_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_questions=1,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                p3_root=_published_p3(root=tmp_path),
                client=client,
                provider=_CostProvider(cost=Decimal(0)),
            )
    finally:
        raw_client.close()


def test_preflight_rejects_a_reachable_but_unusable_chat_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A schema-valid ok=false answer is a failure, not a successful probe.

    The transport works and the response parses, so only an explicit check
    distinguishes "the provider answered" from "the provider can serve this run".
    """
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)

    class _RefusingProvider(_PreflightProvider):
        def generate(
            self, *, request: ModelRequest, response_type: type[ResponseT]
        ) -> GeneratedResponse[ResponseT]:
            """Answer the probe successfully but report itself unusable."""
            return GeneratedResponse(
                output=response_type.model_validate({"ok": False}),
                usage=ProviderCallUsage(
                    model_name=request.model,
                    tokens_in=1,
                    tokens_out=1,
                    cost_usd=Decimal("0"),
                    latency_ms=1,
                ),
            )

    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    client = MemoryClient(client=raw_client)
    try:
        with pytest.raises(ProviderPreflightError, match="ok=false"):
            ingest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_RefusingProvider(),
            )
    finally:
        raw_client.close()
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert state["ingests"] == {}


class _RaisingProvider:
    """Provider whose every generation raises one prepared error."""

    def __init__(self, *, error: Exception) -> None:
        self.error = error

    def generate(
        self, *, request: ModelRequest, response_type: type[ResponseT]
    ) -> GeneratedResponse[ResponseT]:
        del request, response_type
        raise self.error

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        raise AssertionError(f"unexpected embed call: {request.model}")


def test_vertex_access_loss_stops_without_an_answer_checkpoint() -> None:
    """A revoked federation or disabled API must halt, exactly like empty credit."""
    client, raw_client = _memory_client()
    state = _run_state()
    provider = _RaisingProvider(
        error=VertexAccessError(
            "Vertex /chat/completions returned 403: PERMISSION_DENIED"
        )
    )
    try:
        with pytest.raises(
            ProviderInfrastructureError, match="Vertex access unavailable"
        ):
            _answer_one(
                question=_question(),
                client=client,
                provider=provider,
                tools=(_tool(),),
                doc_sessions={},
                state=state,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
            )
    finally:
        raw_client.close()

    assert state.answers == {}
    assert state.interrupted_answer_calls == 1
    assert state.interrupted_usages == []
    assert state.evaluator_cost_usd == 0


def test_vertex_access_loss_stops_without_a_judge_checkpoint() -> None:
    state = _run_state()
    with pytest.raises(ProviderInfrastructureError, match="Vertex access unavailable"):
        _judge_one(
            question=_question(),
            answer=AnswerRecord(
                item_id="conv-test/qa/0000",
                sample_id="conv-test",
                category=4,
                question="Where?",
                gold_answer="Prague",
                gold_evidence=("D1:1",),
                retrieval_succeeded=True,
                retrieval_latency_ms=1,
                generated_answer="Prague",
                reader_called=True,
                agent_call_count=1,
                reader_attempts=1,
            ),
            provider=_RaisingProvider(
                error=VertexAccessError(
                    "Vertex /chat/completions returned 403: PERMISSION_DENIED"
                )
            ),
            state=state,
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
        )

    assert state.judges == {}
    assert state.interrupted_judge_calls == 1
    assert state.evaluator_cost_usd == 0


def test_vertex_throttling_is_one_failed_answer_not_a_stopped_run() -> None:
    """Ordinary Vertex failures keep the OpenRouter contract: no retry, one record."""
    client, raw_client = _memory_client()
    state = _run_state()
    try:
        record = _answer_one(
            question=_question(),
            client=client,
            provider=_RaisingProvider(
                error=VertexProviderError(
                    "Vertex /chat/completions returned 429: RESOURCE_EXHAUSTED"
                )
            ),
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
        )
    finally:
        raw_client.close()

    assert record.failure is not None
    assert record.failure.kind == "reader"
    assert "returned 429" in record.failure.message
    assert record.agent_call_count == 1
    assert state.interrupted_answer_calls == 0


def test_preflight_reports_a_vertex_access_failure_as_unusable() -> None:
    """The pre-ingest probe surfaces a bad federated identity in seconds."""
    recorded: list[ProviderCallUsage] = []

    with pytest.raises(ProviderPreflightError, match="is not usable"):
        preflight_provider(
            provider=_RaisingProvider(
                error=VertexAccessError(
                    "Vertex /chat/completions returned 403: SERVICE_DISABLED"
                )
            ),
            embedding_model="qwen/qwen3-embedding-8b",
            before_call=lambda: None,
            record_usage=recorded.append,
            answer_agent_model="google/gemma-4-26b-a4b-it-maas",
        )
    assert recorded == []


def test_run_protocol_resolves_the_prepared_variant(tmp_path: Path) -> None:
    """The CLI composes providers from the frozen choice, not from ambient env."""
    protocol = PROTOCOL_REGISTRY["full-v49"]
    configuration = RunConfiguration(
        protocol_name=protocol.name,
        adapter_version="synthetic",
        prepared_at=datetime(2026, 9, 4, tzinfo=timezone.utc),
        repository_revision="deadbeef",
        dataset_path="/data/locomo10.json",
        dataset_commit="commit",
        dataset_sha256="dataset",
        tier="smoke",
        manifest_sha256="manifest",
        item_ids_sha256="items",
        documents_sha256="documents",
        item_count=1,
        sample_ids=("conv-1",),
        answer_agent_model=protocol.answer_agent_model,
        surface_manifest_hash="surface",
        tool_catalog_sha256="tools",
        answer_prompt_sha256="answer-prompt",
        judge_prompt_sha256="judge-prompt",
        answer_schema_sha256="answer-schema",
        judge_schema_sha256="judge-schema",
        protocol_fingerprint="fingerprint",
    )
    (tmp_path / "run.json").write_text(
        configuration.model_dump_json(), encoding="utf-8"
    )

    resolved = run_protocol(run_dir=tmp_path)

    assert resolved is protocol
    assert resolved.execution_profile.chat_provider_only == ("openai/flex", "openai")


class _DiscriminatedProvider:
    """Provider that emits branch-shaped steps, as the Vertex route does."""

    def __init__(self) -> None:
        self.schemas: list[type[object]] = []

    def generate(
        self, *, request: ModelRequest, response_type: type[ResponseT]
    ) -> GeneratedResponse[ResponseT]:
        self.schemas.append(response_type)
        if "TOOL TRACE SO FAR:\n[]" in request.prompt:
            payload = (
                '{"action":"tool","arguments_json":"{\\"query\\":\\"Where?\\"}",'
                '"tool_name":"claims_and_sources_context"}'
            )
        else:
            payload = '{"action":"answer","answer":"Prague"}'
        return GeneratedResponse(
            output=response_type.model_validate_json(payload),
            usage=ProviderCallUsage(
                model_name=request.model,
                tokens_in=10,
                tokens_out=1,
                cost_usd=Decimal("0.00001"),
                latency_ms=1,
            ),
        )

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        raise AssertionError(f"unexpected embed call: {request.model}")


def test_answer_loop_completes_with_the_discriminated_step_schema() -> None:
    """A protocol pinning the union shape runs the same tool-then-answer loop."""
    client, raw_client = _memory_client()
    state = _run_state()
    provider = _DiscriminatedProvider()
    try:
        record = _answer_one(
            question=_question(),
            client=client,
            provider=provider,
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            answer_agent_model="google/gemma-4-26b-a4b-it-maas",
            answer_schema=DiscriminatedAnswerAgentStep,
        )
    finally:
        raw_client.close()

    assert provider.schemas == [DiscriminatedAnswerAgentStep] * 2
    assert record.failure is None
    assert record.generated_answer == "Prague"
    assert record.agent_call_count == 2
    assert [call.name for call in record.tool_calls] == ["claims_and_sources_context"]
    assert record.tool_calls[0].arguments == {"query": "Where?"}


@pytest.mark.parametrize("k, candidate_k", [(50, 200), (60, 240), (100, 400)])
def test_retrieval_budget_is_fingerprinted_and_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, k: int, candidate_k: int
) -> None:
    """Changing retrieval depth creates a distinct run and cannot be edited on resume."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    standard = prepare_run(
        dataset_path=tmp_path / "synthetic.json",
        tier="smoke",
        output=tmp_path / "standard",
    )
    custom_dir = tmp_path / "custom"
    custom = prepare_run(
        dataset_path=tmp_path / "synthetic.json",
        tier="smoke",
        output=custom_dir,
        retrieval_budget=ContextRetrievalBudget(k=k),
    )
    assert custom.retrieval_budget.candidate_k == candidate_k
    assert (custom.protocol_fingerprint == standard.protocol_fingerprint) == (k == 50)
    payload = json.loads((custom_dir / "run.json").read_text())
    payload["retrieval_budget"]["candidate_k"] = candidate_k - 1
    (custom_dir / "run.json").write_text(json.dumps(payload))
    with pytest.raises(BenchmarkRunError, match="fingerprint changed"):
        summarize_run(run_dir=custom_dir)


def test_configured_retrieval_depth_reaches_the_api_and_saved_trace() -> None:
    """The configured budget overrides smaller model arguments before execution."""
    client, raw_client = _memory_client()
    requests: list[dict[str, object]] = []
    raw_client.event_hooks["request"].append(
        lambda request: requests.append(json.loads(request.content))
    )

    def choose_small_pool(prompt: str, type_name: str) -> dict[str, object]:
        """Try a smaller tool depth so the test proves enforcement, not defaults."""
        step = _tool_then_answer(prompt=prompt, type_name=type_name)
        if step["action"] == "tool":
            step["arguments_json"] = '{"query":"Where?","k":1,"candidate_k":1}'
        assert "k=50" in prompt and "candidate_k=200" in prompt
        return step

    try:
        answer = _answer_one(
            question=_question(),
            client=client,
            provider=FakeModelProvider(generate_router=choose_small_pool),
            tools=(_tool(),),
            doc_sessions={},
            state=_run_state(),
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            retrieval_budget=ContextRetrievalBudget(k=50, candidate_k=200),
        )
    finally:
        raw_client.close()
    assert answer.generated_answer == "Prague"
    assert answer.tool_calls[0].arguments == {
        "query": "Where?",
        "k": 50,
        "candidate_k": 200,
    }
    assert requests[0] == {"query": "Where?", "k": 50, "candidate_k": 200}


@pytest.mark.parametrize(
    ("historical_name", "keep_profile"),
    (("RS-LoCoMo-Full-v38", False), ("RS-LoCoMo-Full-v39", True)),
)
def test_historical_protocol_is_read_only_without_an_executable_definition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    historical_name: str,
    keep_profile: bool,
) -> None:
    """Inspect old recorded identities without retaining their execution branches."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "historical"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    configuration_path = run_dir / "run.json"
    configuration = json.loads(configuration_path.read_text())
    if not keep_profile:
        configuration.pop("execution_profile")
        configuration.update(
            answer_agent_model="openai/gpt-5.6-luna",
            judge_model="openai/gpt-5.6-luna",
            answer_agent_reasoning_effort="none",
            judge_reasoning_effort="none",
            api_timeout_seconds=60.0,
        )
    configuration.update(
        protocol_name=historical_name, adapter_version="historical-adapter"
    )
    base = {
        key: value
        for key, value in configuration.items()
        if key not in {"prepared_at", "dataset_path", "protocol_fingerprint"}
    }
    configuration["protocol_fingerprint"] = runner._canonical_hash(base)
    configuration_path.write_text(json.dumps(configuration))
    state_path = run_dir / "state.json"
    state = json.loads(state_path.read_text())
    state.update(
        protocol_name=configuration["protocol_name"],
        protocol_fingerprint=configuration["protocol_fingerprint"],
    )
    state_path.write_text(json.dumps(state))
    before = {p.name: p.read_bytes() for p in run_dir.iterdir() if p.is_file()}
    recorded = runner.load_recorded_run(run_dir=run_dir)
    assert (
        recorded.configuration.answer_agent_model == configuration["answer_agent_model"]
    )
    assert (recorded.configuration.execution_profile is not None) == keep_profile
    assert summarize_run(run_dir=run_dir).protocol_name == historical_name
    with pytest.raises(ValueError, match="historical protocol.*read-only"):
        run_protocol(run_dir=run_dir)
    assert before == {p.name: p.read_bytes() for p in run_dir.iterdir() if p.is_file()}


@pytest.mark.parametrize("stage", ["answer", "judge"])
def test_capacity_stop_retries_rejected_item_and_preserves_prior_work(
    stage: str,
) -> None:
    """An unbilled rejection cannot become an immutable WRONG checkpoint."""
    client, raw_client = _memory_client()
    state = _run_state()
    first_question = _question()
    second_question = first_question.model_copy(update={"item_id": "conv-test/qa/0001"})
    capacity = _UnavailableProvider(
        message="Flex processing is temporarily unavailable", retryable_unbilled=True
    )
    try:
        first_answer = _answer_one(
            question=first_question,
            client=client,
            provider=_CostProvider(cost=Decimal("0.01")),
            tools=(_tool(),),
            doc_sessions={},
            state=state,
            max_agent_calls=20,
            max_evaluator_cost_usd=Decimal(1),
        )
        if stage == "answer":
            state.answers[first_question.item_id] = first_answer
            before = first_answer.model_dump_json()
            spent = state.evaluator_cost_usd
            with pytest.raises(
                ProviderInfrastructureError, match="capacity unavailable"
            ):
                _answer_one(
                    question=second_question,
                    client=client,
                    provider=capacity,
                    tools=(_tool(),),
                    doc_sessions={},
                    state=state,
                    max_agent_calls=20,
                    max_evaluator_cost_usd=Decimal(1),
                )
            assert second_question.item_id not in state.answers
            assert state.evaluator_cost_usd == spent
            assert state.interrupted_answer_calls == 1
            resumed = _answer_one(
                question=second_question,
                client=client,
                provider=_CostProvider(cost=Decimal("0.01")),
                tools=(_tool(),),
                doc_sessions={},
                state=state,
                max_agent_calls=20,
                max_evaluator_cost_usd=Decimal(1),
            )
            assert resumed.generated_answer == "Prague"
            assert state.answers[first_question.item_id].model_dump_json() == before
        else:
            first_judge = _judge_one(
                question=first_question,
                answer=first_answer,
                provider=_CostProvider(cost=Decimal("0.01")),
                state=state,
                max_judge_calls=4,
                max_evaluator_cost_usd=Decimal(1),
            )
            state.judges[first_question.item_id] = first_judge
            before = first_judge.model_dump_json()
            spent = state.evaluator_cost_usd
            second_answer = first_answer.model_copy(
                update={"item_id": second_question.item_id}
            )
            with pytest.raises(
                ProviderInfrastructureError, match="capacity unavailable"
            ):
                _judge_one(
                    question=second_question,
                    answer=second_answer,
                    provider=capacity,
                    state=state,
                    max_judge_calls=4,
                    max_evaluator_cost_usd=Decimal(1),
                )
            assert second_question.item_id not in state.judges
            assert state.evaluator_cost_usd == spent
            assert state.interrupted_judge_calls == 1
            resumed = _judge_one(
                question=second_question,
                answer=second_answer,
                provider=_CostProvider(cost=Decimal("0.01")),
                state=state,
                max_judge_calls=4,
                max_evaluator_cost_usd=Decimal(1),
            )
            assert resumed.label == "CORRECT"
            assert state.judges[first_question.item_id].model_dump_json() == before
    finally:
        raw_client.close()


def test_retained_ingestion_fork_keeps_paid_origin_and_current_serving_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A serving upgrade reuses exact paid rows without uploading or calling models."""
    from benchmarks.locomo import reuse

    from rememberstack.model import PipelineReadinessReport

    _patch_prepared_inputs(monkeypatch=monkeypatch)
    source = tmp_path / "original"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=source)
    requests: list[tuple[str, str]] = []

    def transport(request: httpx.Request) -> httpx.Response:
        """Serve old ingestion, then an upgraded native readiness report."""
        requests.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/readiness":
            payload = _complete_readiness_payload()
            payload["build_revision"] = runner._repository_revision()
            return httpx.Response(200, json=payload)
        return _run_transport(request)

    with httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(transport)
    ) as raw:
        client = MemoryClient(client=raw)
        ingest_sample(
            run_dir=source,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        context = runner.load_recorded_run(run_dir=source)
        context.state.readiness["conv-test"] = PipelineReadinessReport.model_validate(
            _complete_readiness_payload()
        )
        runner._save_state(run_dir=source, state=context.state)
        original = {
            name: (source / name).read_bytes() for name in ("run.json", "state.json")
        }
        requests.clear()
        monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
        derived = tmp_path / "upgraded"
        config = reuse.prepare_reused_run(
            source_run=source,
            output=derived,
            sample_id="conv-test",
            execute=True,
            client=client,
        )
        assert config.repository_revision == "b" * 40
        assert config.retained_ingestion is not None
        assert config.retained_ingestion.processing_revision == "a" * 40
        assert config.protocol_fingerprint != context.configuration.protocol_fingerprint
        result = runner._load_run(run_dir=derived)
        assert result.state.ingests == context.state.ingests
        assert result.state.readiness["conv-test"].build_revision == "b" * 40
        assert not result.state.answers and not result.state.judges
        assert all(path != "/ingest" for _, path in requests)
        assert {name: (source / name).read_bytes() for name in original} == original
        for name, data in original.items():
            assert (
                derived / "provenance/retained-ingestion" / name
            ).read_bytes() == data
        with pytest.raises(ExecutionGuardError, match="read-only"):
            ingest_sample(
                run_dir=derived,
                sample_id="conv-test",
                max_documents=1,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                isolated_deployment_confirmation="conv-test",
                client=client,
                provider=_PreflightProvider(),
            )
        with pytest.raises(ExecutionGuardError, match="original processing run"):
            reuse.prepare_reused_run(
                source_run=derived,
                output=tmp_path / "again",
                sample_id="conv-test",
                execute=True,
                client=client,
            )
        (derived / "provenance/retained-ingestion/state.json").write_text("{}")
        with pytest.raises(BenchmarkRunError, match="provenance"):
            runner._load_run(run_dir=derived)


@pytest.mark.parametrize(
    "drift", ("not-ready", "model", "processing-clock", "serving-revision", "surface")
)
def test_retained_fork_rejects_incompatible_live_data_before_upload(
    drift: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reuse never accepts changed processing, models, builds or query surfaces."""
    from benchmarks.locomo import reuse

    from rememberstack.model import PipelineReadinessReport

    _patch_prepared_inputs(monkeypatch=monkeypatch)
    source = tmp_path / "original"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=source)
    mode = "ingest"
    uploads = 0

    def transport(request: httpx.Request) -> httpx.Response:
        """Vary one real wire contract after creating the original ingestion."""
        nonlocal uploads
        if request.url.path == "/ingest":
            uploads += 1
        if mode == "reuse" and request.url.path == "/readiness":
            payload = _complete_readiness_payload()
            if drift == "not-ready":
                payload["ready"] = False
            elif drift == "model":
                payload["model_bindings"] = {
                    **EXPECTED_INGEST_MODEL_BINDINGS,
                    "structurer_model": "other",
                }
            elif drift == "processing-clock":
                version = PipelineReadinessReport.model_validate(payload).versions[0]
                stages = [stage.model_dump(mode="json") for stage in version.stages]
                stages[0]["finished_at"] = "2026-07-24T12:00:00Z"
                payload["versions"] = [
                    {**version.model_dump(mode="json"), "stages": stages}
                ]
            payload["build_revision"] = (
                "c" * 40 if drift == "serving-revision" else "b" * 40
            )
            return httpx.Response(200, json=payload)
        if (
            mode == "reuse"
            and drift == "surface"
            and request.url.path == "/query/space"
        ):
            return httpx.Response(200, json={"surface_manifest_hash": "wrong"})
        return _run_transport(request)

    with httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(transport)
    ) as raw:
        client = MemoryClient(client=raw)
        ingest_sample(
            run_dir=source,
            sample_id="conv-test",
            max_documents=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            isolated_deployment_confirmation="conv-test",
            client=client,
            provider=_PreflightProvider(),
        )
        context = runner.load_recorded_run(run_dir=source)
        context.state.readiness["conv-test"] = PipelineReadinessReport.model_validate(
            _complete_readiness_payload()
        )
        runner._save_state(run_dir=source, state=context.state)
        before = (source / "state.json").read_bytes()
        mode = "reuse"
        monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
        with pytest.raises(ExecutionGuardError):
            reuse.prepare_reused_run(
                source_run=source,
                output=tmp_path / "new",
                sample_id="conv-test",
                execute=True,
                client=client,
            )
        assert uploads == 1
        assert (source / "state.json").read_bytes() == before


@pytest.mark.parametrize("variant", ("same", "different-origin", "ordinary"))
def test_retained_summary_merges_only_common_processing_and_serving_identity(
    variant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Per-sample retained provenance survives a validated whole-manifest merge."""
    from benchmarks.locomo.model import RetainedIngestionOrigin

    from rememberstack.model import PipelineReadinessReport

    questions = _patch_two_sample_inputs(monkeypatch=monkeypatch)
    original = tmp_path / "original"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=original)
    context = runner.load_recorded_run(run_dir=original)
    context.state.readiness = {
        sample: PipelineReadinessReport.model_validate(_complete_readiness_payload())
        for sample in ("conv-a", "conv-b")
    }
    runner._save_state(run_dir=original, state=context.state)
    original_files = {
        name: (original / name).read_bytes() for name in ("run.json", "state.json")
    }
    monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
    outputs = []
    for index, question in enumerate(questions):
        output = tmp_path / str(index)
        origin = RetainedIngestionOrigin(
            sample_id=question.sample_id,
            processing_revision="c" * 40
            if index and variant == "different-origin"
            else "a" * 40,
            protocol_fingerprint=context.configuration.protocol_fingerprint,
            configuration_sha256=hashlib.sha256(original_files["run.json"]).hexdigest(),
            state_sha256=hashlib.sha256(original_files["state.json"]).hexdigest(),
        )
        # Different origin is represented by another fully valid original configuration.
        files = original_files.copy()
        if index and variant == "different-origin":
            config = json.loads(files["run.json"])
            config["repository_revision"] = "c" * 40
            files["run.json"] = json.dumps(config).encode()
            origin = origin.model_copy(
                update={
                    "configuration_sha256": hashlib.sha256(
                        files["run.json"]
                    ).hexdigest()
                }
            )
        prepare_run(
            dataset_path=tmp_path / "synthetic.json",
            tier="smoke",
            output=output,
            retained_ingestion=None if index and variant == "ordinary" else origin,
        )
        provenance = output / "provenance/retained-ingestion"
        provenance.mkdir(parents=True)
        for name, data in files.items():
            (provenance / name).write_bytes(data)
        _write_terminal_records(run_dir=output, questions=(question,))
        outputs.append(output)
    if variant == "same":
        summary = summarize_runs(run_dirs=tuple(outputs))
        assert summary.questions == 2 and summary.judge_correct == 1
        assert summary.missing_sample_ids == []
        assert {row.sample_id for row in summary.retained_ingestion_origins} == {
            "conv-a",
            "conv-b",
        }
    else:
        with pytest.raises(BenchmarkRunError, match="retained"):
            summarize_runs(run_dirs=tuple(outputs))


def test_prior_reader_prompt_stays_inspectable_but_cannot_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same-family prompt changes preserve recorded results and refuse mixing."""
    from dataclasses import replace
    from types import MappingProxyType

    from benchmarks.locomo import protocol

    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "prior-reader"
    previous = replace(
        protocol.PROTOCOL_REGISTRY[protocol.DEFAULT_PROTOCOL_KEY],
        answer_prompt_template="A previous generic reader prompt.",
    )
    with monkeypatch.context() as old:
        old.setattr(
            protocol, "PROTOCOL_REGISTRY", MappingProxyType({previous.key: previous})
        )
        prepared = prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )
    before = {p.name: p.read_bytes() for p in run_dir.iterdir() if p.is_file()}
    assert runner.load_recorded_run(run_dir=run_dir).configuration == prepared
    assert (
        summarize_run(run_dir=run_dir).protocol_fingerprint
        == prepared.protocol_fingerprint
    )
    with pytest.raises(BenchmarkRunError, match="answer_prompt_sha256"):
        runner._load_run(run_dir=run_dir)
    assert before == {name: (run_dir / name).read_bytes() for name in before}


def _ingested_run(
    *, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, MemoryClient, httpx.Client]:
    """A prepared Full-v49 run with conv-test ingested through the fake API."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    run_dir = tmp_path / "run"
    prepare_run(dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir)
    raw_client = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(_run_transport)
    )
    client = MemoryClient(client=raw_client)
    ingest_sample(
        run_dir=run_dir,
        sample_id="conv-test",
        max_documents=1,
        max_evaluator_cost_usd=Decimal("1"),
        execute=True,
        isolated_deployment_confirmation="conv-test",
        client=client,
        provider=_PreflightProvider(),
    )
    return run_dir, client, raw_client


def test_full_v49_fingerprints_the_identity_settle_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pinned --max-wait-s is part of the prepared run's identity."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    prepared = prepare_run(
        dataset_path=tmp_path / "synthetic.json", tier="smoke", output=tmp_path / "run"
    )
    assert prepared.identity_settle_max_wait_s == 1800
    saved = json.loads((tmp_path / "run" / "run.json").read_text(encoding="utf-8"))
    assert saved["identity_settle_max_wait_s"] == 1800


@pytest.mark.parametrize(
    ("name", "value"),
    (
        ("RESOLVER_VERSION", "resolver-2027.01a"),
        ("T4_RELEASE", "jev-1.15"),
        ("ResolutionThresholds", lambda: SimpleNamespace(t4_match_accept=0.6)),
        ("DOCUMENT_BINDING_GENERATION", "document-t0-v3"),
    ),
)
def test_prepare_refuses_a_checkout_with_another_recognition_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: object
) -> None:
    """D167's identity is the engine's code-pinned recognition: a checkout
    whose resolver differs needs a new protocol, not this one."""
    _patch_prepared_inputs(monkeypatch=monkeypatch)
    monkeypatch.setattr(runner, name, value)
    with pytest.raises(BenchmarkRunError, match="recognition identity"):
        prepare_run(
            dataset_path=tmp_path / "synthetic.json",
            tier="smoke",
            output=tmp_path / "run",
        )
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize(
    "change",
    (
        "resolver_version",
        "t4_match_accept",
        "entity_resolution",
        "identity_convergence_settings",
        "max_wait_s",
    ),
)
def test_full_v49_fingerprints_recognition_identity_and_the_settle_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The recognition and identity bindings and the settle step's
    ``--max-wait-s`` are part of the prepared run's identity."""
    from dataclasses import replace
    from types import MappingProxyType

    from benchmarks.locomo import protocol

    _patch_prepared_inputs(monkeypatch=monkeypatch)
    current = protocol.PROTOCOL_REGISTRY["full-v49"]
    baseline = prepare_run(
        dataset_path=tmp_path / "synthetic.json", tier="smoke", output=tmp_path / "a"
    )
    assert baseline.document_binding_generation == "document-t0-v2"
    if change == "max_wait_s":
        changed = replace(current, identity_settle_max_wait_s=3600)
    else:
        bindings = dict(current.execution_profile.ingest_model_bindings)
        bindings[change] = f"{bindings[change]}-changed"
        changed = replace(
            current,
            execution_profile=current.execution_profile.model_copy(
                update={"ingest_model_bindings": bindings}
            ),
        )
    # the checkout check reads the live pins; only the fingerprint is compared
    monkeypatch.setattr(runner, "_require_checkout_recognition", lambda **_: None)
    monkeypatch.setattr(
        protocol, "PROTOCOL_REGISTRY", MappingProxyType({changed.key: changed})
    )
    variant = prepare_run(
        dataset_path=tmp_path / "synthetic.json", tier="smoke", output=tmp_path / "b"
    )
    assert variant.protocol_fingerprint != baseline.protocol_fingerprint


def test_full_v49_refuses_to_continue_with_pre_d172_identity_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from types import MappingProxyType
    from unittest.mock import Mock

    from benchmarks.locomo import protocol

    _patch_prepared_inputs(monkeypatch=monkeypatch)
    current = protocol.PROTOCOL_REGISTRY["full-v49"]
    environment = dict(current.execution_profile.ingest_environment)
    del environment["REMEMBERSTACK_IDENTITY_SAME_NAME_MERGE_THRESHOLD"]
    bindings = dict(current.execution_profile.ingest_model_bindings)
    settings = json.loads(bindings["identity_convergence_settings"])
    del settings["same_name_merge_threshold"]
    bindings["identity_convergence_settings"] = json.dumps(
        settings, sort_keys=True, separators=(",", ":")
    )
    earlier = replace(
        current,
        execution_profile=current.execution_profile.model_copy(
            update={
                "ingest_environment": environment,
                "ingest_model_bindings": bindings,
            }
        ),
    )
    run_dir = tmp_path / "run"
    with monkeypatch.context() as previous:
        previous.setattr(
            protocol, "PROTOCOL_REGISTRY", MappingProxyType({earlier.key: earlier})
        )
        prepared = prepare_run(
            dataset_path=tmp_path / "synthetic.json", tier="smoke", output=run_dir
        )
    assert prepared.protocol_name == current.name
    assert runner.load_recorded_run(run_dir=run_dir).configuration == prepared
    client = Mock()
    with pytest.raises(BenchmarkRunError, match="current execution_profile differs"):
        runner.settle_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            report_path=tmp_path / "report.json",
            pre_settle_path=tmp_path / "pre.json",
            post_settle_path=tmp_path / "post.json",
            execute=True,
            client=client,
        )
    assert not client.mock_calls


def test_attested_source_runs_the_qualification_comparison_without_answering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LoCoMo design §8.2: the qualification answers only through the §8.1
    comparison controls. ``attest`` checkpoints the settled sample's readiness
    and P3 evidence, which ``retrieval-ablation --profile full`` requires and
    re-verifies live; without it the comparison refuses the source."""
    from typing import cast

    from benchmarks.locomo import ablation

    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    _record_settlement(run_dir=run_dir, sample_id="conv-test")
    p3_root = _published_p3(root=tmp_path)
    ran: list[str] = []
    # only answering and grading are stubbed; every source guard runs
    monkeypatch.setattr(ablation, "_run_answers", lambda **_: ran.append("answer"))
    monkeypatch.setattr(ablation, "_run_judges", lambda **_: ran.append("judge"))
    monkeypatch.setattr(ablation, "_summarize", lambda **_: "summary")
    monkeypatch.setattr(ablation, "_atomic_model", lambda **_: None)

    def compare(output: Path) -> object:
        return ablation.run_retrieval_ablation(
            run_dir=run_dir,
            sample_id="conv-test",
            profile="full",
            output=output,
            p3_root=p3_root,
            max_questions=1,
            max_agent_calls=9,
            max_judge_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            answer_provider=cast(ModelProviderPort, object()),
            judge_provider=cast(ModelProviderPort, object()),
            client=client,
            answer_model="openai/gpt-6-luna-pro",
            answer_workers=8,
            judge_model="openai/gpt-6-luna-pro",
        )

    try:
        with pytest.raises(ExecutionGuardError, match="checkpointed canonical"):
            compare(tmp_path / "unattested")
        attest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            execute=True,
            p3_root=p3_root,
            client=client,
        )
        assert compare(tmp_path / "qualification") == "summary"
    finally:
        raw_client.close()
    assert ran == ["answer", "judge"]
    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert set(state.readiness) == {"conv-test"}
    assert set(state.corpus_publications) == {"conv-test"}
    assert set(state.corpus_inventories) == {"conv-test"}
    assert state.answers == {}


def test_attested_evidence_makes_the_identity_settlement_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once ``attest`` froze the answer-time evidence, a second ``settle``
    cannot replace the settlement it was attested under."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    report = tmp_path / "settle.json"
    report.write_bytes(_settle_report())
    pre, post = _snapshot_files(
        directory=tmp_path,
        pre=_identity_snapshot(active_entities=10, merged_entities=0, merges=[]),
        post=_identity_snapshot(),
    )

    def settle() -> IdentitySettlement:
        return settle_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            report_path=report,
            pre_settle_path=pre,
            post_settle_path=post,
            execute=True,
            client=client,
        )

    try:
        settled = settle()
        assert settle() == settled  # repeatable until answer-time evidence
        attest_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            execute=True,
            p3_root=_published_p3(root=tmp_path),
            client=client,
        )
        with pytest.raises(ExecutionGuardError, match="settlement is final"):
            settle()
    finally:
        raw_client.close()
    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert state.identity_settlements == {"conv-test": settled}


def test_attest_waits_for_the_identity_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Answer-time evidence is checkpointed only for a settled identity."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    try:
        with pytest.raises(ExecutionGuardError, match="identity settlement"):
            attest_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                execute=True,
                p3_root=_published_p3(root=tmp_path),
                client=client,
            )
    finally:
        raw_client.close()
    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert state.readiness == {} and state.corpus_publications == {}


def test_answer_waits_for_the_identity_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LoCoMo design §5.1: no question is answered before the identity settles."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    provider = FakeModelProvider(generate_router=_tool_answer_and_judge)
    try:
        with pytest.raises(ExecutionGuardError, match="identity settlement"):
            answer_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                max_questions=1,
                max_agent_calls=9,
                max_evaluator_cost_usd=Decimal("1"),
                execute=True,
                p3_root=tmp_path / "missing",
                client=client,
                provider=provider,
            )
    finally:
        raw_client.close()
    assert provider.generated_prompts == []


def test_settle_checkpoints_the_settled_report_and_its_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exact report bytes are hashed and kept beside the parsed report."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    raw = _settle_report()
    report = tmp_path / "settle.json"
    report.write_bytes(raw)
    pre, post = _snapshot_files(
        directory=tmp_path,
        pre=_identity_snapshot(active_entities=10, merged_entities=0, merges=[]),
        post=_identity_snapshot(),
    )
    try:
        settlement = settle_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            report_path=report,
            pre_settle_path=pre,
            post_settle_path=post,
            execute=True,
            client=client,
        )
    finally:
        raw_client.close()
    assert settlement.report_sha256 == hashlib.sha256(raw).hexdigest()
    assert settlement.report["merges"] == 1
    assert (
        settlement.pre_settle.active_entities,
        settlement.post_settle.active_entities,
    ) == (10, 9)
    assert settlement.post_settle.merges[0].absorbed == "Jo"
    assert settlement.post_settle.provider_calls[0].tier == "T4_small"
    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert state.identity_settlements == {"conv-test": settlement}
    # The run report carries the settlement and both snapshots per sample.
    summary = summarize_run(run_dir=run_dir)
    assert summary.identity_settlements == {"conv-test": settlement}
    assert json.loads(summary.model_dump_json())["identity_settlements"]["conv-test"][
        "post_settle"
    ]["recognition_basis"] == {"t4_match": 3, "mint_no_candidates": 7}


@pytest.mark.parametrize(
    ("raw", "message"),
    (
        (_settle_report(settled=False), "not settled"),
        (_settle_report(stopped_because="no_progress"), "not settled"),
        (_settle_report(stopped_because="max_wait_exceeded"), "not settled"),
        (_settle_report(remaining={"unparked": 0, "parked": 1}), "not settled"),
        (
            _settle_report(
                generation={"target": "g", "seeded_at": None, "this_process": "g"}
            ),
            "pinned identity generation",
        ),
        (
            _settle_report(
                generation={
                    "target": IDENTITY_SETTINGS.generation(),
                    "seeded_at": None,
                    "this_process": "other",
                }
            ),
            "pinned identity generation",
        ),
        (
            _settle_report(
                generation={
                    "target": IDENTITY_SETTINGS.generation(),
                    "seeded_at": None,
                    "this_process": IDENTITY_SETTINGS.generation(),
                }
            ),
            "seed of the pinned generation has not completed",
        ),
        (b"not json", "not JSON"),
        (b"[]", "not a JSON object"),
    ),
)
def test_settle_refuses_a_report_that_is_not_settled_under_the_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: bytes, message: str
) -> None:
    """Parked work, a stop reason or another identity environment is refused."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    report = tmp_path / "settle.json"
    report.write_bytes(raw)
    pre, post = _snapshot_files(
        directory=tmp_path, pre=_identity_snapshot(), post=_identity_snapshot()
    )
    try:
        with pytest.raises(ExecutionGuardError, match=message):
            settle_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                report_path=report,
                pre_settle_path=pre,
                post_settle_path=post,
                execute=True,
                client=client,
            )
    finally:
        raw_client.close()
    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert state.identity_settlements == {}


@pytest.mark.parametrize(
    ("pre", "post", "message"),
    (
        (
            _identity_snapshot(),
            _identity_snapshot(deployment_id="57000000-0000-0000-0000-0000000000e8"),
            "conv-test's deployment",
        ),
        (
            # one deployment, but not the one conv-test was ingested into
            _identity_snapshot(deployment_id="57000000-0000-0000-0000-0000000000e8"),
            _identity_snapshot(deployment_id="57000000-0000-0000-0000-0000000000e8"),
            "conv-test's deployment",
        ),
        ({"settled": True}, _identity_snapshot(), "not an identity snapshot"),
        (
            _identity_snapshot(),
            _identity_snapshot(active_entities=-1),
            "not an identity snapshot",
        ),
        (
            _identity_snapshot(unexpected=1),
            _identity_snapshot(),
            "not an identity snapshot",
        ),
    ),
)
def test_settle_refuses_snapshots_that_are_not_the_samples_deployment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pre: dict[str, object],
    post: dict[str, object],
    message: str,
) -> None:
    """Both snapshots must be identity-report-sql results of the deployment
    the sample was ingested into."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    report = tmp_path / "settle.json"
    report.write_bytes(_settle_report())
    pre_path, post_path = _snapshot_files(directory=tmp_path, pre=pre, post=post)
    try:
        with pytest.raises(ExecutionGuardError, match=message):
            settle_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                report_path=report,
                pre_settle_path=pre_path,
                post_settle_path=post_path,
                execute=True,
                client=client,
            )
    finally:
        raw_client.close()
    state = RunState.model_validate_json(
        (run_dir / "state.json").read_text(encoding="utf-8")
    )
    assert state.identity_settlements == {}


def test_settle_requires_the_exact_protocol_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deployment that is not ready under the protocol cannot record one."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    monkeypatch.setattr(runner, "_readiness_matches_protocol", lambda **_: False)
    report = tmp_path / "settle.json"
    report.write_bytes(_settle_report())
    pre, post = _snapshot_files(
        directory=tmp_path, pre=_identity_snapshot(), post=_identity_snapshot()
    )
    try:
        with pytest.raises(ExecutionGuardError, match="readiness"):
            settle_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                report_path=report,
                pre_settle_path=pre,
                post_settle_path=post,
                execute=True,
                client=client,
            )
    finally:
        raw_client.close()


def test_settle_is_final_once_the_sample_has_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Answers were given on the recorded settlement; it cannot be replaced."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    report = tmp_path / "settle.json"
    report.write_bytes(_settle_report())
    pre, post = _snapshot_files(
        directory=tmp_path, pre=_identity_snapshot(), post=_identity_snapshot()
    )
    try:
        settle_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            report_path=report,
            pre_settle_path=pre,
            post_settle_path=post,
            execute=True,
            client=client,
        )
        answer_sample(
            run_dir=run_dir,
            sample_id="conv-test",
            max_questions=1,
            max_agent_calls=9,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            p3_root=tmp_path / "operator-private" / "missing",
            client=client,
            provider=FakeModelProvider(generate_router=_tool_answer_and_judge),
        )
        with pytest.raises(ExecutionGuardError, match="already has answers"):
            settle_sample(
                run_dir=run_dir,
                sample_id="conv-test",
                report_path=report,
                pre_settle_path=pre,
                post_settle_path=post,
                execute=True,
                client=client,
            )
    finally:
        raw_client.close()


@pytest.mark.parametrize(
    "updates",
    [
        {"remaining": {"unparked": 2, "parked": 0}},
        {
            "generation": {
                "target": IDENTITY_SETTINGS.model_copy(
                    update={"same_name_merge_threshold": 0.8}
                ).generation(),
                "seeded_at": "2026-12-06T10:00:00+00:00",
                "this_process": IDENTITY_SETTINGS.model_copy(
                    update={"same_name_merge_threshold": 0.8}
                ).generation(),
            }
        },
    ],
    ids=["unsettled", "other-generation"],
)
def test_a_stored_unsettled_settlement_is_refused_on_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, updates: dict[str, object]
) -> None:
    """``state.json`` cannot carry a settlement the settle command would refuse."""
    run_dir, client, raw_client = _ingested_run(
        tmp_path=tmp_path, monkeypatch=monkeypatch
    )
    raw_client.close()
    del client
    path = run_dir / "state.json"
    state = RunState.model_validate_json(path.read_text(encoding="utf-8"))
    raw = _settle_report(**updates)
    state.identity_settlements["conv-test"] = IdentitySettlement(
        report=json.loads(raw),
        report_sha256=hashlib.sha256(raw).hexdigest(),
        pre_settle=IdentitySnapshot.model_validate(_identity_snapshot()),
        post_settle=IdentitySnapshot.model_validate(_identity_snapshot()),
    )
    path.write_text(state.model_dump_json(), encoding="utf-8")
    with pytest.raises(BenchmarkRunError, match="unsettled identity settlement"):
        runner._load_run(run_dir=run_dir)  # noqa: SLF001
    with pytest.raises(BenchmarkRunError, match="unsettled identity settlement"):
        runner.load_recorded_run(run_dir=run_dir)
