"""Provider-accounting proofs for the shipped OpenRouter adapter."""

from decimal import Decimal
import json
from pathlib import Path
import stat
from typing import Annotated
from unittest.mock import Mock

import httpx
from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError
import pytest

from rememberstack.adapters import OpenRouterModelProvider
from rememberstack.adapters import OpenRouterProviderError
from rememberstack.adapters import OpenRouterSettings
from rememberstack.adapters.generation_recorder import GenerationRecord
from rememberstack.adapters.openrouter import _strict_json_schema
from rememberstack.adapters.openrouter import _throttle_wait_s
from rememberstack.adapters.openrouter import _usage
from rememberstack.adapters.openrouter import StrictSchemaError
from rememberstack.model import ClaimifyResponse
from rememberstack.model import EmbeddingRequest
from rememberstack.model import FactLabelResponse
from rememberstack.model import FallbackStructureResponse
from rememberstack.model import ModelRequest
from rememberstack.model import NormalizationResponse
from rememberstack.model import ProviderAccountingError
from rememberstack.model import ReasoningEffort
from rememberstack.model import RoleClassificationResponse
from rememberstack.model import SelectionResponse
from rememberstack.model import SkeletonCheckResponse
from rememberstack.model import T4Selection
from rememberstack.workers.base import _dependency_unavailable


class _Answer(BaseModel):
    """Minimal structured response for adapter-only temperature tests."""

    answer: Annotated[str, Field(min_length=1)]


def test_usage_keeps_exact_cost_and_defaults_embedding_output_tokens() -> None:
    """Parse required accounting without introducing float rounding."""
    usage = _usage(
        body={
            "model": "resolved/provider-model",
            "usage": {"prompt_tokens": 17, "cost": "0.000123"},
        },
        latency_ms=9,
    )

    assert usage.model_name == "resolved/provider-model"
    assert usage.tokens_in == 17
    assert usage.tokens_out == 0
    assert usage.cost_usd == Decimal("0.000123")
    assert usage.latency_ms == 9


def test_chat_usage_requires_completion_tokens() -> None:
    """A completed chat call cannot borrow the embedding-only zero default."""
    with pytest.raises(ProviderAccountingError, match="incomplete completion usage"):
        _usage(
            body={
                "model": "resolved/provider-model",
                "usage": {"prompt_tokens": 17, "cost": "0.000123"},
            },
            latency_ms=9,
            require_output_tokens=True,
        )


@pytest.mark.parametrize(
    "body",
    (
        {},
        {"usage": {"prompt_tokens": 1}},
        {"usage": {"prompt_tokens": 1, "cost": "0.1"}},
        {"usage": {"prompt_tokens": 1, "cost": "not-a-number"}},
    ),
)
def test_usage_fails_closed_when_required_accounting_is_unusable(
    body: dict[str, object],
) -> None:
    """Never let a worker interpret absent or malformed provider cost as zero."""
    with pytest.raises(ProviderAccountingError):
        _usage(body=body, latency_ms=1)


def test_generation_recovers_missing_inline_usage_from_generation_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the completed generation's accounting without generating twice."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    metadata_requests: list[str] = []

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/chat/completions"
        assert payload["model"] == "openai/gpt-5.6-luna"
        return {
            "id": "gen-accounting-fallback",
            "model": "openai/gpt-5.6-luna",
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    def get_generation(*, generation_id: str) -> dict[str, object]:
        metadata_requests.append(generation_id)
        return {
            "data": {
                "id": "gen-accounting-fallback",
                "model": "openai/gpt-5.6-luna",
                "tokens_prompt": 17,
                "tokens_completion": 4,
                "total_cost": "0.00021",
            }
        }

    monkeypatch.setattr(provider, "_post", post)
    monkeypatch.setattr(provider, "_get_generation", get_generation)
    try:
        generated = provider.generate(
            request=ModelRequest(
                model="openai/gpt-5.6-luna", prompt="Where is the meeting?"
            ),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert generated.output.answer == "Prague"
    assert generated.usage.tokens_in == 17
    assert generated.usage.tokens_out == 4
    assert generated.usage.cost_usd == Decimal("0.00021")
    assert metadata_requests == ["gen-accounting-fallback"]


def test_generation_accounting_fallback_polls_but_stays_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Briefly poll asynchronous metadata, then reject unusable accounting."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    metadata_requests: list[str] = []

    monkeypatch.setattr(
        provider,
        "_post",
        lambda **_kwargs: {
            "id": "gen-no-accounting",
            "model": "openai/gpt-5.6-luna",
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        },
    )

    def get_generation(*, generation_id: str) -> dict[str, object]:
        metadata_requests.append(generation_id)
        return {"data": {"id": "gen-no-accounting", "model": "openai/gpt-5.6-luna"}}

    monkeypatch.setattr(provider, "_get_generation", get_generation)
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.time.sleep", lambda _delay: None
    )
    try:
        with pytest.raises(
            ProviderAccountingError, match="generation metadata did not recover"
        ):
            provider.generate(
                request=ModelRequest(
                    model="openai/gpt-5.6-luna", prompt="Where is the meeting?"
                ),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert metadata_requests == ["gen-no-accounting"] * 5


def test_generation_accounting_fallback_tolerates_metadata_visibility_lag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A completed generation can remain 404 briefly before metadata appears."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    metadata_requests: list[str] = []

    monkeypatch.setattr(
        provider,
        "_post",
        lambda **_kwargs: {
            "id": "gen-delayed-accounting",
            "model": "openai/gpt-5.6-luna",
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        },
    )

    def get_generation(*, generation_id: str) -> dict[str, object]:
        metadata_requests.append(generation_id)
        if len(metadata_requests) < 5:
            raise OpenRouterProviderError("OpenRouter /generation returned 404")
        return {
            "data": {
                "id": generation_id,
                "model": "openai/gpt-5.6-luna",
                "tokens_prompt": 17,
                "tokens_completion": 4,
                "total_cost": "0.00021",
            }
        }

    monkeypatch.setattr(provider, "_get_generation", get_generation)
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.time.sleep", lambda _delay: None
    )
    try:
        generated = provider.generate(
            request=ModelRequest(
                model="openai/gpt-5.6-luna", prompt="Where is the meeting?"
            ),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert generated.output.answer == "Prague"
    assert generated.usage.tokens_in == 17
    assert generated.usage.tokens_out == 4
    assert generated.usage.cost_usd == Decimal("0.00021")
    assert metadata_requests == ["gen-delayed-accounting"] * 5


@pytest.mark.parametrize(
    "data",
    (
        {
            "id": "different-generation",
            "model": "openai/gpt-5.6-luna",
            "tokens_prompt": 17,
            "tokens_completion": 4,
            "total_cost": "0.00021",
        },
        {
            "id": "gen-incomplete-accounting",
            "model": "openai/gpt-5.6-luna",
            "tokens_prompt": 17,
            "total_cost": "0.00021",
        },
    ),
)
def test_generation_metadata_must_match_and_include_completion_tokens(
    monkeypatch: pytest.MonkeyPatch, data: dict[str, object]
) -> None:
    """Never attribute another generation or partial token counts to this call."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    monkeypatch.setattr(
        provider,
        "_post",
        lambda **_kwargs: {
            "id": "gen-incomplete-accounting",
            "model": "openai/gpt-5.6-luna",
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        },
    )
    monkeypatch.setattr(provider, "_get_generation", lambda **_kwargs: {"data": data})
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.time.sleep", lambda _delay: None
    )
    try:
        with pytest.raises(ProviderAccountingError):
            provider.generate(
                request=ModelRequest(
                    model="openai/gpt-5.6-luna", prompt="Where is the meeting?"
                ),
                response_type=_Answer,
            )
    finally:
        provider._client.close()


def test_generation_accounting_lookup_uses_exact_bounded_metadata_request() -> None:
    """The fallback is a bounded GET for one existing id, never another POST."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="test-key", timeout_s=120.0)
    )

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/v1/generation"
        assert request.url.params["id"] == "gen-existing"
        assert request.extensions["timeout"]["read"] == 10.0
        return httpx.Response(200, json={"data": {"id": "gen-existing"}})

    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        headers={"Authorization": "Bearer test-key"},
        transport=httpx.MockTransport(handle),
    )
    try:
        body = provider._get_generation(generation_id="gen-existing")
    finally:
        provider._client.close()

    assert body == {"data": {"id": "gen-existing"}}


def test_in_flight_budget_exhaustion_retries_with_bounded_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Honor OpenRouter's transient reservation window inside one worker attempt."""
    calls = 0
    sleeps: list[float] = []

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 3:
            return httpx.Response(
                402,
                json={
                    "error": {
                        "metadata": {
                            "reason": "in_flight_budget_exhausted",
                            "headers": {"Retry-After": "17"},
                        }
                    }
                },
            )
        return httpx.Response(200, json={"ok": True})

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", sleeps.append)
    try:
        body = provider._post(path="/chat/completions", payload={"model": "test"})
    finally:
        provider._client.close()

    assert body == {"ok": True}
    assert calls == 4
    assert sleeps == [17.0, 17.0, 17.0]


def test_other_payment_failures_are_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A normal 402 remains an immediate provider error."""
    calls = 0
    sleeps: list[float] = []

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            402, json={"error": {"metadata": {"reason": "insufficient_credits"}}}
        )

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", sleeps.append)
    try:
        with pytest.raises(OpenRouterProviderError, match="returned 402"):
            provider._post(path="/chat/completions", payload={"model": "test"})
    finally:
        provider._client.close()

    assert calls == 1
    assert sleeps == []


def test_upstream_429_retries_with_retry_after_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shared-pool 429 waits out the overload inside one worker attempt."""
    calls = 0
    sleeps: list[float] = []

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return httpx.Response(
                429,
                json={"error": {"message": "temporarily rate-limited upstream"}},
                headers={"Retry-After": "3"},
            )
        return httpx.Response(200, json={"ok": True})

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", sleeps.append)
    try:
        body = provider._post(path="/chat/completions", payload={"model": "test"})
    finally:
        provider._client.close()

    assert body == {"ok": True}
    assert calls == 3
    assert sleeps == [3.0, 3.0]


def test_persistent_upstream_429_fails_after_bounded_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hot pool gets linear backoff, not an unbounded stall or a hot loop."""
    calls = 0
    sleeps: list[float] = []

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429, json={"error": {"message": "temporarily rate-limited upstream"}}
        )

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", sleeps.append)
    try:
        with pytest.raises(OpenRouterProviderError, match="returned 429"):
            provider._post(path="/chat/completions", payload={"model": "test"})
    finally:
        provider._client.close()

    assert calls == 4
    assert sleeps == [2.0, 4.0, 6.0]


def test_non_overload_failures_are_never_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 400 remains an immediate provider error under the overload retry."""
    calls = 0
    sleeps: list[float] = []

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", sleeps.append)
    try:
        with pytest.raises(OpenRouterProviderError, match="returned 400"):
            provider._post(path="/chat/completions", payload={"model": "test"})
    finally:
        provider._client.close()

    assert calls == 1
    assert sleeps == []


