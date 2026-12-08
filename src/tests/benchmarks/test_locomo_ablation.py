"""Retrieval-access profile, MCP boundary, state, and scoring proofs."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from decimal import Decimal
import inspect
import json
from pathlib import Path
from threading import Barrier
from threading import Event
from threading import Lock
from types import SimpleNamespace
from typing import cast

from benchmarks.locomo import ablation
from benchmarks.locomo import cli
from benchmarks.locomo import runner
from benchmarks.locomo.cli import _parser
from benchmarks.locomo.model import AnswerAgentStep
from benchmarks.locomo.model import AnswerRecord
from benchmarks.locomo.model import JudgeRecord
from benchmarks.locomo.model import LoCoMoQuestion
from benchmarks.locomo.model import RunConfiguration
from benchmarks.locomo.model import RunState
from benchmarks.locomo.protocol import ANSWER_AGENT_MODEL
from benchmarks.locomo.protocol import DEFAULT_PROTOCOL_KEY
from benchmarks.locomo.protocol import JUDGE_MODEL
from benchmarks.locomo.protocol import prompt_sha256
from benchmarks.locomo.protocol import protocol_for_key
from benchmarks.locomo.protocol import PROTOCOL_NAME
from benchmarks.locomo.protocol import schema_sha256
from benchmarks.locomo.retrieval import answer_tool_catalog
from benchmarks.locomo.retrieval import assured_tool_catalog
from benchmarks.locomo.retrieval import P3Mount
from benchmarks.locomo.retrieval import RetrievalInfrastructureError
from benchmarks.locomo.retrieval import RetrievalToolError
import pytest

from remember.client import MemoryClient
from remember.errors import MemoryApiError
from remember.mcp_engine import EngineMcpServer
from remember.mcp_tools import OPEN_QUERY_TOOL_NAMES
from remember.mcp_tools import render_tools_list
from remember.mcp_tools import tool as catalogue_tool
from remember.models import PipelineReadinessReport
from remember.query_sandbox.errors import QueryErrorCode
from remember.query_sandbox.errors import SandboxRejection
from remember.retrieval import ContextRetrievalBudget
from rememberstack.adapters import CodexSubscriptionAccessError
from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.openrouter import OpenRouterProviderError
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.model import GeneratedResponse
from rememberstack.model import ModelRequest
from rememberstack.model import ProviderCallUsage
from rememberstack.model import StructuredResponseModel
from rememberstack.ports import ModelProviderPort
from tests.benchmarks.corpus_support import publications
from tests.benchmarks.corpus_support import write_corpus


class _FakeMcpServer:
    """Small server-shaped seam for catalog and result validation tests."""

    def __init__(self, *, tools: list[dict[str, object]] | None = None) -> None:
        self.tools = tools or []

    def list_tools(self) -> dict[str, object]:
        """Return the configured tools/list payload."""
        return {"tools": self.tools}

    def call_tool(
        self, *, name: str, arguments: dict[str, object]
    ) -> dict[str, object]:
        """Return one simple JSON text result."""
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({"tool": name, "arguments": arguments}),
                }
            ],
            "isError": False,
        }


@dataclass
class _SyntheticContext:
    """Typed source-run seam for state-isolation tests."""

    configuration: RunConfiguration
    state: RunState


class _ChargedProvider(FakeModelProvider):
    """Return real typed native-loop steps with concurrent deterministic charges."""

    def __init__(
        self, *, callback: Callable[[ModelRequest], None] | None = None
    ) -> None:
        """Count concurrent requests without holding a mutex over a blocking callback."""
        super().__init__(generate_payload={"action": "answer", "answer": "Prague"})
        self._callback = callback
        self._mutex = Lock()
        self.received: list[ModelRequest] = []
        self.active = 0
        self.max_active = 0

    def generate[ResponseT: StructuredResponseModel](
        self, *, request: ModelRequest, response_type: type[ResponseT]
    ) -> GeneratedResponse[ResponseT]:
        """Simulate independent RPCs, including an optional accounted failure."""
        with self._mutex:
            self.received.append(request)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self._callback is not None:
                self._callback(request)
            with self._mutex:
                response = super().generate(
                    request=request, response_type=response_type
                )
            return response.model_copy(update={"usage": _usage(model=request.model)})
        finally:
            with self._mutex:
                self.active -= 1


def _full_arm(
    *, output: Path, question_count: int, workers: int
) -> tuple[
    _SyntheticContext,
    tuple[LoCoMoQuestion, ...],
    ablation.AblationConfiguration,
    ablation.AblationState,
]:
    """Prepare one immutable full-profile arm over synthetic source questions."""
    context = _SyntheticContext(
        configuration=_configuration(),
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    questions = tuple(
        _question().model_copy(
            update={
                "item_id": f"conv-test/qa/{index:04d}",
                "question": f"Which city for case {index}?",
            }
        )
        for index in range(question_count)
    )
    configuration, state = ablation._load_or_create_output(  # noqa: SLF001
        output=output,
        context=context,
        questions=questions,
        sample_id="conv-test",
        profile="full",
        p3_inventory_sha256="p3-v1",
        mcp_tools=answer_tool_catalog(),
        answer_workers=workers,
        answer_model="test/alternative-model",
        prompt_template=protocol_for_key(DEFAULT_PROTOCOL_KEY).answer_prompt_template,
    )
    return context, questions, configuration, state


def _run_full_arm(
    *,
    output: Path,
    context: _SyntheticContext,
    questions: tuple[LoCoMoQuestion, ...],
    configuration: ablation.AblationConfiguration,
    state: ablation.AblationState,
    provider: ModelProviderPort,
    ceiling: Decimal = Decimal("2"),
) -> None:
    """Exercise the actual native answer loop; no source/API calls are needed."""
    ablation._run_answers(  # noqa: SLF001
        output=output,
        configuration=configuration,
        state=state,
        questions=questions,
        context=context,
        profile="full",
        mount=cast(P3Mount, object()),
        server=None,
        mcp_tools=answer_tool_catalog(),
        prompt_template=protocol_for_key(DEFAULT_PROTOCOL_KEY).answer_prompt_template,
        client=cast(MemoryClient, object()),
        answer_provider=provider,
        max_agent_calls=100,
        max_evaluator_cost_usd=ceiling,
    )


def test_parallel_questions_overlap_and_resume_without_repeating_completed_work(
    tmp_path: Path,
) -> None:
    """Four independent native loops preserve exact usage and immutable source state."""
    output = tmp_path / "parallel"
    context, questions, configuration, state = _full_arm(
        output=output, question_count=8, workers=4
    )
    barrier = Barrier(parties=4, timeout=5)

    def together(request: ModelRequest) -> None:
        """Require four model calls to be active before any may complete."""
        del request
        barrier.wait()

    provider = _ChargedProvider(callback=together)
    _run_full_arm(
        output=output,
        context=context,
        questions=questions,
        configuration=configuration,
        state=state,
        provider=provider,
    )
    assert provider.max_active == 4 and len(provider.received) == 8
    assert all(
        r.model == configuration.answer_model and r.reasoning_effort == "high"
        for r in provider.received
    )
    assert len(state.run_state.answers) == len(state.action_usage) == 8
    assert state.run_state.evaluator_cost_usd == Decimal("0.08")
    assert len({id(record) for record in state.run_state.answers.values()}) == 8
    assert context.state.answers == {} and context.state.evaluator_cost_usd == 0
    saved_configuration, saved_state = ablation._load_or_create_output(  # noqa: SLF001
        output=output,
        context=context,
        questions=questions,
        sample_id="conv-test",
        profile="full",
        p3_inventory_sha256="p3-v1",
        mcp_tools=answer_tool_catalog(),
        answer_workers=4,
        answer_model="test/alternative-model",
        prompt_template=protocol_for_key(DEFAULT_PROTOCOL_KEY).answer_prompt_template,
    )
    _run_full_arm(
        output=output,
        context=context,
        questions=questions,
        configuration=saved_configuration,
        state=saved_state,
        provider=provider,
    )
    assert len(provider.received) == 8


def test_parallel_infrastructure_failure_drains_successes_and_keeps_interrupted_charges(
    tmp_path: Path,
) -> None:
    """An accounted provider failure does not discard another in-flight completion."""
    output = tmp_path / "parallel-failure"
    context, questions, configuration, state = _full_arm(
        output=output, question_count=3, workers=2
    )
    barrier = Barrier(parties=2, timeout=5)
    stopped = Event()
    original_stop = ablation._SharedAnswerBudget.stop  # noqa: SLF001

    def stop_and_signal(
        self: ablation._SharedAnswerBudget, *, error: Exception | None = None
    ) -> None:
        """Observe production stop admission before releasing the other RPC."""
        original_stop(self, error=error)
        stopped.set()

    def fail_one(request: ModelRequest) -> None:
        """Admit two calls together; interrupt only one with known provider usage."""
        barrier.wait()
        if "Which city for case 0?" in request.prompt:
            raise OpenRouterProviderError(
                "OpenRouter returned 402: credits unavailable",
                usage=_usage(model=request.model),
            )
        assert stopped.wait(timeout=5)

    provider = _ChargedProvider(callback=fail_one)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ablation._SharedAnswerBudget, "stop", stop_and_signal)  # noqa: SLF001
        with pytest.raises(
            runner.ProviderInfrastructureError, match="credits unavailable"
        ):
            _run_full_arm(
                output=output,
                context=context,
                questions=questions,
                configuration=configuration,
                state=state,
                provider=provider,
            )
    assert len(provider.received) == 2
    assert tuple(state.run_state.answers) == (questions[1].item_id,)
    assert state.run_state.interrupted_answer_calls == 1
    assert len(state.run_state.interrupted_usages) == 1
    assert state.run_state.evaluator_cost_usd == Decimal("0.02")
    saved = ablation.AblationState.model_validate_json(
        (output / "state.json").read_bytes()
    )
    ablation._validate_state(
        state=saved, questions=questions, configuration=configuration
    )  # noqa: SLF001
    retry = _ChargedProvider()
    _run_full_arm(
        output=output,
        context=context,
        questions=questions,
        configuration=configuration,
        state=saved,
        provider=retry,
    )
    assert len(retry.received) == 2
    assert len(saved.run_state.answers) == 3
    assert saved.run_state.evaluator_cost_usd == Decimal("0.04")


def test_single_worker_preserves_native_post_call_budget_failure(
    tmp_path: Path,
) -> None:
    """Prior run charges still participate in the native final-answer cost check."""
    output = tmp_path / "serial-budget"
    context, questions, configuration, state = _full_arm(
        output=output, question_count=1, workers=1
    )
    state.run_state.preflight_usages.append(
        _usage(model="probe").model_copy(update={"cost_usd": Decimal("0.99")})
    )
    state.run_state.evaluator_cost_usd = Decimal("0.99")
    with pytest.raises(runner.ExecutionGuardError):
        _run_full_arm(
            output=output,
            context=context,
            questions=questions,
            configuration=configuration,
            state=state,
            provider=_ChargedProvider(),
            ceiling=Decimal("0.995"),
        )
    record = state.run_state.answers[questions[0].item_id]
    assert record.failure is not None and record.failure.kind == "accounting"
    assert state.run_state.evaluator_cost_usd == Decimal("1.00")


def test_shared_budget_stops_new_calls_after_known_concurrent_charges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Already admitted calls finish; the next RPC cannot pass the shared ceiling."""
    output = tmp_path / "budget"
    context, questions, configuration, state = _full_arm(
        output=output, question_count=3, workers=2
    )
    barrier = Barrier(parties=2, timeout=5)
    original = ablation._SharedAnswerBudget.charge  # noqa: SLF001

    def charge_together(
        self: ablation._SharedAnswerBudget, *, usage: ProviderCallUsage
    ) -> None:
        """Make both costs known before either first-wave answer can complete."""
        original(self, usage=usage)
        barrier.wait()

    monkeypatch.setattr(ablation._SharedAnswerBudget, "charge", charge_together)  # noqa: SLF001
    provider = _ChargedProvider()
    with pytest.raises(runner.ExecutionGuardError):
        _run_full_arm(
            output=output,
            context=context,
            questions=questions,
            configuration=configuration,
            state=state,
            provider=provider,
            ceiling=Decimal("0.015"),
        )
    assert len(provider.received) == 2
    assert state.run_state.evaluator_cost_usd == Decimal("0.02")
    assert len(state.run_state.answers) == 2
    assert state.run_state.interrupted_answer_calls == 0


def test_mcp_catalog_is_read_only_input_schema_only() -> None:
    """The answer model sees exactly public MCP read definitions, not result schemas."""
    tools = [
        {
            "name": descriptor.name,
            "description": descriptor.description,
            "inputSchema": descriptor.input_schema,
        }
        for descriptor in assured_tool_catalog()
    ]
    tools.extend(
        render_tools_list(
            [catalogue_tool(name) for name in OPEN_QUERY_TOOL_NAMES],
            project=False,
            path_ingest=False,
            read_only=True,
        )
    )

    catalog = ablation._mcp_catalog(  # noqa: SLF001
        server=cast(EngineMcpServer, _FakeMcpServer(tools=tools))
    )
    prompt = ablation._answer_template(profile="mcp").format(  # noqa: SLF001
        tools=json.dumps(
            [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.input_schema,
                }
                for tool in catalog
            ]
        ),
        trace="[]",
        guard_feedback="",
        answer_word_cap_instruction="",
        question="Where?",
    )

    assert {tool.name for tool in catalog} == {
        tool.name for tool in assured_tool_catalog()
    } | set(OPEN_QUERY_TOOL_NAMES)
    assert all(tool.mutates is False for tool in catalog)
    assert "result_schema" not in prompt
    assert "ingest" not in {tool.name for tool in catalog}
    assert "pipeline_readiness" not in {tool.name for tool in catalog}