@pytest.mark.parametrize(
    ("settings_override", "expected"),
    (({}, 32_000), ({"max_completion_tokens": None}, None)),
)
def test_generation_forwards_configured_max_completion_tokens(
    monkeypatch: pytest.MonkeyPatch,
    settings_override: dict[str, object],
    expected: int | None,
) -> None:
    """The 32k default is sent, while explicit None leaves provider defaults."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings.model_validate(
            {"api_key": "test-key", **settings_override}
        )
    )
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        observed.update(payload)
        assert path == "/chat/completions"
        return {
            "model": "z-ai/glm-5.2",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.generate(
            request=ModelRequest(model="z-ai/glm-5.2", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert ("max_tokens" in observed) is (expected is not None)
    assert observed.get("max_tokens") == expected


def test_max_completion_tokens_empty_env_uses_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compose's empty forwarded value keeps the deliberate 32k default."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_MAX_COMPLETION_TOKENS", "")

    settings = OpenRouterSettings(api_key="test-key")

    assert settings.max_completion_tokens == 32_000


@pytest.mark.parametrize("invalid", (0, -1, "not-an-integer"))
def test_max_completion_tokens_rejects_invalid_values(invalid: object) -> None:
    """Zero, negative, and malformed caps cannot silently reach OpenRouter."""
    with pytest.raises(ValidationError) as raised:
        OpenRouterSettings.model_validate(
            {"api_key": "test-key", "max_completion_tokens": invalid}
        )

    assert raised.value.errors()[0]["loc"] == ("max_completion_tokens",)


@pytest.mark.parametrize(("temperature", "present"), ((None, False), (0.0, True)))
def test_generation_forwards_temperature_only_when_declared(
    monkeypatch: pytest.MonkeyPatch, temperature: float | None, present: bool
) -> None:
    """Protocol calls freeze temperature without changing existing callers."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        observed.update(payload)
        assert path == "/chat/completions"
        return {
            "model": "openai/gpt-4o-mini",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.generate(
            request=ModelRequest(
                model="openai/gpt-4o-mini", prompt="Where?", temperature=temperature
            ),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert ("temperature" in observed) is present
    if present:
        assert observed["temperature"] == 0.0


@pytest.mark.parametrize(
    ("configured", "expected"),
    ((None, None), ("", None), ("  ", None), ("none", {"effort": "none"})),
)
def test_generation_forwards_configured_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
    configured: str | None,
    expected: dict[str, str] | None,
) -> None:
    """A deployment can disable unnecessary reasoning without changing its model."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings.model_validate(
            {"api_key": "test-key", "reasoning_effort": configured}
        )
    )
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        observed.update(payload)
        assert path == "/chat/completions"
        return {
            "model": "deepseek/deepseek-v4-flash",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.generate(
            request=ModelRequest(model="deepseek/deepseek-v4-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert observed.get("reasoning") == expected


def test_generation_per_model_reasoning_effort_map_overrides_global(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#155: a model's map entry wins over the global effort pin."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings.model_validate(
            {
                "api_key": "test-key",
                "reasoning_effort": "high",
                "reasoning_effort_map": {
                    "z-ai/glm-4.7-flash": "none",
                    "openai/gpt-5.6-luna": "high",
                },
            }
        )
    )
    observed: list[dict[str, object]] = []

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        observed.append(dict(payload))
        assert path == "/chat/completions"
        return {
            "model": str(payload["model"]),
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        for model in ("z-ai/glm-4.7-flash", "openai/gpt-5.6-luna", "other/model"):
            provider.generate(
                request=ModelRequest(model=model, prompt="Where?"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert [item.get("reasoning") for item in observed] == [
        {"effort": "none"},  # map override
        {"effort": "high"},  # map entry equals global but still explicit
        {"effort": "high"},  # absent from map → global fallback
    ]


@pytest.mark.parametrize(
    ("request_effort", "expected"), (("none", {"effort": "none"}), (None, None))
)
def test_generation_request_reasoning_effort_overrides_environment_map(
    monkeypatch: pytest.MonkeyPatch,
    request_effort: ReasoningEffort | None,
    expected: dict[str, str] | None,
) -> None:
    """A benchmark pin wins over ambient engine-seat reasoning configuration."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings.model_validate(
            {
                "api_key": "test-key",
                "reasoning_effort": "medium",
                "reasoning_effort_map": {"openai/gpt-5.6-luna": "high"},
            }
        )
    )
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        observed.update(payload)
        assert path == "/chat/completions"
        return {
            "model": "openai/gpt-5.6-luna",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.generate(
            request=ModelRequest(
                model="openai/gpt-5.6-luna",
                prompt="Where?",
                reasoning_effort=request_effort,
            ),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert observed.get("reasoning") == expected


def test_generation_per_model_map_falls_back_when_global_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Absent map entry with no global pin leaves reasoning unset (model default)."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings.model_validate(
            {
                "api_key": "test-key",
                "reasoning_effort_map": {"z-ai/glm-4.7-flash": "none"},
            }
        )
    )
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        observed.update(payload)
        return {
            "model": "other/model",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.generate(
            request=ModelRequest(model="other/model", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert "reasoning" not in observed


def test_reasoning_effort_map_rejects_invalid_effort_values() -> None:
    """Map values must be one of the allowed effort literals — and the error
    is OUR message, not merely pydantic's extra_forbidden for an unknown field
    (which would also raise if the feature were reverted wholesale)."""
    with pytest.raises(ValidationError, match="not an allowed effort"):
        OpenRouterSettings.model_validate(
            {
                "api_key": "test-key",
                "reasoning_effort_map": {"z-ai/glm-4.7-flash": "ludicrous"},
            }
        )


def test_reasoning_effort_map_rejects_malformed_env_values() -> None:
    """Invalid JSON, non-object JSON, and empty keys each fail loudly."""
    for bad in ("{not json", '["none"]', '{"": "none"}'):
        with pytest.raises(ValidationError, match="reasoning_effort_map"):
            OpenRouterSettings.model_validate(
                {"api_key": "test-key", "reasoning_effort_map": bad}
            )


def test_reasoning_effort_map_empty_string_env_means_unset() -> None:
    """Compose passes empty strings for unset optionals; that is None, not an
    error and not an empty mapping."""
    settings = OpenRouterSettings.model_validate(
        {"api_key": "test-key", "reasoning_effort_map": "  "}
    )
    assert settings.reasoning_effort_map is None


def test_reasoning_effort_map_parses_json_env_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The env form is a JSON object (Compose-friendly), not a Python dict."""
    monkeypatch.setenv(
        "REMEMBERSTACK_OPENROUTER_REASONING_EFFORT_MAP", '{"z-ai/glm-4.7-flash":"none"}'
    )
    settings = OpenRouterSettings.model_validate({"api_key": "test-key"})
    assert settings.reasoning_effort_map == {"z-ai/glm-4.7-flash": "none"}


def test_generation_uses_strict_schema_for_defaulted_response_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI-backed routes require every property, even when Pydantic has defaults."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    observed_schema: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/chat/completions"
        response_format = payload["response_format"]
        assert isinstance(response_format, dict)
        json_schema = response_format["json_schema"]
        assert isinstance(json_schema, dict)
        schema = json_schema["schema"]
        assert isinstance(schema, dict)
        observed_schema.update(schema)
        return {
            "model": "openai/strict-model",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"relations":[],"observations":[]}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.generate(
            request=ModelRequest(model="openai/strict-model", prompt="Normalize"),
            response_type=NormalizationResponse,
        )
    finally:
        provider._client.close()

    required = observed_schema["required"]
    assert isinstance(required, list)
    assert set(required) == {"relations", "observations"}
    assert observed_schema["additionalProperties"] is False
    properties = observed_schema["properties"]
    assert isinstance(properties, dict)
    assert "default" not in properties["relations"]
    assert "default" not in properties["observations"]


@pytest.mark.parametrize(
    "response_type",
    (
        FallbackStructureResponse,
        SkeletonCheckResponse,
        RoleClassificationResponse,
        SelectionResponse,
        ClaimifyResponse,
        T4Selection,
    ),
)
def test_strict_schema_closes_every_nested_object_and_removes_defaults(
    response_type: type[BaseModel],
) -> None:
    """Recursive and nullable production schemas remain strict at every depth."""
    schema = _strict_json_schema(response_type)

    def assert_strict(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                assert_strict(item)
            return
        if not isinstance(node, dict):
            return
        assert "default" not in node
        properties = node.get("properties")
        if isinstance(properties, dict):
            assert set(node["required"]) == set(properties)
            assert node["additionalProperties"] is False
        for value in node.values():
            assert_strict(value)

    assert_strict(schema)


def test_claimify_response_schema_has_nullable_valid_time_scalars() -> None:
    """D41 valid-time on CandidateClaim is nullable typed scalars — no open objects (#146)."""
    schema = _strict_json_schema(ClaimifyResponse)
    defs = schema.get("$defs") or schema.get("definitions") or {}
    claim_schema = defs.get("CandidateClaim")
    assert isinstance(claim_schema, dict), "CandidateClaim must be a named schema def"
    properties = claim_schema["properties"]
    assert isinstance(properties, dict)
    for field in ("valid_kind", "valid_from_iso", "valid_until_iso", "valid_precision"):
        assert field in properties
    # free-form dict fields would surface as open objects and raise at build time;
    # presence of the closed CandidateClaim schema proves the contract is representable
    assert claim_schema["additionalProperties"] is False
    assert set(claim_schema["required"]) == set(properties)

    def _is_nullable_scalar(node: object) -> bool:
        if not isinstance(node, dict):
            return False
        if "anyOf" in node:
            options = node["anyOf"]
            assert isinstance(options, list)
            return any(
                option.get("type") == "null"
                for option in options
                if isinstance(option, dict)
            )
        types = node.get("type")
        return isinstance(types, list) and "null" in types

    assert _is_nullable_scalar(properties["valid_kind"])
    assert _is_nullable_scalar(properties["valid_from_iso"])
    assert _is_nullable_scalar(properties["valid_until_iso"])


def test_generation_preserves_usage_on_structured_output_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A billable invalid schema carries its already parsed provider usage."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/chat/completions"
        assert payload
        return {
            "model": "openai/gpt-4o-mini",
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":""}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError) as raised:
            provider.generate(
                request=ModelRequest(
                    model="openai/gpt-4o-mini", prompt="Where?", temperature=0
                ),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert raised.value.usage is not None
    assert raised.value.usage.tokens_in == 3
    assert raised.value.usage.tokens_out == 1


def test_embedding_preserves_usage_when_the_vector_body_is_unusable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed billable embedding remains attributable to its worker."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/embeddings"
        assert payload
        assert "provider" not in payload
        return {
            "model": "qwen/qwen3-embedding-8b",
            "usage": {"prompt_tokens": 4, "cost": "0.000004"},
            "data": [{"index": 0, "embedding": []}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        # Empty/malformed vectors are content-shape failures (poison-eligible),
        # not transport outages. OpenRouterInvalidResponseError is a
        # ProviderInvalidResponseError subclass.
        from rememberstack.adapters.openrouter import OpenRouterInvalidResponseError

        with pytest.raises(OpenRouterInvalidResponseError) as raised:
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b", texts=("memory",)
                )
            )
    finally:
        provider._client.close()

    assert raised.value.usage is not None
    assert raised.value.usage.tokens_in == 4
    assert raised.value.usage.cost_usd == Decimal("0.000004")


def test_embedding_pins_configured_provider_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A benchmark can freeze one embedding provider instead of load balancing."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="test-key", embedding_provider="nebius")
    )
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/embeddings"
        observed.update(payload)
        assert "reasoning" not in payload
        return {
            "model": "qwen/qwen3-embedding-8b",
            "usage": {"prompt_tokens": 2, "cost": "0.000001"},
            "data": [{"index": 0, "embedding": [0.1, 0.2]}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        response = provider.embed(
            request=EmbeddingRequest(
                model="qwen/qwen3-embedding-8b", texts=("memory",), dimensions=2
            )
        )
    finally:
        provider._client.close()

    assert observed["provider"] == {"only": ["nebius"], "allow_fallbacks": False}
    assert observed["dimensions"] == 2
    assert response.vectors == ((0.1, 0.2),)


def test_embedding_rejects_a_provider_dimension_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider cannot silently violate the fixed caller dimension."""
    from rememberstack.adapters.openrouter import OpenRouterInvalidResponseError

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/embeddings"
        assert payload["dimensions"] == 3
        return {
            "model": "qwen/qwen3-embedding-8b",
            "usage": {"prompt_tokens": 2, "cost": "0.000001"},
            "data": [{"index": 0, "embedding": [0.1, 0.2]}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterInvalidResponseError, match="dimension"):
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b", texts=("memory",), dimensions=3
                )
            )
    finally:
        provider._client.close()


def test_embedding_provider_order_prefers_shortlist_with_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ordered shortlist keeps price control while allowing host failover."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="test-key",
            embedding_provider_order=["nebius", "deepinfra", "siliconflow"],
        )
    )
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/embeddings"
        observed.update(payload)
        return {
            "model": "qwen/qwen3-embedding-8b",
            "usage": {"prompt_tokens": 2, "cost": "0.000001"},
            "data": [{"index": 0, "embedding": [0.1, 0.2]}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.embed(
            request=EmbeddingRequest(model="qwen/qwen3-embedding-8b", texts=("memory",))
        )
    finally:
        provider._client.close()

    assert observed["provider"] == {
        "order": ["nebius", "deepinfra", "siliconflow"],
        "allow_fallbacks": True,
    }


def test_embedding_provider_order_wins_over_hard_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When both are set, the ordered shortlist is the resilient path."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="test-key",
            embedding_provider="nebius",
            embedding_provider_order=["deepinfra", "nebius"],
        )
    )
    observed: dict[str, object] = {}

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        observed.update(payload)
        return {
            "model": "qwen/qwen3-embedding-8b",
            "usage": {"prompt_tokens": 1, "cost": "0"},
            "data": [{"index": 0, "embedding": [0.0]}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        provider.embed(
            request=EmbeddingRequest(model="qwen/qwen3-embedding-8b", texts=("x",))
        )
    finally:
        provider._client.close()

    assert observed["provider"] == {
        "order": ["deepinfra", "nebius"],
        "allow_fallbacks": True,
    }


@pytest.mark.parametrize(
    ("configured", "expected"),
    (
        (None, None),
        ("", None),
        ("  ", None),
        ("nebius, deepinfra", ["nebius", "deepinfra"]),
        ('["nebius","siliconflow"]', ["nebius", "siliconflow"]),
    ),
)
def test_embedding_provider_order_parses_env_shapes(
    configured: str | None, expected: list[str] | None
) -> None:
    """Compose may pass empty, CSV, or JSON list forms for the order."""
    # model_validate applies the before-validator; the ctor type is list[str]|None.
    settings = OpenRouterSettings.model_validate(
        {"api_key": "test-key", "embedding_provider_order": configured}
    )

    assert settings.embedding_provider_order == expected


@pytest.mark.parametrize("configured", (None, "", "  "))
def test_empty_embedding_provider_is_unset(configured: str | None) -> None:
    """Compose's empty optional value must preserve automatic provider routing."""
    settings = OpenRouterSettings(api_key="test-key", embedding_provider=configured)

    assert settings.embedding_provider is None


def test_embedding_zdr_allowlist_reaches_the_embeddings_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The production policy rides on every serialized attempt, retries included.

    Two approved ZDR hosts with fallback only between them; a transient
    capacity rejection is retried through the real ``_post`` loop, and both
    wire bodies carry the whole allowlist and the ZDR filter.
    """
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings.model_validate(
            {
                "api_key": "test-key",
                "embedding_provider_only": "nebius,deepinfra",
                "zdr": "true",
            }
        )
    )
    seen: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/embeddings")
        seen.append(json.loads(request.content.decode("utf-8")))
        if len(seen) == 1:
            return httpx.Response(
                503, json={"error": {"code": 503, "message": "overloaded"}}
            )
        return httpx.Response(
            200,
            json={
                "model": "qwen/qwen3-embedding-8b",
                "usage": {"prompt_tokens": 4, "cost": "0.000001"},
                "data": [
                    {"index": 0, "embedding": [0.1, 0.2]},
                    {"index": 1, "embedding": [0.3, 0.4]},
                ],
            },
        )

    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", lambda _s: None)
    try:
        response = provider.embed(
            request=EmbeddingRequest(
                model="qwen/qwen3-embedding-8b", texts=("memory", "recall")
            )
        )
    finally:
        provider._client.close()

    assert len(seen) == 2
    for body in seen:
        assert body["input"] == ["memory", "recall"]
        assert body["provider"] == {
            "only": ["nebius", "deepinfra"],
            "allow_fallbacks": True,
            "data_collection": "deny",
            "zdr": True,
        }
    assert len(response.vectors) == 2


@pytest.mark.parametrize(
    ("configured", "expected"),
    (
        ({}, None),
        ({"zdr": True}, {"data_collection": "deny", "zdr": True}),
        (
            {"embedding_provider_only": ["nebius"]},
            {"only": ["nebius"], "allow_fallbacks": False},
        ),
        (
            {"embedding_provider_only": ["nebius", "deepinfra"]},
            {"only": ["nebius", "deepinfra"], "allow_fallbacks": True},
        ),
        (
            {
                "embedding_provider_only": ["nebius", "deepinfra"],
                "embedding_provider_order": ["deepinfra", "nebius"],
            },
            {
                "order": ["deepinfra", "nebius"],
                "only": ["nebius", "deepinfra"],
                "allow_fallbacks": True,
            },
        ),
        (
            {
                "embedding_provider_only": ["nebius"],
                "embedding_provider_order": ["nebius"],
            },
            {"order": ["nebius"], "only": ["nebius"], "allow_fallbacks": False},
        ),
        (
            {
                "embedding_provider_only": ["nebius", "deepinfra"],
                "embedding_provider_order": ["nebius", "deepinfra"],
                "zdr": True,
            },
            {
                "order": ["nebius", "deepinfra"],
                "only": ["nebius", "deepinfra"],
                "allow_fallbacks": True,
                "data_collection": "deny",
                "zdr": True,
            },
        ),
        (
            {"embedding_provider_order": ["nebius", "deepinfra"], "zdr": True},
            {
                "order": ["nebius", "deepinfra"],
                "allow_fallbacks": True,
                "data_collection": "deny",
                "zdr": True,
            },
        ),
        (
            {"embedding_provider": "nebius", "zdr": True},
            {
                "only": ["nebius"],
                "allow_fallbacks": False,
                "data_collection": "deny",
                "zdr": True,
            },
        ),
    ),
)
def test_embedding_provider_payload_shapes(
    configured: dict[str, object], expected: dict[str, object] | None
) -> None:
    """Every routing combination maps to one exact OpenRouter provider object."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings.model_validate(
            {"api_key": "test-key", **configured}
        )
    )
    try:
        assert provider._embedding_provider_payload() == expected
    finally:
        provider._client.close()


@pytest.mark.parametrize(
    ("configured", "expected"),
    (
        (None, None),
        ("", None),
        ("  ", None),
        ("nebius, deepinfra", ["nebius", "deepinfra"]),
        ('["nebius","deepinfra"]', ["nebius", "deepinfra"]),
    ),
)
def test_embedding_provider_only_parses_env_shapes(
    configured: str | None, expected: list[str] | None
) -> None:
    """The allowlist accepts the same empty, CSV, and JSON forms as the order."""
    settings = OpenRouterSettings.model_validate(
        {"api_key": "test-key", "embedding_provider_only": configured}
    )

    assert settings.embedding_provider_only == expected


@pytest.mark.parametrize(
    "configured",
    (
        '[" "]',
        '[""]',
        '["nebius", " "]',
        "[1]",
        '["nebius", null]',
        "[]",
        " , ",
        "nebius, ",
        "nebius,,deepinfra",
        ",nebius",
        "null",
        '""',
        '" "',
        '"nebius"',
        "1",
        "true",
    ),
)
def test_malformed_embedding_allowlist_is_refused_not_dropped(
    monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    """A malformed hard allowlist fails startup instead of becoming "unset".

    Collapsing ``[" "]`` to no allowlist would silently re-open marketplace
    fallback (for example to a non-ZDR host when an order is also set).
    """
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY", configured)
    monkeypatch.setenv(
        "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ORDER", "nebius,deepinfra"
    )

    with pytest.raises(ValidationError, match="embedding_provider_only"):
        OpenRouterSettings()  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize(
    ("variable", "field"),
    (
        (
            "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ORDER",
            "embedding_provider_order",
        ),
        ("REMEMBERSTACK_OPENROUTER_CHAT_PROVIDER_ORDER", "chat_provider_order"),
        ("REMEMBERSTACK_OPENROUTER_CHAT_PROVIDER_ONLY", "chat_provider_only"),
    ),
)
def test_existing_provider_lists_keep_their_tolerant_parsing(
    monkeypatch: pytest.MonkeyPatch, variable: str, field: str
) -> None:
    """Upgrading never stops a deployment whose existing list has a stray comma.

    Only the new embedding allowlist is strict; the existing shortlists keep
    dropping blank entries exactly as before.
    """
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv(variable, "openai/flex,openai,")

    settings = OpenRouterSettings()  # pyright: ignore[reportCallIssue]

    assert getattr(settings, field) == ["openai/flex", "openai"]


def test_blank_embedding_allowlist_env_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compose passes an unset optional as an empty string; that stays unset."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY", "")

    settings = OpenRouterSettings()  # pyright: ignore[reportCallIssue]

    assert settings.embedding_provider_only is None


def test_embedding_provider_only_reads_its_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deployments configure the allowlist and ZDR through the documented env."""
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv(
        "REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY", "nebius,deepinfra"
    )
    monkeypatch.setenv("REMEMBERSTACK_OPENROUTER_ZDR", "true")

    settings = OpenRouterSettings()  # pyright: ignore[reportCallIssue]

    assert settings.embedding_provider_only == ["nebius", "deepinfra"]
    assert settings.zdr is True


@pytest.mark.parametrize(
    ("configured", "message"),
    (
        (
            {"embedding_provider_only": ["nebius"], "embedding_provider": "nebius"},
            "embedding_provider cannot be combined",
        ),
        (
            {
                "embedding_provider_only": ["nebius", "deepinfra"],
                "embedding_provider_order": ["nebius", "siliconflow"],
            },
            "exactly once",
        ),
        (
            {
                "embedding_provider_only": ["nebius", "deepinfra"],
                "embedding_provider_order": ["nebius"],
            },
            "exactly once",
        ),
        (
            {
                "embedding_provider_only": ["nebius", "deepinfra"],
                "embedding_provider_order": ["nebius", "deepinfra", "nebius"],
            },
            "exactly once",
        ),
        ({"embedding_provider_only": ["nebius", "nebius"]}, "each host once"),
    ),
)
def test_embedding_allowlist_rejects_contradictory_routing(
    configured: dict[str, object], message: str
) -> None:
    """No setting may widen or contradict the hard embedding allowlist."""
    with pytest.raises(ValidationError, match=message):
        OpenRouterSettings.model_validate({"api_key": "test-key", **configured})


def test_embedding_allowlist_does_not_constrain_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Embedding hosts never leak into chat routing; ZDR still applies there."""
    provider, seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key",
            embedding_provider_only=["nebius", "deepinfra"],
            zdr=True,
        ),
        responses=[
            httpx.Response(200, json=_completion(content='{"answer":"Prague"}'))
        ],
    )
    try:
        provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert seen[0]["provider"] == {"data_collection": "deny", "zdr": True}


def test_embedding_provider_pin_is_not_forwarded_to_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Embedding routing must not constrain independently hosted chat models."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="test-key", embedding_provider="nebius")
    )

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/chat/completions"
        assert "provider" not in payload
        return {
            "model": "deepseek/deepseek-v4-flash",
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "cost": "0"},
            "choices": [{"message": {"content": '{"answer":"Prague"}'}}],
        }

    monkeypatch.setattr(provider, "_post", post)
    try:
        response = provider.generate(
            request=ModelRequest(model="deepseek/deepseek-v4-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert response.output.answer == "Prague"


def test_generation_forwards_chat_provider_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hard chat shortlist pins approved hosts with no fallback escape."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="test-key",
            chat_provider_only=[
                "deepinfra",
                "relace",
                "wafer",
                "streamlake",
                "gmicloud",
                "reka",
            ],
        )
    )
    seen: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json=_completion(content='{"answer":"Prague"}'))

    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", lambda _s: None)
    try:
        response = provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert seen[0]["provider"] == {
        "only": ["deepinfra", "relace", "wafer", "streamlake", "gmicloud", "reka"],
        "allow_fallbacks": False,
        "data_collection": "deny",
    }
    assert response.output.answer == "Prague"