def test_mcp_result_requires_one_json_text_block_and_honors_error_bit() -> None:
    """MCP framing never leaks into traces or hides an explicit tool failure."""
    assert ablation._decode_mcp_result(  # noqa: SLF001
        result={
            "content": [{"type": "text", "text": '{"answer":"Prague"}'}],
            "isError": False,
        }
    ) == {"answer": "Prague"}
    with pytest.raises(RetrievalToolError, match="bad query"):
        ablation._decode_mcp_result(  # noqa: SLF001
            result={"content": [{"type": "text", "text": "bad query"}], "isError": True}
        )
    with pytest.raises(RetrievalInfrastructureError, match="not JSON"):
        ablation._decode_mcp_result(  # noqa: SLF001
            result={"content": [{"type": "text", "text": "not-json"}], "isError": False}
        )

    with pytest.raises(MemoryApiError) as unavailable:
        ablation._decode_mcp_result(  # noqa: SLF001
            result={
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "error": {
                                    "status_code": 503,
                                    "detail": "database unavailable",
                                    "code": "pg_unavailable",
                                }
                            }
                        ),
                    }
                ],
                "isError": True,
            }
        )
    assert unavailable.value.status_code == 503
    assert unavailable.value.code == "pg_unavailable"
    with pytest.raises(SandboxRejection) as rejected:
        ablation._decode_mcp_result(  # noqa: SLF001
            result={
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "error": {
                                    "status_code": None,
                                    "detail": "query is not bounded",
                                    "code": "unbounded_recursion",
                                }
                            }
                        ),
                    }
                ],
                "isError": True,
            }
        )
    assert rejected.value.code is QueryErrorCode.UNBOUNDED_RECURSION


def test_remote_mcp_preserves_api_failure_status_for_the_answer_loop() -> None:
    """A service outage survives the MCP envelope as infrastructure failure."""

    class _UnavailableClient:
        def run_operation(self, **_values: object) -> object:
            raise MemoryApiError(
                status_code=503, detail="database unavailable", code="pg_unavailable"
            )

    server = EngineMcpServer(
        client=cast(MemoryClient, _UnavailableClient()),
        read_only=True,
        path_ingest=False,
    )

    with pytest.raises(MemoryApiError) as unavailable:
        ablation._decode_mcp_result(  # noqa: SLF001
            result=server.call_tool(name="facts_context", arguments={"query": "x"})
        )

    assert unavailable.value.status_code == 503
    assert unavailable.value.code == "pg_unavailable"


def test_p3_mcp_facade_preserves_bounded_mount_semantics(tmp_path: Path) -> None:
    """The portable P3 arm uses the existing validated P3 list/search/read code."""
    root = tmp_path / "p3"
    root.mkdir()
    write_corpus(root, "p3-v1")
    (root / "session.md").write_text("Alpha lives in Prague.\n", encoding="utf-8")
    mount = P3Mount(root=root, publications=publications("p3-v1"))
    facade = ablation._P3McpFacade(mount=mount)  # noqa: SLF001
    try:
        result = facade.call(name="p3_search", arguments={"query": "Prague"})
    finally:
        mount.close()

    assert result["matches"] == [
        {"path": "session.md", "line_number": 1, "text": "Alpha lives in Prague."}
    ]


def test_p3_marker_mismatch_fails_before_opening_an_answer_route(
    tmp_path: Path,
) -> None:
    """A local corpus from another publication cannot enter an ablation."""
    root = tmp_path / "p3"
    root.mkdir()
    write_corpus(root, "p3-other")

    with pytest.raises(RetrievalInfrastructureError, match="differs from readiness"):
        P3Mount(root=root, publications=publications("p3-expected"))


def test_live_source_is_revalidated_after_answer_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An MCP arm checks its source identity both before and after answering."""
    question = _question()
    checkpoint = SimpleNamespace(capabilities={"p3": SimpleNamespace(version="p3-v1")})
    context = SimpleNamespace(
        configuration=_configuration(),
        state=SimpleNamespace(
            ingests={},
            readiness={question.sample_id: checkpoint},
            # the recorded settlement itself is validated when a run loads
            identity_settlements={question.sample_id: object()},
        ),
    )
    observed: list[str] = []
    client = SimpleNamespace(revision="before")
    summary = SimpleNamespace()

    monkeypatch.setattr(runner, "_load_run", lambda **_values: context)
    monkeypatch.setattr(runner, "_sample_questions", lambda **_values: (question,))
    monkeypatch.setattr(runner, "_readiness_matches_protocol", lambda **_values: True)
    monkeypatch.setattr(ablation, "_guard_local_execution", lambda **_values: None)
    monkeypatch.setattr(
        ablation,
        "_guard_live_source",
        lambda **values: observed.append(values["client"].revision),
    )
    monkeypatch.setattr(ablation, "_mcp_catalog", lambda **_values: ())
    monkeypatch.setattr(
        ablation, "_load_or_create_output", lambda **_values: (object(), object())
    )
    monkeypatch.setattr(
        ablation, "_run_answers", lambda **_values: setattr(client, "revision", "after")
    )
    monkeypatch.setattr(ablation, "_run_judges", lambda **_values: None)
    monkeypatch.setattr(ablation, "_summarize", lambda **_values: summary)
    monkeypatch.setattr(ablation, "_atomic_model", lambda **_values: None)

    result = ablation.run_retrieval_ablation(
        run_dir=tmp_path / "source",
        sample_id=question.sample_id,
        profile="mcp",
        output=tmp_path / "output",
        p3_root=None,
        max_questions=1,
        max_agent_calls=9,
        max_judge_calls=1,
        max_evaluator_cost_usd=Decimal("1"),
        execute=True,
        answer_provider=cast(ModelProviderPort, object()),
        judge_provider=cast(ModelProviderPort, object()),
        client=cast(MemoryClient, client),
    )

    assert result is summary
    assert observed == ["before", "after"]


def test_native_access_failure_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing Codex login cannot be scored as a wrong benchmark answer."""

    class _UnavailableProvider:
        last_runtime_actions: tuple[dict[str, object], ...] = ()

        def __init__(self, **_values: object) -> None:
            pass

        def generate(self, **_values: object) -> object:
            raise CodexSubscriptionAccessError("run codex login")

    root = tmp_path / "p3"
    root.mkdir()
    monkeypatch.setattr(
        ablation, "CodexSubscriptionModelProvider", _UnavailableProvider
    )

    with pytest.raises(runner.ProviderInfrastructureError, match="unavailable"):
        ablation._native_answer_one(  # noqa: SLF001
            output=tmp_path / "output",
            question=_question(),
            state=RunState(
                protocol_name=PROTOCOL_NAME, protocol_fingerprint="fingerprint"
            ),
            profile="codex-p3",
            p3_root=root,
            mcp_tools=(),
            max_agent_calls=1,
            max_evaluator_cost_usd=Decimal("1"),
        )