def test_generation_validation_error_names_fields_without_leaking_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rejected answer says which field failed, never the answer itself."""
    from rememberstack.adapters.openrouter import OpenRouterInvalidResponseError

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/chat/completions"
        assert "provider" not in payload
        return _completion(content='{"answer":["Prague-secret-list"]}')

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterInvalidResponseError) as raised:
            provider.generate(
                request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    message = str(raised.value)
    assert "answer.string_type" in message
    assert "Prague-secret-list" not in message


def _completion(*, content: object, finish: str = "stop", cost: str = "0.0001") -> dict:
    """One provider chat-completion body with the given message content."""
    return {
        "model": "openai/gpt-4o-mini",
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": cost},
        "choices": [
            {
                "finish_reason": finish,
                "message": {"content": content, "role": "assistant"},
            }
        ],
    }


def test_empty_completion_reports_a_diagnosable_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The error must say why, not merely that the body was unusable.

    The previous message could not distinguish truncation from a refusal from an
    empty response, so a recurring production failure had no diagnosable cause.
    """
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return _completion(content="", finish="length")

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError) as raised:
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=FactLabelResponse,
            )
    finally:
        provider._client.close()

    message = str(raised.value)
    assert "no completion content" in message
    assert "finish_reason='length'" in message
    assert "content=blank" in message
    assert raised.value.usage is not None
    assert raised.value.usage.cost_usd == Decimal("0.0001")


def test_non_json_completion_fails_once_with_fingerprint_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One failed call, and the error carries a fingerprint, never the prose."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    calls = 0

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        nonlocal calls
        calls += 1
        return _completion(content="I cannot answer that.")

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="not JSON") as raised:
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=FactLabelResponse,
            )
    finally:
        provider._client.close()

    assert calls == 1
    message = str(raised.value)
    # Model output can restate customer material and these strings reach
    # processing_state.last_error and the logs, so only a fingerprint appears.
    assert "I cannot answer that." not in message
    assert "sha256_12=" in message
    assert "len=21" in message
    assert "finish_reason='stop'" in message
    assert "completion_tokens=2" in message
    assert "requested_model='openai/gpt-4o-mini'" in message


def test_invalid_completion_diagnostics_sanitize_provider_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider-controlled metadata cannot smuggle source text into logs."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        body = _completion(content="not JSON", finish="source-derived secret")
        body["model"] = "resolved-source-derived-secret"
        body["choices"][0]["native_finish_reason"] = "another secret"
        return body

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="not JSON") as raised:
            provider.generate(
                request=ModelRequest(model="configured/model", prompt="x"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    message = str(raised.value)
    assert "source-derived secret" not in message
    assert "another secret" not in message
    assert "resolved-source-derived-secret" not in message
    assert "finish_reason='unexpected'" in message
    assert "native_finish_reason='unexpected'" in message
    assert "requested_model='configured/model'" in message


def test_invalid_completion_capture_is_explicit_private_and_inspectable(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Opt-in debug capture retains the example without putting it in logs."""
    capture_dir = tmp_path / "invalid-completions"
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="test-key", invalid_completion_capture_dir=capture_dir
        )
    )

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return _completion(content='{"answer":"unfinished"', finish="length")

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="not JSON"):
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    captures = list(capture_dir.glob("*.json"))
    assert len(captures) == 1
    artifact = json.loads(captures[0].read_text(encoding="utf-8"))
    assert artifact["failure_kind"] == "json_decode"
    assert artifact["response_type"] == "_Answer"
    assert artifact["finish_reason"] == "length"
    assert artifact["tokens_out"] == 2
    assert artifact["content"] == '{"answer":"unfinished"'
    assert artifact["content_length"] == 22
    assert len(artifact["content_sha256"]) == 64
    assert stat.S_IMODE(captures[0].stat().st_mode) == 0o600


def test_completion_decodes_leading_json_when_trailing_content_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the model emits concatenated JSON objects, the primary object decodes cleanly."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return _completion(
            content='{"answer":"first"}\n\n{"answer":"fallback"}', finish="stop"
        )

    monkeypatch.setattr(provider, "_post", post)
    try:
        response = provider.generate(
            request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
            response_type=_Answer,
        )
        assert response.output.answer == "first"
    finally:
        provider._client.close()


def test_invalid_completion_capture_handles_unpaired_unicode_surrogate(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Debug capture cannot replace the original typed provider failure."""
    capture_dir = tmp_path / "invalid-completions"
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="test-key", invalid_completion_capture_dir=capture_dir
        )
    )

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return _completion(content='{"wrong":"\ud800"}')

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="validation"):
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    artifact = json.loads(next(capture_dir.glob("*.json")).read_text(encoding="utf-8"))
    assert artifact["content"] == '{"wrong":"\ud800"}'


def test_invalid_completion_capture_failure_preserves_provider_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Capture failure cannot mask the typed error or log raw completion text."""
    warnings: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def warning(*args: object, **kwargs: object) -> None:
        warnings.append((args, kwargs))

    monkeypatch.setattr("rememberstack.adapters.openrouter._logger.warning", warning)
    capture_dir = tmp_path / "not-a-directory"
    capture_dir.write_text("occupied", encoding="utf-8")
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="test-key", invalid_completion_capture_dir=capture_dir
        )
    )

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return _completion(content='{"wrong":"source-derived secret"}')

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="validation") as raised:
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert raised.value.__cause__ is None
    assert capture_dir.read_text(encoding="utf-8") == "occupied"
    assert warnings == [(("could not capture invalid OpenRouter completion",), {})]
    assert "source-derived secret" not in repr(warnings)


def test_schema_failure_traceback_does_not_repeat_completion_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The normal failure ledger must never receive Pydantic's input echo."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return _completion(content='{"wrong":"source-derived secret"}')

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="validation") as raised:
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert raised.value.__cause__ is None
    assert "source-derived secret" not in str(raised.value)


def test_schema_failure_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """Valid JSON that violates the schema repeats; retrying wastes spend."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    calls = 0

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        nonlocal calls
        calls += 1
        return _completion(content='{"wrong_field": 1}')

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="validation"):
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=FactLabelResponse,
            )
    finally:
        provider._client.close()

    assert calls == 1


def test_diagnosis_never_carries_provider_error_prose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider error message can echo the prompt, so only its code appears."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        body = _completion(content=None)
        body["error"] = {"code": "overloaded", "message": "secret prompt echo"}
        return body

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError) as raised:
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=FactLabelResponse,
            )
    finally:
        provider._client.close()

    message = str(raised.value)
    assert "secret prompt echo" not in message
    assert "error_code='overloaded'" in message


def test_strict_schema_rejects_free_form_objects_before_any_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open object is unrepresentable under strict mode, so fail at build time.

    Azure rejects such schemas with HTTP 400; providers that accept them are not
    enforcing strict mode at all. Failing before the request means the defect is
    caught in tests rather than on the first compliant provider in production.
    """

    class OpenArguments(BaseModel):
        payload: dict[str, object]

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        raise AssertionError("no HTTP call may happen for an invalid schema")

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(StrictSchemaError, match="open object"):
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=OpenArguments,  # type: ignore[type-var]
            )
    finally:
        provider._client.close()


def test_strict_schema_preserves_temporal_enum_descriptions_without_ref_siblings() -> (
    None
):
    """Azure accepts field descriptions outside, rather than beside, enum references."""
    from rememberstack.model import ClaimifyResponse

    schema = _strict_json_schema(ClaimifyResponse)
    field = schema["$defs"]["CandidateClaim"]["properties"]["valid_precision"]
    assert "$ref" not in field
    assert field["anyOf"] == [{"$ref": "#/$defs/ClaimValidPrecision"}]
    assert "open" in field["description"]
    assert "null" not in str(field["anyOf"])
    assert schema["$defs"]["ClaimValidPrecision"]["enum"] == [
        "unknown",
        "instant",
        "day",
        "month",
        "quarter",
        "year",
        "open",
    ]


class _FakeRecorder:
    """Collect generation records without any network sink."""

    def __init__(self) -> None:
        """Start with an empty record list."""
        self.records: list[GenerationRecord] = []

    def record(self, *, record: GenerationRecord) -> None:
        """Append one generation record."""
        self.records.append(record)

    def flush(self) -> None:
        """No-op flush for the in-memory sink."""
        return None


def _overload_response(*, provider_name: str = "DeepInfra") -> httpx.Response:
    """One upstream-overloaded 429 shaped like the R14 failures."""
    return httpx.Response(
        429,
        json={
            "error": {
                "message": "Provider returned error",
                "code": 429,
                "metadata": {
                    "provider_name": provider_name,
                    "provider_error_code": "engine_overloaded",
                },
            }
        },
    )


def _mock_chat_provider(
    *,
    monkeypatch: pytest.MonkeyPatch,
    settings: OpenRouterSettings,
    responses: list[httpx.Response],
    recorder: _FakeRecorder | None = None,
) -> tuple[OpenRouterModelProvider, list[dict[str, object]], list[float]]:
    """Bind a provider to scripted chat responses, capturing payloads and sleeps."""
    provider = OpenRouterModelProvider(settings=settings, recorder=recorder)
    seen: list[dict[str, object]] = []
    sleeps: list[float] = []
    queue = list(responses)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen.append(json.loads(request.content.decode("utf-8")))
        return queue.pop(0)

    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", sleeps.append)
    return provider, seen, sleeps


def test_chat_provider_order_sends_ordered_fallback_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ordered shortlist routes with fallbacks and denies data collection."""
    provider, seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key", chat_provider_order=["deepinfra", "relace", "wafer"]
        ),
        responses=[
            httpx.Response(200, json=_completion(content='{"answer":"Prague"}'))
        ],
    )
    try:
        response = provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert seen[0]["provider"] == {
        "order": ["deepinfra", "relace", "wafer"],
        "allow_fallbacks": True,
        "data_collection": "deny",
    }
    assert response.output.answer == "Prague"


def test_chat_provider_order_cannot_escape_the_allowlist() -> None:
    """An ordered route cannot authorize a host outside the hard allowlist."""
    with pytest.raises(ValidationError):
        OpenRouterSettings(
            api_key="test-key",
            chat_provider_only=["deepinfra"],
            chat_provider_order=["relace"],
        )


def test_flex_rejection_502_falls_back_to_only_approved_standard_luna(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The captured admission rejection moves to standard without other hosts."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline",
            chat_provider_only=["openai/flex", "openai"],
            chat_provider_order=["openai/flex", "openai"],
        )
    )
    calls: list[dict[str, object]] = []

    def post(*, path: str, payload: dict[str, object]) -> httpx.Response:
        """Replay the redacted captured gateway response, then a billed success."""
        calls.append(payload.copy())
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "id": "gen-captured-flex-admission-rejection",
                    "error": {
                        "code": 502,
                        "message": "Flex processing is temporarily unavailable. Please try again later or use standard processing.",
                        "metadata": {"error_type": "provider_unavailable"},
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-6-luna",
                "provider": "OpenAI",
                "service_tier": "default",
                "choices": [{"message": {"content": '{"answer":"ok"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": "0.002"},
            },
        )

    monkeypatch.setattr(provider, "_post_once", post)
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.time.sleep", lambda _delay: None
    )
    monkeypatch.setattr(
        provider,
        "_get_generation",
        lambda **_kwargs: pytest.fail(
            "uncharged rejection must not need accounting recovery"
        ),
    )
    try:
        response = provider.generate(
            request=ModelRequest(
                model="openai/gpt-6-luna", prompt="offline", reasoning_effort="high"
            ),
            response_type=_Answer,
        )
    finally:
        provider._client.close()
    assert response.output.answer == "ok"
    assert response.usage.cost_usd == Decimal("0.002")
    assert len(calls) == 2
    assert calls[0]["provider"] == {
        "only": ["openai/flex", "openai"],
        "order": ["openai/flex", "openai"],
        "allow_fallbacks": True,
        "data_collection": "deny",
    }
    assert calls[1]["provider"] == {
        "only": ["openai"],
        "order": ["openai"],
        "allow_fallbacks": True,
        "data_collection": "deny",
    }
    assert all(call["model"] == "openai/gpt-6-luna" for call in calls)
    assert all(call["reasoning"] == {"effort": "high"} for call in calls)


@pytest.mark.parametrize(
    "order", [["openai/flex"], ["openai", "openai"], ["openai", "azure"]]
)
def test_bounded_provider_order_must_cover_approved_hosts_once(
    order: list[str],
) -> None:
    """An incomplete, repeated or widened order is rejected before HTTP work."""
    with pytest.raises(ValidationError, match="exactly once"):
        OpenRouterSettings(
            api_key="offline",
            chat_provider_only=["openai/flex", "openai"],
            chat_provider_order=order,
        )


def test_chat_provider_order_parses_comma_separated_env_string() -> None:
    """Deployment env configures the ordered shortlist without code changes."""
    settings = OpenRouterSettings.model_validate(
        {"api_key": "test-key", "chat_provider_order": "deepinfra,relace,wafer"}
    )
    assert settings.chat_provider_order == ["deepinfra", "relace", "wafer"]


def test_zdr_flag_adds_zero_retention_restriction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ZDR flag restricts routing without changing the allowlist."""
    provider, seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key", chat_provider_only=["deepinfra"], zdr=True
        ),
        responses=[
            httpx.Response(200, json=_completion(content='{"answer":"Prague"}'))
        ],
    )
    try:
        provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert seen[0]["provider"] == {
        "only": ["deepinfra"],
        "allow_fallbacks": False,
        "data_collection": "deny",
        "zdr": True,
    }


def test_rotation_retires_overloaded_slug_and_records_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 429 retires its slug, the survivor serves, both attempts are recorded."""
    recorder = _FakeRecorder()
    provider, seen, sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key", chat_provider_order=["deepinfra", "relace"]
        ),
        responses=[
            _overload_response(),
            httpx.Response(200, json=_completion(content='{"answer":"Prague"}')),
        ],
        recorder=recorder,
    )
    try:
        response = provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert response.output.answer == "Prague"
    assert len(seen) == 2
    assert seen[1]["provider"] == {
        "order": ["relace"],
        "allow_fallbacks": True,
        "data_collection": "deny",
    }
    assert len(sleeps) == 1
    assert [record.outcome for record in recorder.records] == [
        "transport_error",
        "succeeded",
    ]
    assert recorder.records[0].provider_host == "deepinfra"
    assert recorder.records[1].provider_host == "relace"