@pytest.mark.parametrize(
    ("profile", "needs_p3", "needs_mcp"),
    (
        ("codex-p3", True, False),
        ("codex-p3-mcp", True, True),
        ("mcp", False, True),
        ("mcp-p3", True, True),
        ("full", True, True),
    ),
)
def test_cli_exposes_the_declared_profiles(
    profile: str, needs_p3: bool, needs_mcp: bool
) -> None:
    """The full profile also requires the live source and P3 publication."""
    argv = [
        "retrieval-ablation",
        "--run",
        "/tmp/source",
        "--sample",
        "conv-42",
        "--profile",
        profile,
        "--output",
        "/tmp/output",
        "--max-questions",
        "20",
        "--max-agent-calls",
        "180",
        "--max-judge-calls",
        "20",
        "--max-evaluator-cost-usd",
        "20",
        "--execute",
    ]
    if needs_p3:
        argv.extend(("--p3-root", "/tmp/p3"))
    args = _parser().parse_args(argv)

    assert args.profile == profile
    assert (args.p3_root is not None) is needs_p3
    assert (profile in {"codex-p3-mcp", "mcp", "mcp-p3", "full"}) == needs_mcp


@pytest.mark.parametrize("answer_model", (None, "test/alternative-model"))
@pytest.mark.parametrize("judge_model", (None, "test/alternative-judge"))
@pytest.mark.parametrize("api_timeout_seconds", (None, 600.0))
def test_full_prompt_is_frozen_and_resume_rejects_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer_model: str | None,
    judge_model: str | None,
    api_timeout_seconds: float | None,
) -> None:
    """Prompt trials bind exact bytes and never mutate the original answers."""
    monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
    context = _SyntheticContext(
        configuration=_configuration(),
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    output = tmp_path / "trial"
    values = {
        "output": output,
        "context": context,
        "questions": (_question(),),
        "sample_id": "conv-test",
        "profile": "full",
        "p3_inventory_sha256": "p3-v1",
        "mcp_tools": answer_tool_catalog(),
        "prompt_template": "Question: {question}\r\n",
        "answer_model": answer_model,
        "judge_model": judge_model,
        "api_timeout_seconds": api_timeout_seconds,
    }
    configuration, _state = ablation._load_or_create_output(**values)  # type: ignore[arg-type]  # noqa: SLF001
    assert configuration.answer_model == (answer_model or ANSWER_AGENT_MODEL)
    assert configuration.judge_model == (judge_model or JUDGE_MODEL)
    assert configuration.api_timeout_seconds == api_timeout_seconds
    if api_timeout_seconds is None:
        assert "api_timeout_seconds" not in configuration.model_dump()
    assert "use_current_judge_prompt" not in configuration.model_dump()
    assert configuration.source_processing_revision == "a" * 40
    assert configuration.ablation_runner_revision == "b" * 40
    assert (output / "answer-prompt.txt").read_bytes() == b"Question: {question}\r\n"
    ablation._load_or_create_output(**values)  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(**{**values, "prompt_template": "Changed"})  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(
            **{**values, "answer_model": "test/different-model"}
        )  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(**{**values, "answer_workers": 4})  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(**{**values, "api_timeout_seconds": 900.0})  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(
            **{**values, "judge_model": "test/different-judge"}
        )  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(
            **{**values, "questions": (_question(index=1),)}
        )  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(
            **{**values, "answer_provider_only": ("test-host",)}
        )  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(**{**values, "use_current_judge_prompt": True})  # type: ignore[arg-type]  # noqa: SLF001
    (output / "answer-prompt.txt").write_text("corrupt", encoding="utf-8")
    with pytest.raises(runner.BenchmarkRunError, match="frozen answer prompt changed"):
        ablation._load_or_create_output(**values)  # type: ignore[arg-type]  # noqa: SLF001
    assert context.state.answers == {}


@pytest.mark.parametrize("answer_model", (None, "test/alternative-model"))
def test_full_profile_calls_the_native_loop_with_source_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer_model: str | None
) -> None:
    """The native loop receives the frozen model while other settings stay fixed."""
    monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
    question = _question()
    context = _SyntheticContext(
        configuration=_configuration(),
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    output = tmp_path / "trial"
    tools = answer_tool_catalog()
    configuration, state = ablation._load_or_create_output(  # noqa: SLF001
        output=output,
        context=context,
        questions=(question,),
        sample_id="conv-test",
        profile="full",
        p3_inventory_sha256="p3-v1",
        mcp_tools=tools,
        prompt_template="General candidate: {question}",
        answer_model=answer_model,
    )
    observed: dict[str, object] = {}

    def capture_answer(**values: object) -> AnswerRecord:
        """Capture the native call without any paid provider requests."""
        observed.update(values)
        journal = cast(ModelProviderPort, values["provider"])
        reply = journal.generate(
            request=ModelRequest(
                model=str(values["answer_agent_model"]), prompt="test"
            ),
            response_type=AnswerAgentStep,
        )
        return _answer(question=question).model_copy(
            update={"reader_usage": reply.usage}
        )

    monkeypatch.setattr(runner, "_answer_one", capture_answer)
    client = cast(MemoryClient, object())
    mount = cast(P3Mount, object())
    ablation._run_answers(  # noqa: SLF001
        output=output,
        configuration=configuration,
        state=state,
        questions=(question,),
        context=context,
        profile="full",
        mount=mount,
        server=None,
        mcp_tools=tools,
        prompt_template="General candidate: {question}",
        client=client,
        answer_provider=_ChargedProvider(),
        max_agent_calls=9,
        max_evaluator_cost_usd=Decimal("1"),
    )
    assert observed["client"] is client
    assert observed["p3"] is mount
    assert observed["tools"] == tools and len(tools) == 22
    assert observed["answer_agent_model"] == (
        answer_model or context.configuration.answer_agent_model
    )
    assert observed["answer_agent_reasoning_effort"] == "high"
    assert observed["retrieval_budget"] == context.configuration.retrieval_budget
    assert observed["max_tool_calls_per_question"] == 8
    assert observed["max_agent_calls_per_question"] == 9
    assert observed["answer_reader_retry_budget"] == 2
    assert observed["answer_prompt_template"] == "General candidate: {question}"
    assert "mcp_tool_shape" not in observed
    assert "require_content_before_answer" not in observed
    assert tuple(state.run_state.answers) == (question.item_id,)
    assert context.state.answers == {}


def test_qualification_answers_with_the_published_run_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LoCoMo design §8.2: the D167 qualification answers and judges with the
    published run's settings through the comparison controls (§8.1):
    ``openai/gpt-6-luna-pro`` at high reasoning and temperature 0, retrieval
    ``k=50`` and ``candidate_k=200`` fixed by the source run."""
    monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
    source = _configuration().model_copy(
        update={"retrieval_budget": ContextRetrievalBudget(k=50, candidate_k=200)}
    )
    context = _SyntheticContext(
        configuration=source,
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    configuration, _ = ablation._load_or_create_output(  # noqa: SLF001
        output=tmp_path / "qualification",
        context=context,
        questions=(_question(),),
        sample_id="conv-test",
        profile="full",
        p3_inventory_sha256="p3-v1",
        mcp_tools=answer_tool_catalog(),
        prompt_template=protocol_for_key(DEFAULT_PROTOCOL_KEY).answer_prompt_template,
        answer_model="openai/gpt-6-luna-pro",
        answer_workers=8,
        judge_model="openai/gpt-6-luna-pro",
    )
    assert (
        configuration.answer_model,
        configuration.answer_reasoning_effort,
        configuration.answer_temperature,
        configuration.judge_model,
        configuration.judge_reasoning_effort,
        configuration.judge_temperature,
        configuration.answer_workers,
    ) == ("openai/gpt-6-luna-pro", "high", 0.0, "openai/gpt-6-luna-pro", "high", 0.0, 8)
    assert (source.retrieval_budget.k, source.retrieval_budget.candidate_k) == (50, 200)
    assert configuration.source_protocol_name == "RS-LoCoMo-Full-v50"


@pytest.mark.parametrize(
    ("profile", "answer_model", "message"),
    (
        ("mcp", "test/model", "requires --profile full"),
        ("codex-p3", "test/model", "requires --profile full"),
        ("full", "", "nonempty identifier"),
        ("full", "test/model ", "without whitespace"),
        ("full", "test/\nmodel", "without whitespace"),
    ),
)
def test_model_option_rejects_invalid_comparisons_before_source_access(
    tmp_path: Path, profile: ablation.AblationProfile, answer_model: str, message: str
) -> None:
    """Invalid options fail before reading a source or making paid calls."""
    with pytest.raises(runner.ExecutionGuardError, match=message):
        ablation.run_retrieval_ablation(
            run_dir=tmp_path / "missing-source",
            sample_id="conv-test",
            profile=profile,
            output=tmp_path / "output",
            p3_root=None,
            max_questions=20,
            max_agent_calls=180,
            max_judge_calls=20,
            max_evaluator_cost_usd=Decimal("2"),
            execute=True,
            answer_provider=None,
            judge_provider=cast(ModelProviderPort, object()),
            client=None,
            answer_model=answer_model,
        )


@pytest.mark.parametrize(
    ("options", "message"),
    (
        ({"answer_workers": 0}, "between 1 and 16"),
        ({"answer_workers": 17}, "between 1 and 16"),
        ({"api_timeout_seconds": 0}, "finite and positive"),
        ({"api_timeout_seconds": -1}, "finite and positive"),
        ({"api_timeout_seconds": float("inf")}, "finite and positive"),
        ({"api_timeout_seconds": float("nan")}, "finite and positive"),
        ({"answer_provider_only": ()}, "nonempty tags"),
        ({"answer_provider_only": ("bad tag",)}, "without whitespace"),
    ),
)
def test_parallel_and_provider_options_fail_before_source_access(
    tmp_path: Path, options: dict[str, object], message: str
) -> None:
    """Invalid execution knobs cannot begin source reads or paid calls."""
    with pytest.raises(runner.ExecutionGuardError, match=message):
        ablation.run_retrieval_ablation(
            run_dir=tmp_path / "missing",
            sample_id="conv-test",
            profile="full",
            output=tmp_path / "output",
            p3_root=None,
            max_questions=20,
            max_agent_calls=180,
            max_judge_calls=20,
            max_evaluator_cost_usd=Decimal("2"),
            execute=True,
            answer_provider=None,
            judge_provider=cast(ModelProviderPort, object()),
            client=None,
            **options,  # type: ignore[arg-type]
        )


def test_full_profile_rejects_judge_drift_and_incomplete_prompts() -> None:
    """A prompt comparison cannot silently change grading or omit the question."""
    protocol = protocol_for_key(DEFAULT_PROTOCOL_KEY)
    source = _configuration().model_copy(
        update={
            "execution_profile": protocol.execution_profile,
            "answer_schema_sha256": schema_sha256(model=protocol.answer_schema),
            "judge_prompt_sha256": prompt_sha256(
                template=protocol.judge_prompt_template
            ),
            "judge_schema_sha256": schema_sha256(model=protocol.judge_schema),
        }
    )
    context = _SyntheticContext(
        configuration=source,
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    ablation._guard_full_contract(context=context)  # noqa: SLF001
    context.configuration = source.model_copy(update={"judge_prompt_sha256": "changed"})
    with pytest.raises(runner.ExecutionGuardError, match="judge_prompt_sha256 changed"):
        ablation._guard_full_contract(context=context)  # noqa: SLF001
    ablation._guard_full_contract(  # noqa: SLF001
        context=context, use_current_judge_prompt=True
    )
    context.configuration = source.model_copy(
        update={"judge_prompt_sha256": "changed", "judge_schema_sha256": "changed"}
    )
    with pytest.raises(runner.ExecutionGuardError, match="judge_schema_sha256 changed"):
        ablation._guard_full_contract(  # noqa: SLF001
            context=context, use_current_judge_prompt=True
        )
    # a source without the identity settle step is not the current contract
    context.configuration = source.model_copy(
        update={"identity_settle_max_wait_s": None}
    )
    with pytest.raises(
        runner.ExecutionGuardError, match="identity_settle_max_wait_s changed"
    ):
        ablation._guard_full_contract(context=context)  # noqa: SLF001
    ablation._validate_full_prompt(  # noqa: SLF001
        template=protocol.answer_prompt_template, tools=answer_tool_catalog()
    )
    with pytest.raises(runner.ExecutionGuardError, match="invalid answer template"):
        ablation._validate_full_prompt(template="Answer immediately.", tools=())  # noqa: SLF001


def test_ablation_answers_wait_for_the_sample_identity_settlement() -> None:
    """LoCoMo design §5.1 holds for ablations as for ``answer``."""
    context = _SyntheticContext(
        configuration=_configuration(),
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    with pytest.raises(runner.ExecutionGuardError, match="identity settlement"):
        runner._require_identity_settlement(  # noqa: SLF001
            context=context,  # type: ignore[arg-type]
            sample_id="conv-test",
        )
    source = inspect.getsource(ablation.run_retrieval_ablation)
    assert (
        "runner._require_identity_settlement(context=context, sample_id=sample_id)"
        in (source)
    )


def test_full_historical_name_requires_the_exact_current_nonprompt_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prompt-only source names are readable while stage and build drift fail."""
    protocol = protocol_for_key(DEFAULT_PROTOCOL_KEY)
    source = _configuration().model_copy(
        update={
            "protocol_name": "archived-prompt-name",
            "execution_profile": protocol.execution_profile,
            "answer_schema_sha256": schema_sha256(model=protocol.answer_schema),
            "judge_prompt_sha256": prompt_sha256(
                template=protocol.judge_prompt_template
            ),
            "judge_schema_sha256": schema_sha256(model=protocol.judge_schema),
        }
    )
    context = _SyntheticContext(
        configuration=source,
        state=RunState(
            protocol_name=source.protocol_name, protocol_fingerprint="source"
        ),
    )
    checkpoint = PipelineReadinessReport.model_validate(
        {"ready": True, "versions": [], "build_revision": "a" * 40, "capabilities": {}}
    )
    observed: list[str] = []

    def matches(**values: object) -> bool:
        """Observe the contract checked without registering a historical protocol."""
        observed.append(str(values["protocol_name"]))
        return True

    monkeypatch.setattr(runner, "_readiness_matches_protocol", matches)
    monkeypatch.setattr(runner, "_require_exact_live_ingests", lambda **_values: None)
    client = SimpleNamespace(
        pipeline_readiness=lambda **_values: checkpoint,
        describe_query_space=lambda: {
            "surface_manifest_hash": source.surface_manifest_hash
        },
        list_operations=assured_tool_catalog,
    )
    values = {
        "context": context,
        "sample_id": "conv-test",
        "version_ids": (),
        "checkpointed": checkpoint,
        "client": cast(MemoryClient, client),
        "canonical_full": True,
    }
    ablation._guard_live_source(**values)  # type: ignore[arg-type]  # noqa: SLF001
    assert observed == [protocol.name]
    client.pipeline_readiness = lambda **_values: checkpoint.model_copy(
        update={"build_revision": "c" * 40}
    )
    with pytest.raises(runner.ExecutionGuardError, match="live readiness differs"):
        ablation._guard_live_source(**values)  # type: ignore[arg-type]  # noqa: SLF001
    context.configuration = source.model_copy(
        update={
            "execution_profile": protocol.execution_profile.model_copy(
                update={"ingest_component_versions": {"extract_claims": "different"}}
            )
        }
    )
    with pytest.raises(runner.ExecutionGuardError, match="execution_profile changed"):
        ablation._guard_live_source(**values)  # type: ignore[arg-type]  # noqa: SLF001


@pytest.mark.parametrize("api_timeout_seconds", (None, 600.0))
def test_full_cli_pins_flex_routing_and_saved_http_timeout(
    monkeypatch: pytest.MonkeyPatch, api_timeout_seconds: float | None
) -> None:
    """Standalone trials enforce canonical provider routing without ambient exports."""
    protocol = protocol_for_key(DEFAULT_PROTOCOL_KEY)
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "offline-test")
    monkeypatch.delenv("REMEMBERSTACK_OPENROUTER_CHAT_PROVIDER_ONLY", raising=False)
    monkeypatch.delenv("REMEMBERSTACK_OPENROUTER_CHAT_PROVIDER_ORDER", raising=False)
    monkeypatch.setattr(cli, "run_protocol", lambda **_values: protocol)
    monkeypatch.setattr(cli, "run_api_timeout_seconds", lambda **_values: 321.0)
    monkeypatch.setattr(cli, "build_generation_recorder", lambda **_values: None)
    settings_seen: list[OpenRouterSettings] = []
    timeouts: list[float] = []
    forwarded: list[dict[str, object]] = []

    def provider(
        *, settings: OpenRouterSettings, recorder: object
    ) -> ModelProviderPort:
        """Capture construction without creating a model client."""
        settings_seen.append(settings)
        return cast(ModelProviderPort, object())

    class Client:
        """Context manager that captures the selected source HTTP budget."""

        def __init__(self, *, timeout: float) -> None:
            timeouts.append(timeout)

        def __enter__(self) -> "Client":
            """Expose the fake read client."""
            return self

        def __exit__(self, *_values: object) -> None:
            """Close without performing any API operation."""

    monkeypatch.setattr(cli, "OpenRouterModelProvider", provider)
    monkeypatch.setattr(cli, "MemoryClient", Client)

    def execute(**values: object) -> object:
        """Capture selection and judge configuration without paid work."""
        forwarded.append(values)
        return SimpleNamespace(model_dump_json=lambda: "{}")

    monkeypatch.setattr(cli, "run_retrieval_ablation", execute)
    assert (
        cli.main(
            [
                "retrieval-ablation",
                "--run",
                "/tmp/source",
                "--sample",
                "conv-test",
                "--profile",
                "full",
                "--output",
                "/tmp/trial",
                "--p3-root",
                "/tmp/p3",
                "--judge-model",
                "test/alternative-judge",
                "--item",
                "conv-test/qa/0000",
                "--max-questions",
                "20",
                "--max-agent-calls",
                "180",
                "--max-judge-calls",
                "20",
                "--max-evaluator-cost-usd",
                "2",
                "--execute",
                *(
                    []
                    if api_timeout_seconds is None
                    else ["--api-timeout-seconds", str(api_timeout_seconds)]
                ),
            ]
        )
        == 0
    )
    assert len(settings_seen) == 2
    for settings in settings_seen:
        assert settings.chat_provider_only == ["openai/flex", "openai"]
        assert settings.chat_provider_order == ["openai/flex", "openai"]
    assert timeouts == [api_timeout_seconds or 321.0]
    assert forwarded[0]["api_timeout_seconds"] == api_timeout_seconds
    assert forwarded[0]["judge_model"] == "test/alternative-judge"
    assert forwarded[0]["item_ids"] == ("conv-test/qa/0000",)