def test_throttle_budget_bounds_rotation_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exhausting the throttle budget raises without touching every slug."""
    recorder = _FakeRecorder()
    provider, seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key",
            chat_provider_order=["deepinfra", "relace", "wafer"],
            chat_throttle_retries=1,
        ),
        responses=[_overload_response(), _overload_response()],
        recorder=recorder,
    )
    try:
        with pytest.raises(OpenRouterProviderError, match="returned 429"):
            provider.generate(
                request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert len(seen) == 2
    assert len(recorder.records) == 2
    assert recorder.records[0].outcome == "transport_error"
    assert recorder.records[0].provider_host == "deepinfra"
    assert recorder.records[1].outcome == "transport_error"
    assert recorder.records[1].provider_host == "relace"


def test_single_slug_exhaustion_raises_last_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last survivor retries in place until the budget runs out, once each."""
    recorder = _FakeRecorder()
    provider, seen, sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key",
            chat_provider_order=["deepinfra"],
            chat_throttle_retries=5,
        ),
        responses=[_overload_response() for _ in range(6)],
        recorder=recorder,
    )
    try:
        with pytest.raises(OpenRouterProviderError, match="returned 429"):
            provider.generate(
                request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert len(seen) == 6
    assert [payload["provider"] for payload in seen] == [
        {"order": ["deepinfra"], "allow_fallbacks": True, "data_collection": "deny"}
    ] * 6
    assert len(recorder.records) == 6
    assert {record.provider_host for record in recorder.records} == {"deepinfra"}
    assert len(sleeps) == 5


def test_single_slug_recovers_on_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """One configured host still spends the throttle budget before failing."""
    recorder = _FakeRecorder()
    provider, seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key", chat_provider_order=["deepinfra"]
        ),
        responses=[
            _overload_response(),
            httpx.Response(200, json=_completion(content='{"answer":"Prague"}')),
        ],
        recorder=recorder,
    )
    try:
        response = provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert response.output.answer == "Prague"
    assert len(seen) == 2
    assert [record.outcome for record in recorder.records] == [
        "transport_error",
        "succeeded",
    ]


def test_host_prefers_response_provider_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """The response-body provider wins over the targeted slug, with no lookup."""
    recorder = _FakeRecorder()
    body = _completion(content='{"answer":"Prague"}')
    body["provider"] = "novita"
    provider, _seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key", chat_provider_order=["deepinfra", "relace"]
        ),
        responses=[httpx.Response(200, json=body)],
        recorder=recorder,
    )
    try:
        provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert recorder.records[-1].provider_host == "novita"


def test_host_falls_back_to_generation_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a response field, the generation id resolves the host."""
    recorder = _FakeRecorder()
    body = _completion(content='{"answer":"Prague"}')
    body["id"] = "gen-test-123"
    provider, _seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(api_key="test-key"),
        responses=[httpx.Response(200, json={"provider_name": "relace"})],
        recorder=recorder,
    )

    def handle_post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        assert path == "/chat/completions"
        return body

    monkeypatch.setattr(provider, "_post", handle_post)
    try:
        provider.generate(
            request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert recorder.records[-1].provider_host == "relace"


def test_throttle_wait_clamps_retry_after_and_jitters_backoff() -> None:
    """Explicit waits obey the cap; silent throttles back off exponentially."""
    capped = httpx.Response(
        429, json={"error": {"metadata": {"headers": {"Retry-After": "120"}}}}
    )
    assert _throttle_wait_s(throttle_used=0, response=capped, cap_s=30.0) == 30.0
    silent = httpx.Response(429, json={"error": {"message": "busy"}})
    for used, bound in ((0, 1.0), (1, 2.0), (2, 4.0)):
        wait = _throttle_wait_s(throttle_used=used, response=silent, cap_s=30.0)
        assert 0.0 <= wait <= bound


def test_invalid_no_content_terminal_carries_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty completion still names the host that served it."""
    recorder = _FakeRecorder()
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="test-key"), recorder=recorder
    )
    body = _completion(content="", finish="length")
    body["provider"] = "novita"

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return body

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="no completion content"):
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=FactLabelResponse,
            )
    finally:
        provider._client.close()

    assert recorder.records[-1].outcome == "invalid"
    assert recorder.records[-1].provider_host == "novita"


def test_invalid_json_terminal_carries_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-JSON completion still names the host that served it."""
    recorder = _FakeRecorder()
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="test-key"), recorder=recorder
    )
    body = _completion(content="I cannot answer that.")
    body["provider"] = "relace"

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return body

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="not JSON"):
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=FactLabelResponse,
            )
    finally:
        provider._client.close()

    assert recorder.records[-1].outcome == "invalid"
    assert recorder.records[-1].provider_host == "relace"


def test_invalid_schema_terminal_carries_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A schema-rejected completion still names the host that served it."""
    recorder = _FakeRecorder()
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(api_key="test-key"), recorder=recorder
    )
    body = _completion(content='{"wrong":"shape"}')
    body["provider"] = "wafer"

    def post(*, path: str, payload: dict[str, object]) -> dict[str, object]:
        return body

    monkeypatch.setattr(provider, "_post", post)
    try:
        with pytest.raises(OpenRouterProviderError, match="failed .* validation"):
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=FactLabelResponse,
            )
    finally:
        provider._client.close()

    assert recorder.records[-1].outcome == "invalid"
    assert recorder.records[-1].provider_host == "wafer"


def test_invalid_terminal_under_rotation_attributes_targeted_slug(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a response provider field, rotation falls back to the slug."""
    recorder = _FakeRecorder()
    provider, _seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key", chat_provider_order=["deepinfra", "relace"]
        ),
        responses=[httpx.Response(200, json=_completion(content='{"wrong":"shape"}'))],
        recorder=recorder,
    )
    try:
        with pytest.raises(OpenRouterProviderError, match="failed .* validation"):
            provider.generate(
                request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="Where?"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    assert recorder.records[-1].outcome == "invalid"
    assert recorder.records[-1].provider_host == "deepinfra"


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("status", [503, 524])
def test_upstream_http_status_survives_provider_error(
    routed: bool, status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker can schedule outage backoff from the typed gateway refusal."""
    provider, _seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="offline",
            chat_provider_order=["azure"] if routed else None,
            chat_throttle_retries=0,
        ),
        responses=[httpx.Response(status, text="gateway unavailable")] * 12,
    )
    try:
        with pytest.raises(OpenRouterProviderError) as error:
            provider.generate(
                request=ModelRequest(model="openai/gpt-6-luna", prompt="offline"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()
    assert error.value.status_code == status


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("with_id", [False, True])
@pytest.mark.parametrize("code", [None, 429, 500, 502, 503, 504, 529])
def test_unbilled_http_200_flex_capacity_error_is_retried(
    routed: bool, with_id: bool, code: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transport-success capacity failure must not become a failed question."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", chat_provider_only=["openai/flex"] if routed else None
        )
    )
    calls: list[dict[str, object]] = []

    def post(*, path: str, payload: dict[str, object]) -> httpx.Response:
        """Return a documented Flex envelope followed by one billed completion."""
        calls.append(payload.copy())
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    **({"id": "gen-flex-admission-rejected"} if with_id else {}),
                    "error": {
                        "message": "Flex processing is temporarily unavailable. Please try again later.",
                        **({"code": code} if code is not None else {}),
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-6-luna",
                "choices": [{"message": {"content": '{"answer":"ok"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": "0.01"},
            },
        )

    monkeypatch.setattr(provider, "_post_once", post)
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.time.sleep", lambda delay: None
    )
    response = provider.generate(
        request=ModelRequest(model="openai/gpt-6-luna", prompt="offline"),
        response_type=_Answer,
    )
    assert response.output.answer == "ok"
    assert len(calls) == 2
    assert response.usage.cost_usd == Decimal("0.01")
    if routed:
        routing = calls[-1]["provider"]
        assert isinstance(routing, dict)
        assert routing["only"] == ["openai/flex"]


def test_capacity_retry_never_regenerates_a_billed_response() -> None:
    """Usage, choices and explicit auth failures exclude HTTP-200 retries."""
    from rememberstack.adapters.openrouter import _retryable_upstream_error

    for body in (
        {"error": {"code": 401, "message": "try again"}},
        {"error": {"code": 503}, "usage": {"cost": "0.01"}},
        {"error": {"code": 503}, "choices": []},
    ):
        assert not _retryable_upstream_error(response=httpx.Response(200, json=body))


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("with_id", [False, True])
def test_exhausted_flex_capacity_rejection_is_explicitly_unbilled(
    routed: bool, with_id: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The caller can resume after a received rejection without replaying paid work."""
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", chat_provider_only=["openai/flex"] if routed else None
        )
    )
    calls: list[str] = []

    def post(*, path: str, payload: dict[str, object]) -> httpx.Response:
        """Decline before processing, using the observed Flex error envelope."""
        calls.append(path)
        return httpx.Response(
            200,
            json={
                **({"id": "gen-flex-admission-rejected"} if with_id else {}),
                "error": {
                    "code": 503,
                    "message": "Flex processing is temporarily unavailable. Please try again later.",
                },
            },
        )

    monkeypatch.setattr(provider, "_post_once", post)
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.time.sleep", lambda delay: None
    )
    with pytest.raises(OpenRouterProviderError) as raised:
        provider.generate(
            request=ModelRequest(model="openai/gpt-6-luna", prompt="offline"),
            response_type=_Answer,
        )
    assert raised.value.retryable_unbilled is True
    assert len(calls) == 4


@pytest.mark.parametrize("evidence", [{"usage": {}}, {"choices": []}])
def test_flex_message_never_overrides_possible_paid_output(
    evidence: dict[str, object],
) -> None:
    """Even an explicit Flex message cannot erase choices or usage evidence."""
    from rememberstack.adapters.openrouter import _retryable_upstream_error
    from rememberstack.adapters.openrouter import unbilled_capacity_rejection

    response = httpx.Response(
        200,
        json={
            "id": "gen-possible-paid-output",
            "error": {
                "code": 503,
                "message": "Flex processing is temporarily unavailable.",
            },
            **evidence,
        },
    )
    assert not _retryable_upstream_error(response=response)
    assert not unbilled_capacity_rejection(response=response)


def test_generic_error_with_generation_id_is_not_assumed_unbilled() -> None:
    """An id-bearing generic provider failure still needs reconciliation."""
    from rememberstack.adapters.openrouter import _retryable_upstream_error
    from rememberstack.adapters.openrouter import unbilled_capacity_rejection

    response = httpx.Response(
        200,
        json={
            "id": "gen-unknown-billing",
            "error": {"code": 503, "message": "try again"},
        },
    )
    assert not _retryable_upstream_error(response=response)
    assert not unbilled_capacity_rejection(response=response)


@pytest.mark.parametrize("routed", [False, True])
def test_explicit_provider_unavailable_with_id_recovers_without_usage_lookup(
    monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    """An uncharged unavailable attempt can retry; only the answer has usage."""
    recorder = _FakeRecorder()
    completion = _completion(content='{"answer":"Prague"}')
    completion["model"] = "openai/gpt-6-luna"
    completion["provider"] = "openai"
    provider, seen, _sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="offline",
            chat_provider_only=["openai/flex", "openai"] if routed else None,
            chat_provider_order=["openai/flex", "openai"] if routed else None,
        ),
        responses=[
            httpx.Response(
                200,
                json={
                    "id": "gen-unavailable-attempt",
                    "error": {
                        "code": 502,
                        "message": "The provider could not process this request.",
                        "metadata": {"error_type": "provider_unavailable"},
                    },
                },
            ),
            httpx.Response(200, json=completion),
        ],
        recorder=recorder,
    )
    lookups: list[str] = []

    def metadata(*, generation_id: str) -> dict[str, object]:
        """A rejected request has no completed-generation accounting to fetch."""
        lookups.append(generation_id)
        raise AssertionError("Do not reconcile an explicitly unbilled rejection.")

    monkeypatch.setattr(provider, "_get_generation", metadata)
    try:
        result = provider.generate(
            request=ModelRequest(model="openai/gpt-6-luna", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()
    assert result.output.answer == "Prague"
    assert len(seen) == 2 and not lookups
    assert recorder.records[-1].usage == result.usage
    if routed:
        assert [record.outcome for record in recorder.records] == [
            "transport_error",
            "succeeded",
        ]
        assert recorder.records[0].usage is None
        initial_provider = seen[0]["provider"]
        surviving_provider = seen[1]["provider"]
        assert isinstance(initial_provider, dict)
        assert isinstance(surviving_provider, dict)
        assert initial_provider["order"] == ["openai/flex", "openai"]
        assert surviving_provider["order"] == ["openai"]


@pytest.mark.parametrize(
    "evidence", [{"usage": {}}, {"usage": None}, {"choices": []}, {"choices": None}]
)
def test_provider_unavailable_never_overrides_possible_paid_output(
    evidence: dict[str, object],
) -> None:
    """Explicit unavailability cannot erase any choices or usage field."""
    from rememberstack.adapters.openrouter import _retryable_upstream_error
    from rememberstack.adapters.openrouter import unbilled_capacity_rejection

    response = httpx.Response(
        200,
        json={
            "id": "gen-possibly-billable",
            "error": {"code": 502, "metadata": {"error_type": "provider_unavailable"}},
            **evidence,
        },
    )
    assert not _retryable_upstream_error(response=response)
    assert not unbilled_capacity_rejection(response=response)


@pytest.mark.parametrize(
    "status,code", [(401, 502), (403, 502), (200, 401), (200, 403)]
)
def test_provider_unavailable_does_not_override_authentication_failure(
    status: int, code: int
) -> None:
    """Contradictory availability metadata cannot make an auth error retryable."""
    from rememberstack.adapters.openrouter import _retryable_upstream_error
    from rememberstack.adapters.openrouter import unbilled_capacity_rejection

    response = httpx.Response(
        status,
        json={
            "id": "gen-rejected-credentials",
            "error": {"code": code, "metadata": {"error_type": "provider_unavailable"}},
        },
    )
    assert not _retryable_upstream_error(response=response)
    assert not unbilled_capacity_rejection(response=response)


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("capture", [False, True])
def test_accounting_failure_retains_identifiers_without_provider_content(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, routed: bool, capture: bool
) -> None:
    """Keep the existing generation and lookup proof while making one paid POST."""

    class Recorder:
        """Retain the optional generation diagnostic for this one invocation."""

        def __init__(self) -> None:
            """Start with no generation records."""
            self.records: list[GenerationRecord] = []

        def record(self, *, record: GenerationRecord) -> None:
            """Keep the adapter's typed diagnostic without interpreting it."""
            self.records.append(record)

        def flush(self) -> None:
            """The in-memory recorder has no buffered work to flush."""

    recorder = Recorder()
    capture_dir = tmp_path / "private-captures"
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline",
            chat_provider_only=["openai/flex"] if routed else None,
            invalid_completion_capture_dir=capture_dir if capture else None,
        ),
        recorder=recorder,
    )
    posts: list[str] = []
    lookups: list[str] = []

    def post(*, path: str, payload: dict[str, object]) -> httpx.Response:
        """Return a possibly paid result with incomplete usage exactly once."""
        posts.append(path)
        return httpx.Response(
            200,
            json={
                "id": "gen-reconcile-me",
                "model": "openai/gpt-6-luna",
                "choices": [{"message": {"content": "private completion text"}}],
                "error": {"code": 503, "message": "private provider details"},
            },
        )

    def metadata(*, generation_id: str) -> dict[str, object]:
        """Keep the failed generation unavailable without creating another one."""
        lookups.append(generation_id)
        raise OpenRouterProviderError("metadata missing", status_code=404)

    monkeypatch.setattr(provider, "_post_once", post)
    monkeypatch.setattr(provider, "_get_generation", metadata)
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.time.sleep", lambda _delay: None
    )
    try:
        with pytest.raises(ProviderAccountingError) as raised:
            provider.generate(
                request=ModelRequest(
                    model="openai/gpt-6-luna", prompt="private prompt"
                ),
                response_type=_Answer,
            )
    finally:
        provider._client.close()
    message = str(raised.value)
    assert "generation_id='gen-reconcile-me'" in message
    assert "inline_reason=missing_usage" in message
    assert "metadata_attempts=5" in message
    assert "metadata_status=404" in message
    assert "response_error_code=503" in message
    assert "private" not in message
    assert posts == ["/chat/completions"]
    assert lookups == ["gen-reconcile-me"] * 5
    assert len(recorder.records) == 1
    assert recorder.records[0].outcome == "invalid"
    assert recorder.records[0].usage is None
    assert recorder.records[0].raw_content is None
    if capture:
        (artifact_path,) = capture_dir.glob("*.json")
        assert stat.S_IMODE(artifact_path.stat().st_mode) == 0o600
        artifact = json.loads(artifact_path.read_text())
        assert artifact["failure_kind"] == "usage_accounting"
        assert artifact["provider_response"]["id"] == "gen-reconcile-me"
        assert "private completion text" in artifact_path.read_text()
        assert "private prompt" not in artifact_path.read_text()
        assert "cost_usd" not in artifact
    else:
        assert not capture_dir.exists()


@pytest.mark.parametrize("status", [200, 429, 503])
@pytest.mark.parametrize("code", [400, 401, 402, 403])
def test_flex_phrase_cannot_override_terminal_client_error(
    status: int, code: int
) -> None:
    """Even a contradictory status cannot turn a client rejection into overload."""
    from rememberstack.adapters.openrouter import _retryable_upstream_error
    from rememberstack.adapters.openrouter import unbilled_capacity_rejection

    response = httpx.Response(
        status,
        json={
            "error": {
                "code": code,
                "message": "Flex processing is temporarily unavailable.",
            }
        },
    )
    assert not _retryable_upstream_error(response=response)
    assert not unbilled_capacity_rejection(response=response)


def test_accounting_diagnostic_does_not_echo_invalid_generation_id() -> None:
    """Unexpected provider strings are excluded from ordinary exception messages."""
    from rememberstack.adapters.openrouter import _completion_accounting_error

    error = _completion_accounting_error(
        body={"id": "private data\nnot-an-identifier", "error": {"code": "private"}},
        inline_reason="private provider message",
        metadata_attempts=0,
        metadata_error=RuntimeError("private transport details"),
    )
    assert "generation_id=None" in str(error)
    assert "inline_reason=other" in str(error)
    assert "private" not in str(error)


# A success status whose body is not a JSON object. Each body carries a private
# marker so the tests can prove the error never echoes body text.
_MALFORMED_SUCCESS_BODIES = [
    pytest.param(b"", "body=empty", id="empty"),
    pytest.param(b"\n" * 26 + b"   \t\r\n", "body=whitespace_only", id="whitespace"),
    pytest.param(b"<html>private-gateway</html>", "body=not_json", id="html"),
    pytest.param(
        b'\n\n{"choices":[{"message":{"content":"private-Prague',
        "body=not_json",
        id="truncated-object",
    ),
    pytest.param(b"\xc3\x28private", "invalid text encoding", id="bad-encoding"),
    pytest.param(b'["private-item"]', "json_type=array", id="array"),
    pytest.param(b'"private-string"', "json_type=string", id="string"),
    pytest.param(b"null", "json_type=null", id="null"),
    pytest.param(b"42", "json_type=number", id="number"),
]


def _assert_safe_typed_success_body_error(
    *, error: OpenRouterProviderError, path: str, expected: str
) -> None:
    """The broken success reply is a plain typed error with safe facts only.

    Privacy here covers the message and the exception chain: no decoder
    exception (whose ``doc`` holds the raw body) is attached as cause or
    context, so a printed traceback cannot show one. It does not claim the
    response object is gone from memory.
    """
    from rememberstack.adapters.openrouter import OpenRouterInvalidResponseError

    message = str(error)
    assert type(error) is OpenRouterProviderError
    assert not isinstance(error, OpenRouterInvalidResponseError)
    assert f"OpenRouter {path} returned 200" in message
    assert expected in message
    assert "body_bytes=" in message
    assert "private" not in message
    assert "test-key" not in message
    assert error.usage is None
    assert error.retryable_unbilled is False
    assert error.status_code == 200
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize(("content", "expected"), _MALFORMED_SUCCESS_BODIES)
def test_unrotated_chat_malformed_success_body_is_one_typed_transport_error(
    monkeypatch: pytest.MonkeyPatch, content: bytes, expected: str
) -> None:
    """Shared ``_post``: no retry, no unbilled flag, one transport record."""
    recorder = _FakeRecorder()
    provider, seen, sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(api_key="test-key"),
        responses=[httpx.Response(200, content=content)],
        recorder=recorder,
    )
    try:
        with pytest.raises(OpenRouterProviderError) as raised:
            provider.generate(
                request=ModelRequest(model="openai/gpt-4o-mini", prompt="x"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    _assert_safe_typed_success_body_error(
        error=raised.value, path="/chat/completions", expected=expected
    )
    assert raised.value.provider_host is None
    assert len(seen) == 1
    assert sleeps == []
    assert len(recorder.records) == 1
    record = recorder.records[0]
    assert record.outcome == "transport_error"
    assert record.error == str(raised.value)
    assert record.usage is None
    assert record.raw_content is None
    assert record.provider_host is None


@pytest.mark.parametrize(("content", "expected"), _MALFORMED_SUCCESS_BODIES)
def test_rotated_chat_malformed_success_body_keeps_targeted_host_without_rotating(
    monkeypatch: pytest.MonkeyPatch, content: bytes, expected: str
) -> None:
    """Rotation: the reply may be billed, so it never advances to another slug."""
    recorder = _FakeRecorder()
    provider, seen, sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key", chat_provider_order=["deepinfra", "relace"]
        ),
        responses=[httpx.Response(200, content=content)],
        recorder=recorder,
    )
    try:
        with pytest.raises(OpenRouterProviderError) as raised:
            provider.generate(
                request=ModelRequest(model="z-ai/glm-5.3-flash", prompt="x"),
                response_type=_Answer,
            )
    finally:
        provider._client.close()

    _assert_safe_typed_success_body_error(
        error=raised.value, path="/chat/completions", expected=expected
    )
    assert raised.value.provider_host == "deepinfra"
    assert len(seen) == 1
    assert sleeps == []
    assert [(r.outcome, r.provider_host, r.usage) for r in recorder.records] == [
        ("transport_error", "deepinfra", None)
    ]


@pytest.mark.parametrize(("content", "expected"), _MALFORMED_SUCCESS_BODIES)
def test_embedding_malformed_success_body_is_typed_transport_not_poison(
    monkeypatch: pytest.MonkeyPatch, content: bytes, expected: str
) -> None:
    """Embeddings share ``_post``: a typed outage error, never a poison verdict."""
    provider, seen, sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(api_key="test-key"),
        responses=[httpx.Response(200, content=content)],
    )
    try:
        with pytest.raises(OpenRouterProviderError) as raised:
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b", texts=("memory",)
                )
            )
    finally:
        provider._client.close()

    _assert_safe_typed_success_body_error(
        error=raised.value, path="/embeddings", expected=expected
    )
    assert len(seen) == 1
    assert sleeps == []


def test_whitespace_decode_error_reports_offset_like_the_bare_decoder() -> None:
    """The decoder's fixed reason and offset survive; the body text does not."""
    from rememberstack.adapters.openrouter import _success_body

    content = b" \n" * 26 + b" " * 91
    with pytest.raises(OpenRouterProviderError) as raised:
        _success_body(
            response=httpx.Response(200, content=content),
            path="/chat/completions",
            provider_host="deepinfra",
        )

    message = str(raised.value)
    assert "body=whitespace_only" in message
    assert f"body_bytes={len(content)}" in message
    assert f"decode_error='Expecting value', decode_pos={len(content)}" in message
    assert raised.value.provider_host == "deepinfra"
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


@pytest.mark.parametrize("rotated", [False, True], ids=["unrotated", "rotated"])
@pytest.mark.parametrize("padding", [b"", b"\n\n \n"], ids=["plain", "padded"])
def test_valid_chat_success_body_still_parses_on_both_routes(
    monkeypatch: pytest.MonkeyPatch, rotated: bool, padding: bytes
) -> None:
    """Valid objects, including whitespace-padded ones, are unchanged controls."""
    recorder = _FakeRecorder()
    body = padding + json.dumps(_completion(content='{"answer":"Prague"}')).encode()
    provider, seen, sleeps = _mock_chat_provider(
        monkeypatch=monkeypatch,
        settings=OpenRouterSettings(
            api_key="test-key",
            chat_provider_order=["deepinfra", "relace"] if rotated else None,
        ),
        responses=[httpx.Response(200, content=body)],
        recorder=recorder,
    )
    try:
        response = provider.generate(
            request=ModelRequest(model="openai/gpt-4o-mini", prompt="Where?"),
            response_type=_Answer,
        )
    finally:
        provider._client.close()

    assert response.output.answer == "Prague"
    assert response.usage.cost_usd == Decimal("0.0001")
    assert len(seen) == 1
    assert sleeps == []
    assert [r.outcome for r in recorder.records] == ["succeeded"]