@pytest.mark.parametrize(
    ("items", "message"),
    (
        ((), "distinct selected IDs"),
        (("conv-test/qa/0000", "conv-test/qa/0000"), "distinct selected IDs"),
        (("conv-other/qa/0000",), "not in the selected sample"),
        (("conv-test/qa/0002", "conv-test/qa/0000"), "captured selection"),
    ),
)
def test_subset_selection_is_validated_before_live_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    items: tuple[str, ...],
    message: str,
) -> None:
    """Select canonical-order questions without changing the source or paying."""
    questions = tuple(_question(index=index) for index in range(3))
    context = _SyntheticContext(
        configuration=_configuration(),
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    monkeypatch.setattr(runner, "_load_run", lambda **_values: context)
    monkeypatch.setattr(runner, "_sample_questions", lambda **_values: questions)
    captured: list[tuple[LoCoMoQuestion, ...]] = []

    def capture(**values: object) -> None:
        """Stop after selection, before readiness, output writes or model calls."""
        captured.append(cast(tuple[LoCoMoQuestion, ...], values["questions"]))
        raise runner.ExecutionGuardError("captured selection")

    monkeypatch.setattr(ablation, "_guard_local_execution", capture)
    with pytest.raises(runner.ExecutionGuardError, match=message):
        ablation.run_retrieval_ablation(
            run_dir=tmp_path / "source",
            sample_id="conv-test",
            profile="full",
            output=tmp_path / "output",
            p3_root=None,
            max_questions=2,
            max_agent_calls=18,
            max_judge_calls=2,
            max_evaluator_cost_usd=Decimal("1"),
            execute=True,
            answer_provider=None,
            judge_provider=cast(ModelProviderPort, object()),
            client=None,
            item_ids=items,
        )
    if message == "captured selection":
        assert captured == [(questions[0], questions[2])]
    else:
        assert captured == []
    assert context.state.answers == {} and not (tmp_path / "output").exists()


def test_judging_uses_the_recorded_override_and_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A judge override controls actual execution, not just saved metadata."""
    _context, questions, configuration, state = _full_arm(
        output=tmp_path, question_count=1, workers=1
    )
    configuration = configuration.model_copy(update={"judge_model": "test/judge"})
    state.run_state.answers[questions[0].item_id] = _answer(question=questions[0])
    observed: dict[str, object] = {}

    def judge(**values: object) -> JudgeRecord:
        """Capture the grader request without sending a provider call."""
        observed.update(values)
        return JudgeRecord(
            item_id=questions[0].item_id,
            label="CORRECT",
            model_called=True,
            usage=_usage(model=str(values["judge_model"])),
        )

    monkeypatch.setattr(runner, "_judge_answer", judge)
    ablation._run_judges(  # noqa: SLF001
        output=tmp_path,
        configuration=configuration,
        state=state,
        questions=questions,
        judge_provider=cast(ModelProviderPort, object()),
        max_judge_calls=1,
        max_evaluator_cost_usd=Decimal("1"),
    )
    assert observed["judge_model"] == "test/judge"
    assert observed["judge_reasoning_effort"] == "high"
    assert observed["judge_temperature"] == configuration.judge_temperature
    assert state.run_state.judges[questions[0].item_id].label == "CORRECT"


@pytest.mark.parametrize("drift", (False, True))
def test_live_source_ignores_probe_time_but_rejects_serving_drift(
    monkeypatch: pytest.MonkeyPatch, drift: bool
) -> None:
    """A fresh observation is compatible; a changed build still blocks spending."""
    timestamp = "2026-09-14T12:00:00Z"
    checkpointed = PipelineReadinessReport.model_validate(
        {
            "ready": True,
            "versions": [],
            "build_revision": "a" * 40,
            "capabilities": {
                name: {
                    "required": True,
                    "ready": True,
                    "checked_at": timestamp,
                    "reason": "ready",
                }
                for name in ("pipeline", "p1", "live_graph", "p3")
            },
        }
    )
    payload = checkpointed.model_dump(mode="json")
    for capability in payload["capabilities"].values():
        capability["checked_at"] = "2026-09-14T12:01:00Z"
    if drift:
        payload["build_revision"] = "c" * 40
    live = PipelineReadinessReport.model_validate(payload)
    client = SimpleNamespace(
        pipeline_readiness=lambda **_values: live,
        describe_query_space=lambda: {"surface_manifest_hash": "surface-hash"},
        list_operations=assured_tool_catalog,
    )
    context = _SyntheticContext(
        configuration=_configuration(),
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    monkeypatch.setattr(runner, "_readiness_matches_protocol", lambda **_values: True)
    monkeypatch.setattr(runner, "_require_exact_live_ingests", lambda **_values: None)
    if drift:
        with pytest.raises(runner.ExecutionGuardError, match="live readiness differs"):
            ablation._guard_live_source(  # noqa: SLF001
                context=context,
                sample_id="conv-test",
                version_ids=(),
                checkpointed=checkpointed,
                client=cast(MemoryClient, client),
            )
    else:
        ablation._guard_live_source(  # noqa: SLF001
            context=context,
            sample_id="conv-test",
            version_ids=(),
            checkpointed=checkpointed,
            client=cast(MemoryClient, client),
        )


def test_ablation_output_resumes_without_touching_source_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resumed arm retains its own answers and leaves the source run unchanged."""
    monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
    source_state = RunState(
        protocol_name=PROTOCOL_NAME, protocol_fingerprint="source-fingerprint"
    )
    context = _SyntheticContext(configuration=_configuration(), state=source_state)
    question = _question()
    output = tmp_path / "ablation"

    configuration, state = ablation._load_or_create_output(  # noqa: SLF001
        output=output,
        context=context,
        questions=(question,),
        sample_id="conv-test",
        profile="codex-p3",
        p3_inventory_sha256="p3-v1",
        mcp_tools=(),
    )
    state.run_state.answers[question.item_id] = _answer(question=question)
    state.action_usage[question.item_id] = ablation.ActionUsage(
        item_id=question.item_id, total=1, shell=1, mcp=0
    )
    ablation._atomic_model(  # noqa: SLF001
        path=output / "state.json", value=state
    )
    resumed_configuration, resumed_state = ablation._load_or_create_output(  # noqa: SLF001
        output=output,
        context=context,
        questions=(question,),
        sample_id="conv-test",
        profile="codex-p3",
        p3_inventory_sha256="p3-v1",
        mcp_tools=(),
    )

    assert resumed_configuration == configuration
    assert tuple(resumed_state.run_state.answers) == (question.item_id,)
    assert source_state.answers == {}
    assert resumed_state.audit_status == "pending"


def test_summary_counts_failures_and_route_utilization() -> None:
    """Scores retain the denominator and disclose shell-versus-MCP use."""
    question = _question()
    missing = _question(index=1)
    configuration = ablation.AblationConfiguration.model_validate(
        {
            **ablation._configuration_base(  # noqa: SLF001
                context=_SyntheticContext(
                    configuration=_configuration(),
                    state=RunState(
                        protocol_name=PROTOCOL_NAME,
                        protocol_fingerprint="source-fingerprint",
                    ),
                ),
                questions=(question, missing),
                sample_id="conv-test",
                profile="codex-p3-mcp",
                p3_inventory_sha256="p3-v1",
                mcp_tools=(),
            ),
            "created_at": datetime.now(timezone.utc),
            "fingerprint": "f" * 64,
        }
    )
    answer = _answer(question=question)
    state = ablation.AblationState(
        fingerprint=configuration.fingerprint,
        run_state=RunState(
            protocol_name=PROTOCOL_NAME,
            protocol_fingerprint=configuration.fingerprint,
            answers={question.item_id: answer},
            judges={
                question.item_id: JudgeRecord(
                    item_id=question.item_id,
                    label="CORRECT",
                    model_called=True,
                    usage=_usage(model=JUDGE_MODEL),
                    latency_ms=1,
                )
            },
        ),
        action_usage={
            question.item_id: ablation.ActionUsage(
                item_id=question.item_id, total=3, shell=2, mcp=1
            )
        },
        audit_status="pending",
    )

    summary = ablation._summarize(  # noqa: SLF001
        configuration=configuration, state=state, questions=(question, missing)
    )

    assert summary.judge_correct == 1
    assert summary.questions == 2
    assert summary.judge_percent == 50
    assert summary.failures == {"missing_answer": 1, "missing_judge": 1}
    assert summary.runtime_actions == 3
    assert summary.shell_actions == 2
    assert summary.mcp_actions == 1
    assert summary.questions_using_mcp == 1
    assert summary.audit_status == "pending"


def test_clean_review_requires_runtime_audit_coverage(tmp_path: Path) -> None:
    """A native run cannot be declared comparable without every answer audit."""
    with pytest.raises(runner.BenchmarkRunError, match="unavailable"):
        ablation._require_codex_audit_coverage(  # noqa: SLF001
            output=tmp_path, item_ids=("conv/qa/0000",)
        )

    (tmp_path / "codex-runtime-answer.jsonl").write_text(
        json.dumps({"schema": "CodexRuntimeAudit/v1", "stage": "answer:conv/qa/0000"})
        + "\n",
        encoding="utf-8",
    )

    ablation._require_codex_audit_coverage(  # noqa: SLF001
        output=tmp_path, item_ids=("conv/qa/0000",)
    )


def test_codex_hybrid_overrides_are_secret_free_and_read_only() -> None:
    """The subprocess gets env names and an allowlist, never credential values."""
    overrides = ablation._codex_mcp_overrides(  # noqa: SLF001
        tool_names=frozenset({"facts_context"})
    )
    joined = "\n".join(overrides)

    assert '-m", "remember", "mcp", "--read-only' in joined
    assert "enabled_tools" in joined
    assert "facts_context" in joined
    assert "env_vars" in joined
    assert "REMEMBER_API_KEY" in joined
    assert "Bearer " not in joined


def _configuration() -> RunConfiguration:
    """Return the smallest source identity consumed by ablation helpers."""
    return RunConfiguration(
        protocol_name=PROTOCOL_NAME,
        adapter_version="synthetic",
        prepared_at=datetime(2026, 9, 14, tzinfo=timezone.utc),
        repository_revision="a" * 40,
        dataset_path="/data/locomo10.json",
        dataset_commit="dataset-commit",
        dataset_sha256="dataset-hash",
        tier="development",
        manifest_sha256="manifest-hash",
        item_ids_sha256="item-hash",
        documents_sha256="document-hash",
        item_count=1,
        sample_ids=("conv-test",),
        surface_manifest_hash="surface-hash",
        tool_catalog_sha256="catalog-hash",
        answer_prompt_sha256="answer-prompt-hash",
        judge_prompt_sha256="judge-prompt-hash",
        answer_schema_sha256="answer-schema-hash",
        judge_schema_sha256="judge-schema-hash",
        identity_settle_max_wait_s=1800,
        protocol_fingerprint="source-fingerprint",
    )


def _question(*, index: int = 0) -> LoCoMoQuestion:
    """Return one retained synthetic question."""
    return LoCoMoQuestion(
        item_id=f"conv-test/qa/{index:04d}",
        sample_id="conv-test",
        question="Where does Alpha live?",
        answer="Prague",
        evidence=("D1:1",),
        category=4,
    )


def _answer(*, question: LoCoMoQuestion) -> AnswerRecord:
    """Return one successful answer for resume and summary tests."""
    return AnswerRecord(
        item_id=question.item_id,
        sample_id=question.sample_id,
        category=4,
        question=question.question,
        gold_answer=question.answer or "",
        gold_evidence=question.evidence,
        retrieval_succeeded=True,
        retrieval_latency_ms=1,
        reader_called=True,
        agent_call_count=1,
        reader_attempts=1,
        reader_latency_ms=1,
        generated_answer="Prague",
        reader_usage=_usage(model=ANSWER_AGENT_MODEL),
    )


def _usage(*, model: str) -> ProviderCallUsage:
    """Return deterministic provider accounting."""
    return ProviderCallUsage(
        model_name=model,
        tokens_in=10,
        tokens_out=1,
        cost_usd=Decimal("0.01"),
        latency_ms=1,
    )


def test_current_judge_opt_in_is_frozen_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Current-prompt scoring is an explicit immutable evaluation choice."""
    monkeypatch.setattr(runner, "_repository_revision", lambda: "b" * 40)
    context = _SyntheticContext(
        configuration=_configuration(),
        state=RunState(protocol_name=PROTOCOL_NAME, protocol_fingerprint="source"),
    )
    values = {
        "output": tmp_path / "trial",
        "context": context,
        "questions": (_question(),),
        "sample_id": "conv-test",
        "profile": "full",
        "p3_inventory_sha256": "p3-v1",
        "mcp_tools": answer_tool_catalog(),
        "prompt_template": "Question: {question}",
        "use_current_judge_prompt": True,
    }
    configuration, _state = ablation._load_or_create_output(**values)  # type: ignore[arg-type]  # noqa: SLF001
    assert configuration.model_dump()["use_current_judge_prompt"] is True
    ablation._load_or_create_output(**values)  # type: ignore[arg-type]  # noqa: SLF001
    with pytest.raises(runner.BenchmarkRunError, match="identity changed"):
        ablation._load_or_create_output(  # type: ignore[arg-type]  # noqa: SLF001
            **{**values, "use_current_judge_prompt": False}
        )