def test_valid_embedding_success_body_still_parses() -> None:
    """The shared ``_post`` path still returns a valid embedding object."""
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"\n "
            + json.dumps(
                {
                    "model": "qwen/qwen3-embedding-8b",
                    "usage": {"prompt_tokens": 4, "cost": "0.000004"},
                    "data": [{"index": 0, "embedding": [0.25, 0.5]}],
                }
            ).encode(),
        )

    provider._client.close()
    provider._client = httpx.Client(
        base_url="https://openrouter.invalid/api/v1",
        transport=httpx.MockTransport(handle),
    )
    try:
        response = provider.embed(
            request=EmbeddingRequest(model="qwen/qwen3-embedding-8b", texts=("memory",))
        )
    finally:
        provider._client.close()

    assert response.vectors == ((0.25, 0.5),)
    assert response.usage.tokens_in == 4


@pytest.mark.parametrize(
    ("slug", "zdr", "base_url", "passage", "qualifies"),
    [
        ("nebius/bf16", True, "https://openrouter.ai/api/v1", True, True),
        ("nebius", True, "https://openrouter.ai/api/v1", True, False),
        ("nebius/bf16", False, "https://openrouter.ai/api/v1", True, False),
        ("nebius/bf16", True, "https://custom.example/v1", True, False),
        ("nebius/bf16", True, "https://openrouter.ai/api/v1", False, False),
    ],
)
def test_d162_pin_controls_wire_rejection(
    slug: str,
    zdr: bool,
    base_url: str,
    passage: bool,
    qualifies: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rememberstack.adapters import openrouter
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected

    monkeypatch.setattr(openrouter.time, "sleep", lambda _: None)
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider=slug, zdr=zdr, base_url=base_url
        )
    )

    def respond(request: httpx.Request) -> httpx.Response:
        expected: dict[str, object] = {"only": [slug], "allow_fallbacks": False}
        if zdr:
            expected.update(zdr=True, data_collection="deny")
        assert json.loads(request.content) == {
            "provider": expected,
            "model": "qwen/qwen3-embedding-8b",
            "input": ["D80 rendered text"],
            "dimensions": 1536,
        }
        return httpx.Response(
            429,
            json={
                "error": {
                    "code": 429,
                    "metadata": {
                        "raw": json.dumps(
                            {"error": {"code": "context_length_exceeded"}}
                        )
                    },
                }
            },
        )

    provider._client.close()
    with httpx.Client(
        base_url=base_url, transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        error_type = (
            ProviderEmbeddingInputRejected if qualifies else OpenRouterProviderError
        )
        with pytest.raises(error_type) as rejected:
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b",
                    dimensions=1536,
                    texts=("D80 rendered text",),
                    hosted_passage=passage,
                )
            )
    if qualifies:
        assert str(rejected.value) == "embedding.input_too_large"


@pytest.mark.parametrize(
    ("status", "outer_error"),
    [(400, {"code": "invalid_input", "param": "input"}), (502, {"code": 502})],
    ids=["generic-input-wrapper", "capacity-wrapper"],
)
def test_d162_upstream_size_rejection_takes_precedence(
    status: int, outer_error: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    from rememberstack.adapters import openrouter
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected

    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider="nebius/bf16", zdr=True
        )
    )
    waits: list[float] = []
    monkeypatch.setattr(openrouter.time, "sleep", waits.append)

    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={
                "error": {
                    **outer_error,
                    "metadata": {"raw": {"error": {"type": "context_length_exceeded"}}},
                }
            },
        )

    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        with pytest.raises(ProviderEmbeddingInputRejected) as rejected:
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b",
                    texts=("D80 text",),
                    hosted_passage=True,
                )
            )

    assert rejected.value.code == "embedding.input_too_large"
    assert rejected.value.status_code == status
    assert waits == []


@pytest.mark.parametrize("large_field_location", ["outer", "upstream"])
@pytest.mark.parametrize(
    "evidence",
    [
        "none",
        "billed",
        "invalid_cost",
        "invalid_tokens",
        "duplicate_tokens",
        "upstream_usage",
        "upstream_output",
        "upstream_usage_503",
        "upstream_output_503",
        "upstream_duplicate_metadata_503",
    ],
)
def test_d162_large_unused_integer_preserves_typed_input_rejection(
    large_field_location: str, evidence: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rememberstack.adapters import openrouter
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected

    oversize = "9" * 5000
    upstream = '{"error":{"code":"context_length_exceeded"}}'
    if evidence.startswith("upstream_usage"):
        upstream = upstream[:-1] + ', "usage":{"prompt_tokens":4,"cost":"0.01"}}'
    if evidence.startswith("upstream_output"):
        upstream = upstream[:-1] + ', "data":[{"index":0,"embedding":[0.5]}]}'
    if large_field_location == "upstream":
        upstream = upstream[:-1] + f',"ignored":{oversize}' + "}"
    status = 503 if evidence in ("none", "billed") or evidence.endswith("_503") else 413
    envelope: dict[str, object] = {
        "error": {"code": status, "metadata": {"raw": upstream}}
    }
    if evidence == "billed":
        envelope["usage"] = {"prompt_tokens": 4, "cost": "0.01"}
    if evidence == "invalid_cost":
        envelope["usage"] = {"prompt_tokens": 4, "cost": "fixture_cost"}
    body = json.dumps(envelope)
    if evidence == "upstream_duplicate_metadata_503":
        body = (
            '{"error":{"code":503,'
            '"metadata":{"raw":{"usage":{"cost":"0.01"}}},'
            '"metadata":{"error_type":"provider_unavailable","raw":'
            + json.dumps(upstream)
            + "}}}"
        )
    if evidence == "invalid_cost":
        body = body.replace('"fixture_cost"', oversize)
    if evidence == "invalid_tokens":
        body = body[:-1] + f', "usage":{{"prompt_tokens":{oversize}}}' + "}"
    if evidence == "duplicate_tokens":
        body = (
            body[:-1]
            + f', "usage":{{"prompt_tokens":{oversize},"prompt_tokens":4}}'
            + "}"
        )
    if large_field_location == "outer":
        body = body[:-1] + f',"ignored":{oversize}' + "}"

    respond = Mock(side_effect=lambda _: httpx.Response(status, content=body.encode()))
    waits: list[float] = []
    monkeypatch.setattr(openrouter.time, "sleep", waits.append)
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider="nebius/bf16", zdr=True
        )
    )
    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        error_type = (
            ProviderEmbeddingInputRejected
            if evidence == "none"
            else OpenRouterProviderError
        )
        with pytest.raises(error_type) as rejected:
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b",
                    texts=("fixture",),
                    hosted_passage=True,
                )
            )
    if evidence == "none":
        assert isinstance(rejected.value, ProviderEmbeddingInputRejected)
        assert rejected.value.code == "embedding.input_too_large"
    assert rejected.value.status_code == status
    respond.assert_called_once()
    assert waits == []


@pytest.mark.parametrize(
    ("status", "error", "empty_usage", "vectors"),
    [
        (200, {"code": 503}, {"usage": None}, []),
        (503, {"metadata": {"error_type": "provider_unavailable"}}, {}, []),
        (503, {"metadata": {"error_type": "provider_unavailable"}}, {}, None),
        (
            402,
            {"metadata": {"reason": "in_flight_budget_exhausted"}},
            {"usage": None},
            [],
        ),
    ],
)
def test_hosted_embedding_retries_empty_transient_response(
    status: int,
    error: dict[str, object],
    empty_usage: dict[str, object],
    vectors: list[object] | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", waits.append)
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider="nebius/bf16", zdr=True
        )
    )
    request = EmbeddingRequest(
        model="qwen/qwen3-embedding-8b", texts=("fixture",), hosted_passage=True
    )
    respond = Mock(
        side_effect=[
            httpx.Response(
                status,
                json={"id": "fixture", "error": error, "data": vectors, **empty_usage},
                headers={"Retry-After": "1"},
            ),
            httpx.Response(
                200,
                json={
                    "model": request.model,
                    "data": [{"index": 0, "embedding": [1.0, 0.5]}],
                    "usage": {"prompt_tokens": 4, "cost": "0.01"},
                },
            ),
        ]
    )
    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        result = provider.embed(request=request)
    assert result.vectors == ((1.0, 0.5),)
    assert result.usage.cost_usd == Decimal("0.01")
    assert respond.call_count == 2
    assert len(waits) == 1


@pytest.mark.parametrize("status", [402, 413])
@pytest.mark.parametrize(
    "usage_kind", ["malformed", "duplicate_malformed", "duplicate_null"]
)
def test_hosted_embedding_does_not_repeat_ambiguous_usage(
    status: int, usage_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", waits.append)
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider="nebius/bf16", zdr=True
        )
    )
    request = EmbeddingRequest(
        model="qwen/qwen3-embedding-8b",
        texts=("first input", "second input"),
        hosted_passage=True,
    )
    error = (
        {"metadata": {"reason": "in_flight_budget_exhausted"}}
        if status == 402
        else {"code": "context_length_exceeded"}
    )
    body = json.dumps({"error": error, "data": []})[:-1]
    if usage_kind.startswith("duplicate"):
        body += ', "usage": {"cost": "0.01", "prompt_tokens": 4}'
    malformed_usage = "null" if usage_kind == "duplicate_null" else "9" * 5000
    body += ', "usage": ' + malformed_usage + "}"
    respond = Mock(
        return_value=httpx.Response(status, content=body, headers={"Retry-After": "1"})
    )
    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        with pytest.raises(OpenRouterProviderError) as failure:
            provider.embed(request=request)
    assert failure.value.status_code == status
    respond.assert_called_once()
    assert waits == []


@pytest.mark.parametrize(
    ("error", "reports_usage", "status_code"),
    [
        ({"code": 408}, False, 408),
        ({"code": "408"}, True, 408),
        ("upstream timeout", False, 200),
        ("upstream timeout", True, 200),
        ({"code": 408.0}, False, 200),
        ({"code": 600}, False, 200),
        ({"code": 400}, False, 400),
        ({"code": 401}, False, 401),
        ({"code": 403}, False, 403),
        ({"code": 404}, False, 404),
    ],
    ids=(
        "timeout",
        "timeout-with-usage",
        "string-error",
        "string-error-with-usage",
        "non-integer-code",
        "out-of-range-code",
        "bare-400",
        "bare-401",
        "bare-403",
        "bare-404",
    ),
)
def test_d162_embedding_error_with_no_vectors_uses_the_worker_retry_budget(
    error: object, reports_usage: bool, status_code: int
) -> None:
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider="nebius/bf16", zdr=True
        )
    )
    request = EmbeddingRequest(
        model="qwen/qwen3-embedding-8b", texts=("D80 text",), hosted_passage=True
    )
    submitted: list[bytes] = []

    def respond(wire_request: httpx.Request) -> httpx.Response:
        submitted.append(wire_request.content)
        if len(submitted) == 1:
            envelope: dict[str, object] = {"id": "embedding-error", "error": error}
            if reports_usage:
                envelope.update(
                    model=request.model, usage={"prompt_tokens": 4, "cost": "0.01"}
                )
            return httpx.Response(200, json=envelope)
        return httpx.Response(
            200,
            json={
                "model": request.model,
                "data": [{"index": 0, "embedding": [1.0, 0.5]}],
                "error": None,
                "usage": {"prompt_tokens": 4, "cost": 0},
            },
        )

    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        with pytest.raises(OpenRouterProviderError) as failed:
            provider.embed(request=request)
        assert failed.value.status_code == status_code
        assert f"(status {status_code})" in str(failed.value)
        assert _dependency_unavailable(exception=failed.value) is (status_code == 408)
        if reports_usage:
            assert failed.value.usage is not None
            assert failed.value.usage.cost_usd == Decimal("0.01")
        else:
            assert failed.value.usage is None
            assert "without embedding data" in str(failed.value)
        assert not failed.value.retryable_unbilled
        assert len(submitted) == 1  # The worker owns the next attempt.
        assert provider.embed(request=request).vectors == ((1.0, 0.5),)

    assert len(submitted) == 2 and submitted[0] == submitted[1]


def test_managed_hosted_embedding_rejection_with_partial_usage_can_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rememberstack.model.model_provider import ProviderEmbeddingInputRejected

    call = Mock()
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.issue_provider_call", Mock(return_value=call)
    )
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider="nebius/bf16", zdr=True
        )
    )
    provider._client.close()
    response = httpx.Response(
        413,
        json={
            "id": "rejected-batch",
            "model": "qwen/qwen3-embedding-8b",
            "error": {"code": "context_length_exceeded"},
            "usage": {"prompt_tokens": 30},
        },
    )
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1",
        transport=httpx.MockTransport(lambda _: response),
    ) as client:
        provider._client = client
        with pytest.raises(
            ProviderEmbeddingInputRejected, match="embedding.input_too_large"
        ) as failure:
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b",
                    texts=("long input",),
                    hosted_passage=True,
                )
            )
    assert failure.value.status_code == 413
    call.unbilled.assert_not_called()
    call.record.assert_not_called()


def test_d162_embedding_null_error_with_missing_usage_is_an_accounting_error() -> None:
    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider="nebius/bf16", zdr=True
        )
    )
    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"id": "missing-usage", "error": None})
        ),
    ) as client:
        provider._client = client
        with pytest.raises(
            ProviderAccountingError, match="carries no usage accounting"
        ):
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b",
                    texts=("D80 text",),
                    hosted_passage=True,
                )
            )


@pytest.mark.parametrize(
    ("status", "body", "expected_status", "retry_after", "expected_wait"),
    [
        (429, {"error": {"code": 429, "message": "rate limit"}}, 429, "3600", 30.0),
        (
            502,
            {
                "error": {
                    "code": 502,
                    "metadata": {"raw": {"error": {"type": "invalid_input"}}},
                }
            },
            502,
            "3600",
            30.0,
        ),
        (200, {"error": {"code": 503, "message": "overloaded"}}, 503, "3600", 30.0),
        (200, {"error": {"code": 429}, "usage": None}, 429, "17", 17.0),
        (
            200,
            {
                "error": {
                    "code": "402",
                    "metadata": {"reason": "in_flight_budget_exhausted"},
                }
            },
            402,
            "17",
            17.0,
        ),
        (
            200,
            {
                "error": {
                    "code": 402,
                    "metadata": {"reason": "in_flight_budget_exhausted"},
                }
            },
            402,
            "3600",
            120.0,
        ),
    ],
    ids=[
        "throttle",
        "gateway-with-unqualified-code",
        "success-envelope-with-capacity-error",
        "success-envelope-with-null-usage",
        "success-envelope-with-credit-throttle",
        "credit-throttle-wait-cap",
    ],
)
def test_d162_capacity_retries_stay_bounded(
    status: int,
    body: dict[str, object],
    expected_status: int,
    retry_after: str,
    expected_wait: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rememberstack.adapters import openrouter

    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider_only=["nebius/bf16"], zdr=True
        )
    )
    waits: list[float] = []
    monkeypatch.setattr(openrouter.time, "sleep", waits.append)

    def reject(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Retry-After": retry_after}, json=body)

    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(reject)
    ) as client:
        provider._client = client
        with pytest.raises(OpenRouterProviderError) as rejected:
            provider.embed(
                request=EmbeddingRequest(
                    model="qwen/qwen3-embedding-8b",
                    texts=("D80 text",),
                    hosted_passage=True,
                )
            )
    assert rejected.value.status_code == expected_status
    assert waits == [expected_wait] * 3


@pytest.mark.parametrize(
    ("indices", "hosted", "expected_order"),
    [
        ((1, 0), True, (2.0, 1.0)),
        ((0, 0), False, (1.0, 2.0)),
        ((0, 0), True, None),
        ((0,), True, None),
        ((1, 2), True, None),
        ((-1, 0), True, None),
        ((False, 1), True, None),
        ((0.0, 1), True, None),
        (("0", "1"), True, None),
    ],
)
def test_d162_hosted_embedding_requires_one_integer_index_per_input(
    indices: tuple[object, ...], hosted: bool, expected_order: tuple[float, ...] | None
) -> None:
    from rememberstack.adapters.openrouter import OpenRouterInvalidResponseError

    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", embedding_provider_only=["nebius/bf16"], zdr=True
        )
    )

    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen/qwen3-embedding-8b",
                "data": [
                    {"index": index, "embedding": [float(position)] * 1536}
                    for position, index in enumerate(indices, start=1)
                ],
                "usage": {"prompt_tokens": 3, "total_tokens": 3, "cost": 0},
            },
        )

    request = EmbeddingRequest(
        model="qwen/qwen3-embedding-8b",
        texts=("first passage", "second passage"),
        dimensions=1536,
        hosted_passage=hosted,
    )
    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        if expected_order is None:
            with pytest.raises(OpenRouterInvalidResponseError, match="index|count"):
                provider.embed(request=request)
        else:
            response = provider.embed(request=request)
            assert tuple(vector[0] for vector in response.vectors) == expected_order


@pytest.mark.parametrize(
    ("status", "usage_fields", "unbilled"),
    [
        (429, {}, False),
        (200, {}, False),
        (429, {"error": {"message": "unknown failure"}}, False),
        (
            429,
            {"error": {"metadata": {"limit_source": "upstream_provider_shared_pool"}}},
            False,
        ),
        (
            429,
            {
                "error": {
                    "metadata": {"limit_source": "openrouter_free_tier_per_minute"}
                }
            },
            True,
        ),
        (503, {}, False),
        (
            503,
            {
                "error": {
                    "code": 200,
                    "metadata": {"error_type": "provider_unavailable"},
                }
            },
            False,
        ),
        (
            503,
            {
                "error": {
                    "code": 503,
                    "message": "Upstream did not confirm that flex processing is temporarily unavailable",
                }
            },
            False,
        ),
        (
            200,
            {
                "error": {
                    "code": 503,
                    "metadata": {"error_type": "provider_unavailable"},
                }
            },
            True,
        ),
        (
            402,
            {
                "error": {
                    "code": 403,
                    "metadata": {"reason": "in_flight_budget_exhausted"},
                }
            },
            False,
        ),
        (429, {"usage": None}, False),
        (429, {"usage": {"cost": 0.01}}, False),
    ],
)
def test_managed_rejection_requires_explicit_unbilled_envelope(
    status: int, usage_fields: dict[str, object], unbilled: bool
) -> None:
    from rememberstack.adapters.openrouter import explicit_unbilled_rejection

    body = {"error": {"code": 503 if status == 503 else 429}, **usage_fields}
    response = httpx.Response(status, json=body)
    assert explicit_unbilled_rejection(response=response, body=body) is unbilled


@pytest.mark.parametrize(
    ("body_id", "headers", "unbilled"),
    [
        (None, (), True),
        ("native", ("native",), True),
        ("native", ("different",), False),
        (None, ("native", "different"), False),
        ("native", ("",), False),
        (7, (), False),
    ],
)
def test_managed_capacity_rejection_requires_agreeing_supplied_native_ids(
    body_id: object, headers: tuple[str, ...], unbilled: bool
) -> None:
    from rememberstack.adapters.openrouter import explicit_unbilled_rejection

    body: dict[str, object] = {
        "error": {"code": 503, "metadata": {"error_type": "provider_unavailable"}}
    }
    if body_id is not None:
        body["id"] = body_id
    response = httpx.Response(
        503, json=body, headers=[("x-generation-id", item) for item in headers]
    )
    assert explicit_unbilled_rejection(response=response, body=body) is unbilled


@pytest.mark.parametrize(
    "wire",
    [
        '{"id":null,"id":"generation","error":{"code":503,"metadata":{"error_type":"provider_unavailable"}}}',
        '{"id":"generation","usage":{"cost":0.2,"cost":0.001}}',
        '{"id":"generation","error":{"code":503,"metadata":{"error_type":"provider_unavailable","raw":{"usage":{"cost":0.01}}}}}',
    ],
)
def test_managed_openrouter_duplicate_json_cannot_resolve_a_call(
    monkeypatch: pytest.MonkeyPatch, wire: str
) -> None:
    call = Mock()
    monkeypatch.setattr(
        "rememberstack.adapters.openrouter.issue_provider_call", Mock(return_value=call)
    )
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="offline"))
    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                503, content=wire, headers={"x-generation-id": "generation"}
            )
        ),
    ) as client:
        provider._client = client
        provider._post_once(path="/chat/completions", payload={"model": "test/model"})
    call.unbilled.assert_not_called()
    call.record.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        [{"index": 0, "embedding": [{"invalid": True}]}],
        [{"index": 0, "embedding": ["unreadable"]}],
        [{"index": 0, "embedding": "unreadable"}],
        [{"index": "unreadable", "embedding": [0.1]}],
        [{"index": ["unreadable"], "embedding": [0.1]}],
        [{"index": 0, "embedding": {"0.1": "unreadable"}}],
        [{"index": 0, "embedding": [["unreadable"]]}],
        ["unreadable"],
        "unreadable",
    ],
)
def test_invalid_embedding_values_fail_the_batch_as_a_provider_outage(
    data: object,
) -> None:
    from rememberstack.workers.e1 import _is_provider_outage

    if isinstance(data, list):
        first = data[0]
        data = [first, dict(first, index=1) if isinstance(first, dict) else first]
    body = json.dumps(
        {"model": "embed", "usage": {"prompt_tokens": 2, "cost": "0.001"}, "data": data}
    ).replace('"unreadable"', "9" * 5000)
    respond = Mock(return_value=httpx.Response(200, content=body))
    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="offline"))
    provider._client.close()
    with httpx.Client(
        base_url="https://provider.test", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        with pytest.raises(OpenRouterProviderError) as failure:
            provider.embed(
                request=EmbeddingRequest(model="embed", texts=("first", "second"))
            )
    assert _is_provider_outage(exc=failure.value)
    respond.assert_called_once()


@pytest.mark.parametrize(
    ("raw_usage", "confirms_price"),
    [
        ("null", True),
        ('{"prompt_tokens":2,"cost":null}', True),
        ('{"prompt_tokens":2,"cost":0}', True),
        ('{"prompt_tokens":2,"cost":0.012}', False),
        ('{"prompt_tokens":2,"cost":1e-999999999999999999999999}', False),
        ('{"prompt_tokens":2,"cost":' + "9" * 5000 + "}", False),
        ("9" * 5000, False),
        (json.dumps('{"cost":"0.01"}'), False),
    ],
)
def test_durable_dispatch_reconciles_inline_price_with_generation_lookup(
    raw_usage: str, confirms_price: bool
) -> None:
    from rememberstack.model.provider_cost import bind_provider_dispatch
    from rememberstack.model.provider_cost import ProviderDispatchScope

    scope = Mock(spec=ProviderDispatchScope)
    call = scope.issue.return_value
    model = "test/model"
    post_body = json.dumps(
        {
            "id": "native",
            "model": model,
            "choices": [{"message": {"content": '{"answer":"ok"}'}}],
            "usage": "fixture_usage",
        }
    ).replace('"fixture_usage"', raw_usage)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, content=post_body)
        assert request.url.params["id"] == "native"
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": "native",
                    "model": model,
                    "tokens_prompt": 2,
                    "tokens_completion": 1,
                    "total_cost": "0",
                }
            },
        )

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="offline"))
    provider._client.close()
    with (
        httpx.Client(
            base_url="https://openrouter.ai/api/v1",
            transport=httpx.MockTransport(respond),
        ) as client,
        bind_provider_dispatch(scope=scope),
    ):
        provider._client = client
        response = provider.generate(
            request=ModelRequest(model=model, prompt="offline"), response_type=_Answer
        )
    assert response.output.answer == "ok"
    scope.issue.assert_called_once_with(provider="openrouter", model=model, unit=None)
    call.unbilled.assert_not_called()
    if confirms_price:
        call.record.assert_called_once_with(native_id="native", cost_usd=Decimal("0"))
    else:
        call.record.assert_not_called()


@pytest.mark.parametrize("routed", [False, True])
def test_managed_flex_message_preserves_retry_without_resolving_its_slot(
    monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    first, second = Mock(), Mock()
    issue = Mock(side_effect=(first, second))
    monkeypatch.setattr("rememberstack.adapters.openrouter.issue_provider_call", issue)
    monkeypatch.setattr("rememberstack.adapters.openrouter.time.sleep", lambda _: None)
    responses = iter(
        [
            httpx.Response(
                200,
                json={
                    "id": "gen-ambiguous",
                    "error": {"message": "Flex processing is temporarily unavailable."},
                },
            ),
            httpx.Response(
                200,
                json={
                    "id": "gen-completed",
                    "model": "openai/gpt-6-luna",
                    "choices": [{"message": {"content": '{"answer":"ok"}'}}],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "cost": "0.01",
                    },
                },
            ),
        ]
    )

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        return next(responses)

    provider = OpenRouterModelProvider(
        settings=OpenRouterSettings(
            api_key="offline", chat_provider_only=["openai/flex"] if routed else None
        )
    )
    provider._client.close()
    with httpx.Client(
        base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(respond)
    ) as client:
        provider._client = client
        response = provider.generate(
            request=ModelRequest(model="openai/gpt-6-luna", prompt="offline"),
            response_type=_Answer,
        )
    assert response.output.answer == "ok"
    assert issue.call_count == 2
    first.unbilled.assert_not_called()
    first.record.assert_not_called()
    second.record.assert_called_once_with(
        native_id="gen-completed", cost_usd=Decimal("0.01")
    )
