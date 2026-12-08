"""System One (Jev) through OpenRouter: key, ZDR routing, and billed cost."""

from decimal import Decimal
import json
from typing import Literal
from unittest.mock import Mock

import httpx
import pytest

from rememberstack.adapters.openrouter import OpenRouterSettings
from rememberstack.adapters.systemone import build_systemone_provider
from rememberstack.adapters.testing.systemone import RecordingSystemOne
from rememberstack.adapters.typesafe import ConfigurationError
from rememberstack.adapters.typesafe import TypeSafeProviderError
from rememberstack.adapters.typesafe import TypeSafeSettings
from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
from rememberstack.adapters.typesafe import TypeSafeUnavailableError
from rememberstack.model import ProviderAccountingError
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from tests.t4_test_doubles import match_first_t4_candidate
from tests.t4_test_doubles import matching_systemone
from tests.t4_test_doubles import T4_WIRE_MODEL

_OPENROUTER_BODY: dict[str, object] = {
    "id": "gen-dec-1789738314-X5e5eKGQdvR9rblyX250",
    "model": "typesafe/jev-1.13-20260917",
    "provider": "TypeSafe",
    "answers": {"match": {"choice": "NEW", "confidence": 0.97}},
    # Deliberately unlike the direct route's local price (476 x $0.042/M =
    # 0.000019992), so the test proves the billed cost is the one recorded.
    "usage": {"input_tokens": 476, "output_tokens": 70, "cost": 0.0000731},
}


def _capture(
    *, body: dict[str, object], seen: list[httpx.Request]
) -> httpx.MockTransport:
    """Record each request and answer with one fixed body."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def _routed_client(
    *, openrouter: OpenRouterSettings, transport: httpx.MockTransport
) -> TypeSafeSystemOneClient:
    """Build through the composition seam, then swap in the mock transport."""
    provider = build_systemone_provider(
        settings=TypeSafeSettings(
            route="openrouter",
            api_key="direct-typesafe-key",
            base_url="https://api.typesafe.ai/v1",
        ),
        openrouter=openrouter,
    )
    assert isinstance(provider, TypeSafeSystemOneClient)
    provider.close()
    provider._client = httpx.Client(transport=transport)  # noqa: SLF001 - test seam
    return provider


def test_openrouter_route_uses_deployment_key_and_zdr_routing() -> None:
    """The deployment's OpenRouter key and ZDR flag govern every Jev call."""
    seen: list[httpx.Request] = []
    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-child-key", zdr=True),
        transport=_capture(body=_OPENROUTER_BODY, seen=seen),
    )
    try:
        answers, usage = client.evaluate(
            state={"text": "Ada moved to Paris."},
            questions={"match": {"type": "choice", "criteria": "Same fact?"}},
        )
    finally:
        client.close()

    request = seen[0]
    assert str(request.url) == "https://openrouter.ai/api/v1/systemone"
    assert request.headers["Authorization"] == "Bearer project-child-key"
    assert json.loads(request.content) == {
        "model": "jev-latest",
        "state": {"text": "Ada moved to Paris."},
        "questions": {"match": {"type": "choice", "criteria": "Same fact?"}},
        "provider": {"zdr": True, "data_collection": "deny"},
    }
    assert answers == _OPENROUTER_BODY["answers"]
    assert usage.model_name == "typesafe/jev-1.13-20260917"
    assert usage.tokens_in == 476
    assert usage.tokens_out == 70
    assert usage.cost_usd == Decimal("0.0000731")


@pytest.mark.parametrize("conflict", ["none", "body", "headers", "null"])
def test_openrouter_jev_requires_agreeing_native_identity(
    monkeypatch: pytest.MonkeyPatch, conflict: str
) -> None:
    call = Mock()
    monkeypatch.setattr(
        "rememberstack.adapters.typesafe.issue_provider_call", Mock(return_value=call)
    )
    native_id = str(_OPENROUTER_BODY["id"])

    def response(request: httpx.Request) -> httpx.Response:
        body = dict(_OPENROUTER_BODY)
        # With no body ID, repeated disagreeing headers still cannot certify.
        if conflict == "headers":
            del body["id"]
        if conflict == "null":
            body["id"] = None
        header_ids = [native_id]
        if conflict == "body":
            header_ids = ["different"]
        if conflict == "headers":
            header_ids.append("different")
        return httpx.Response(
            200,
            json=body,
            headers=[("x-generation-id", identity) for identity in header_ids],
        )

    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key"),
        transport=httpx.MockTransport(response),
    )
    try:
        client.evaluate(state={}, questions={})
    finally:
        client.close()
    if conflict != "none":
        call.record.assert_not_called()
        call.unbilled.assert_not_called()
    else:
        call.record.assert_called_once_with(
            native_id=native_id,
            cost_usd=Decimal("0.0000731"),
            billable_units=None,
            serving_model="typesafe/jev-1.13-20260917",
        )


@pytest.mark.parametrize("null_id", [False, True])
def test_openrouter_jev_accounts_explicit_budget_rejection_without_retry(
    monkeypatch: pytest.MonkeyPatch, null_id: bool
) -> None:
    call = Mock()
    issue = Mock(return_value=call)
    monkeypatch.setattr("rememberstack.adapters.typesafe.issue_provider_call", issue)

    def rejected(_: httpx.Request) -> httpx.Response:
        body: dict[str, object] = {
            "error": {"code": 402, "metadata": {"reason": "in_flight_budget_exhausted"}}
        }
        if null_id:
            body["id"] = None
        return httpx.Response(
            402, json=body, headers={"x-generation-id": "gen-rejected"}
        )

    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key"),
        transport=httpx.MockTransport(rejected),
    )
    try:
        with pytest.raises(TypeSafeProviderError, match="402"):
            client.evaluate(state={}, questions={})
    finally:
        client.close()
    assert issue.call_count == 1
    assert call.unbilled.call_count == int(not null_id)
    call.record.assert_not_called()


@pytest.mark.parametrize(
    ("status", "oversized_extra"), [(422, False), (503, False), (503, True)]
)
def test_openrouter_jev_keeps_exact_cost_on_a_billed_error(
    monkeypatch: pytest.MonkeyPatch, status: int, oversized_extra: bool
) -> None:
    call = Mock()
    issue = Mock(return_value=call)
    monkeypatch.setattr("rememberstack.adapters.typesafe.issue_provider_call", issue)

    def rejected(_: httpx.Request) -> httpx.Response:
        body = json.dumps({**_OPENROUTER_BODY, "error": {"code": status}}).encode()
        if oversized_extra:
            body = body[:-1] + b', "ignored": ' + b"9" * 5000 + b"}"
        return httpx.Response(
            status,
            content=body,
            headers={"x-generation-id": str(_OPENROUTER_BODY["id"])},
        )

    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key"),
        transport=httpx.MockTransport(rejected),
    )
    try:
        with pytest.raises(TypeSafeProviderError) as failure:
            client.evaluate(state={}, questions={})
    finally:
        client.close()
    assert issue.call_count == 1
    assert failure.value.status_code == status
    call.unbilled.assert_not_called()
    call.record.assert_called_once_with(
        native_id=_OPENROUTER_BODY["id"],
        cost_usd=Decimal("0.0000731"),
        billable_units=None,
        serving_model="typesafe/jev-1.13-20260917",
    )


@pytest.mark.parametrize("rejected_tariff", [False, True])
def test_direct_jev_keeps_tariff_usage_on_a_nonretryable_error(
    monkeypatch: pytest.MonkeyPatch, rejected_tariff: bool
) -> None:
    call = Mock()
    rejected = ProviderCostEvidenceRejected("wrong serving model")
    if rejected_tariff:
        call.record.side_effect = rejected
    issue = Mock(return_value=call)
    monkeypatch.setattr("rememberstack.adapters.typesafe.issue_provider_call", issue)
    body = {"model": "jev-1.13-20260917", "usage": {"input_tokens": 476}}
    provider = TypeSafeSystemOneClient(
        settings=TypeSafeSettings(route="typesafe", api_key="test-key")
    )
    provider.close()
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                422, json=body, headers={"x-request-id": "direct-1"}
            )
        )
    ) as client:
        provider._client = client
        with pytest.raises(
            ProviderCostEvidenceRejected if rejected_tariff else TypeSafeProviderError
        ) as failure:
            provider.evaluate(state={}, questions={})
    assert failure.value.status_code == 422
    assert failure.value.__cause__ is failure.value.__context__ is None
    issue.assert_called_once_with(
        provider="typesafe", model="jev-latest", unit="input_token"
    )
    call.record.assert_called_once_with(
        native_id="direct-1",
        cost_usd=Decimal("0.000019992"),
        billable_units=476,
        serving_model="jev-1.13-20260917",
    )


@pytest.mark.parametrize("status", [422, 503])
def test_a_managed_jev_failure_without_a_native_id_is_unaccountable(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """A managed error response that carries usage but no request id cannot
    resolve its cost slot: the adapter raises an accounting failure,
    so no caller repeats a possibly billed call as an outage."""
    call = Mock()
    monkeypatch.setattr(
        "rememberstack.adapters.typesafe.issue_provider_call", Mock(return_value=call)
    )
    respond = Mock(
        return_value=httpx.Response(
            status, json={"model": "jev-1.14.0", "usage": {"input_tokens": 30}}
        )
    )
    provider = TypeSafeSystemOneClient(
        settings=TypeSafeSettings(route="typesafe", api_key="test-key")
    )
    provider.close()
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        with pytest.raises(ProviderAccountingError) as failure:
            provider.evaluate(state={}, questions={})
    respond.assert_called_once()
    assert failure.value.status_code == status
    assert failure.value.__cause__ is failure.value.__context__ is None
    call.record.assert_not_called()


@pytest.mark.parametrize("status", [422, 503])
@pytest.mark.parametrize("top_level_usage", [True, False])
def test_a_managed_jev_wrapped_charge_is_unaccountable(
    monkeypatch: pytest.MonkeyPatch, status: int, top_level_usage: bool
) -> None:
    """An OpenRouter error response whose charge sits inside its error wrapper
    cannot resolve its cost slot, even beside valid top-level usage and a
    generation id: the adapter raises an accounting failure."""
    call = Mock()
    issue = Mock(return_value=call)
    monkeypatch.setattr("rememberstack.adapters.typesafe.issue_provider_call", issue)
    body: dict[str, object] = {
        **_OPENROUTER_BODY,
        "error": {"code": status, "metadata": {"raw": {"usage": {"cost": "0.01"}}}},
    }
    if not top_level_usage:
        del body["usage"]
    respond = Mock(
        return_value=httpx.Response(
            status, json=body, headers={"x-generation-id": str(_OPENROUTER_BODY["id"])}
        )
    )
    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key"),
        transport=httpx.MockTransport(respond),
    )
    try:
        with pytest.raises(ProviderAccountingError) as failure:
            client.evaluate(state={}, questions={})
    finally:
        client.close()
    respond.assert_called_once()
    issue.assert_called_once()
    assert failure.value.status_code == status
    assert failure.value.__cause__ is failure.value.__context__ is None
    call.unbilled.assert_not_called()
    call.record.assert_not_called()


@pytest.mark.parametrize("route", ["openrouter", "typesafe"])
def test_managed_jev_ambiguous_completion_does_not_retry(
    monkeypatch: pytest.MonkeyPatch, route: Literal["openrouter", "typesafe"]
) -> None:
    call = Mock()
    issue = Mock(return_value=call)
    monkeypatch.setattr("rememberstack.adapters.typesafe.issue_provider_call", issue)
    duplicate = (
        b'{"usage":{"cost":0.01,"cost":0.001}}'
        if route == "openrouter"
        else b'{"usage":{"input_tokens":30,"input_tokens":3}}'
    )
    respond = Mock(return_value=httpx.Response(503, content=duplicate))
    provider = TypeSafeSystemOneClient(
        settings=TypeSafeSettings(route=route, api_key="test-key"),
        openrouter=OpenRouterSettings(api_key="test-key", zdr=False),
    )
    provider.close()
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider._client = client
        with pytest.raises(ProviderAccountingError) as failure:
            provider.evaluate(state={}, questions={})
    respond.assert_called_once()
    issue.assert_called_once()
    assert failure.value.status_code == 503
    assert failure.value.__cause__ is failure.value.__context__ is None
    call.unbilled.assert_not_called()
    call.record.assert_not_called()


@pytest.mark.parametrize("status", [402, 503])
def test_managed_jev_wrapped_charge_cannot_close_a_capacity_rejection(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rememberstack.model.provider_cost import bind_provider_dispatch
    from rememberstack.model.provider_cost import ProviderDispatchScope

    scope = Mock(spec=ProviderDispatchScope)
    call = scope.issue.return_value
    body = (
        json.dumps(
            {
                "id": "native",
                "error": {
                    "code": status,
                    "metadata": {
                        "reason": "in_flight_budget_exhausted",
                        "error_type": "provider_unavailable",
                        "raw": {"usage": {"cost": "0.01"}},
                    },
                },
            }
        )[:-1]
        + ', "ignored": '
        + "9" * 5000
        + "}"
    )
    respond = Mock(return_value=httpx.Response(status, content=body))
    monkeypatch.setattr("rememberstack.adapters.typesafe.time.sleep", lambda _: None)
    provider = _routed_client(
        openrouter=OpenRouterSettings(api_key="test-key"),
        transport=httpx.MockTransport(respond),
    )
    try:
        with (
            bind_provider_dispatch(scope=scope),
            pytest.raises(ProviderAccountingError),
        ):
            provider.evaluate(state={}, questions={})
    finally:
        provider.close()
    respond.assert_called_once()
    scope.issue.assert_called_once()
    call.unbilled.assert_not_called()
    call.record.assert_not_called()


def test_openrouter_route_without_zdr_sends_no_provider_preferences() -> None:
    """ZDR is opt-in per deployment, mirroring OpenRouter chat and embeddings."""
    seen: list[httpx.Request] = []
    client = _routed_client(
        openrouter=OpenRouterSettings(
            api_key="project-key", base_url="https://gateway.example/api/v1"
        ),
        transport=_capture(body=_OPENROUTER_BODY, seen=seen),
    )
    try:
        client.evaluate(state={}, questions={})
    finally:
        client.close()

    assert str(seen[0].url) == "https://gateway.example/api/v1/systemone"
    assert "provider" not in json.loads(seen[0].content)


def test_each_deployment_pays_with_its_own_openrouter_key() -> None:
    """Two deployments in one process never share a System One credential."""
    seen: list[httpx.Request] = []
    for key in ("project-a-key", "project-b-key"):
        client = _routed_client(
            openrouter=OpenRouterSettings(api_key=key, zdr=True),
            transport=_capture(body=_OPENROUTER_BODY, seen=seen),
        )
        try:
            client.evaluate(state={}, questions={})
        finally:
            client.close()

    assert [request.headers["Authorization"] for request in seen] == [
        "Bearer project-a-key",
        "Bearer project-b-key",
    ]


def test_direct_typesafe_route_is_unchanged() -> None:
    """The direct route keeps TypeSafe's key, URL, payload and list price."""
    seen: list[httpx.Request] = []
    provider = build_systemone_provider(
        settings=TypeSafeSettings(route="typesafe", api_key="direct-key"),
        openrouter=OpenRouterSettings(api_key="openrouter-key"),
    )
    assert isinstance(provider, TypeSafeSystemOneClient)
    provider.close()
    provider._client = httpx.Client(  # noqa: SLF001 - test seam
        transport=_capture(
            body={
                "model": "jev-latest",
                "answers": {},
                "usage": {"input_tokens": 1_000_000, "output_tokens": 3},
            },
            seen=seen,
        )
    )
    try:
        _answers, usage = provider.evaluate(state={}, questions={})
    finally:
        provider.close()

    assert str(seen[0].url) == "https://api.typesafe.ai/v1/systemone"
    assert seen[0].headers["Authorization"] == "Bearer direct-key"
    assert "provider" not in json.loads(seen[0].content)
    assert usage.model_name == "typesafe/jev-latest"
    assert usage.cost_usd == Decimal("0.042")


@pytest.mark.parametrize(
    ("route", "model", "wire_model", "serving_model"),
    [
        ("openrouter", T4_WIRE_MODEL, T4_WIRE_MODEL, T4_WIRE_MODEL),
        ("typesafe", "jev-1.14.0", "jev-1.14.0", "typesafe/jev-1.14.0"),
        ("typesafe", None, "jev-latest", "typesafe/jev-latest"),
    ],
)
def test_recording_transport_echoes_the_requested_model(
    route: Literal["openrouter", "typesafe"],
    model: str | None,
    wire_model: str,
    serving_model: str,
) -> None:
    recorder = matching_systemone()
    state = {"candidates": [{"handle": "C1", "selectable": True}]}
    with httpx.Client(transport=recorder.transport()) as http:
        client = TypeSafeSystemOneClient(
            settings=TypeSafeSettings(route=route, api_key="test-key"),
            openrouter=OpenRouterSettings(api_key="test-key")
            if route == "openrouter"
            else None,
            client=http,
        )
        answers, usage = client.evaluate(model=model, state=state, questions={})

    assert [call.model for call in recorder.calls] == [wire_model]
    assert answers == match_first_t4_candidate(state)
    assert usage.model_name == serving_model


def test_recording_transport_preserves_an_explicit_serving_model_mismatch() -> None:
    recorder = RecordingSystemOne(
        script=match_first_t4_candidate, served_model="typesafe/jev-1.15"
    )
    with httpx.Client(transport=recorder.transport()) as http:
        client = TypeSafeSystemOneClient(
            settings=TypeSafeSettings(route="openrouter"),
            openrouter=OpenRouterSettings(api_key="test-key"),
            client=http,
        )
        with pytest.raises(
            ProviderAccountingError, match="serving model does not match"
        ):
            client.evaluate(model=T4_WIRE_MODEL, state={"candidates": []}, questions={})


@pytest.mark.parametrize(
    "usage",
    (
        {"input_tokens": 10, "output_tokens": 1},
        {"input_tokens": 10, "output_tokens": 1, "cost": -0.1},
        {"input_tokens": 10, "output_tokens": 1, "cost": True},
        {"input_tokens": 10, "output_tokens": 1, "cost": "not-a-number"},
        {"input_tokens": 10, "output_tokens": 1, "cost": None},
    ),
)
def test_openrouter_route_requires_valid_billed_cost(usage: dict[str, object]) -> None:
    """A missing or invalid OpenRouter cost is an accounting failure, not a guess."""
    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key"),
        transport=_capture(
            body={"model": "typesafe/jev-1.13", "answers": {}, "usage": usage}, seen=[]
        ),
    )
    try:
        with pytest.raises(ProviderAccountingError):
            client.evaluate(state={}, questions={})
    finally:
        client.close()


@pytest.mark.parametrize(
    "body",
    (
        {
            "model": "typesafe/jev-1.13",
            "answers": {},
            "usage": {"input_tokens": 10, "cost": 0.00001},
        },
        {"answers": {}, "usage": {"input_tokens": 10, "output_tokens": 1, "cost": 0.1}},
        {
            "model": " ",
            "answers": {},
            "usage": {"input_tokens": 10, "output_tokens": 1, "cost": 0.1},
        },
    ),
)
def test_openrouter_route_requires_output_tokens_and_serving_model(
    body: dict[str, object],
) -> None:
    """Incomplete OpenRouter usage is an accounting failure, never a default."""
    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key"),
        transport=_capture(body=body, seen=[]),
    )
    try:
        with pytest.raises(ProviderAccountingError):
            client.evaluate(state={}, questions={})
    finally:
        client.close()


def test_route_defaults_to_openrouter_and_reads_its_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Jev runs on the OpenRouter key by default; one variable selects the route."""
    assert TypeSafeSettings().route == "openrouter"
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "typesafe")

    assert TypeSafeSettings().route == "typesafe"


def test_openrouter_route_requires_deployment_settings() -> None:
    """Without OpenRouter settings there is no key to use; refuse to start."""
    with pytest.raises(ConfigurationError, match="OpenRouter settings"):
        build_systemone_provider(settings=TypeSafeSettings(route="openrouter"))


def test_zdr_refuses_the_native_decisions_backup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The OpenAI backup would carry the same content outside ZDR routing."""
    monkeypatch.setenv("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY", "native-key")
    with pytest.raises(ConfigurationError, match="BACKUP must be none"):
        build_systemone_provider(
            settings=TypeSafeSettings(route="openrouter", backup="openai_decisions"),
            openrouter=OpenRouterSettings(api_key="project-key", zdr=True),
        )


def test_zdr_deployment_refuses_the_direct_typesafe_route() -> None:
    """A ZDR deployment cannot send Jev content to TypeSafe's own API.

    TypeSafe's API has no zero-data-retention control, so the direct route
    is refused rather than silently ignoring the deployment's ZDR flag.
    """
    with pytest.raises(ConfigurationError, match="ROUTE=openrouter"):
        build_systemone_provider(
            settings=TypeSafeSettings(route="typesafe", api_key="direct-key"),
            openrouter=OpenRouterSettings(api_key="openrouter-key", zdr=True),
        )
    with pytest.raises(ConfigurationError, match="ROUTE=openrouter"):
        TypeSafeSystemOneClient(
            settings=TypeSafeSettings(route="typesafe", api_key="direct-key"),
            openrouter=OpenRouterSettings(api_key="openrouter-key", zdr=True),
        )


def test_client_on_openrouter_route_never_uses_the_process_typesafe_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct construction with the route from the environment needs settings.

    With a process-wide TypeSafe key and URL present, building the exported
    client on the OpenRouter route without the deployment's OpenRouter
    settings is refused instead of calling TypeSafe with the process key.
    """
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_ROUTE", "openrouter")
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_API_KEY", "process-typesafe-key")

    with pytest.raises(ConfigurationError, match="OpenRouter settings"):
        TypeSafeSystemOneClient()

    seen: list[httpx.Request] = []
    client = TypeSafeSystemOneClient(
        openrouter=OpenRouterSettings(api_key="project-key", zdr=True),
        client=httpx.Client(transport=_capture(body=_OPENROUTER_BODY, seen=seen)),
    )
    try:
        client.evaluate(state={}, questions={})
    finally:
        client.close()

    assert str(seen[0].url) == "https://openrouter.ai/api/v1/systemone"
    assert seen[0].headers["Authorization"] == "Bearer project-key"
    assert json.loads(seen[0].content)["provider"] == {
        "zdr": True,
        "data_collection": "deny",
    }


@pytest.mark.parametrize("status", (429, 529))
def test_openrouter_rejection_is_retried_with_key_and_zdr_on_every_attempt(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """OpenRouter's 429/529 error bodies retry, then succeed, never leaving ZDR."""
    monkeypatch.setattr("rememberstack.adapters.typesafe.time.sleep", lambda _s: None)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(
                status, json={"error": {"code": status, "message": "busy"}}
            )
        return httpx.Response(200, json=_OPENROUTER_BODY)

    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key", zdr=True),
        transport=httpx.MockTransport(handler),
    )
    try:
        _answers, usage = client.evaluate(state={"text": "x"}, questions={})
    finally:
        client.close()

    assert len(seen) == 2
    for request in seen:
        assert str(request.url) == "https://openrouter.ai/api/v1/systemone"
        assert request.headers["Authorization"] == "Bearer project-key"
        assert json.loads(request.content)["provider"] == {
            "zdr": True,
            "data_collection": "deny",
        }
    assert usage.cost_usd == Decimal("0.0000731")


@pytest.mark.parametrize("status", (429, 529))
def test_exhausted_openrouter_rejections_classify_as_unavailable(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Unbilled 429/529 bodies keep the existing availability classification."""
    monkeypatch.setattr("rememberstack.adapters.typesafe.time.sleep", lambda _s: None)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            status, json={"error": {"code": status, "message": "busy"}}
        )

    client = _routed_client(
        openrouter=OpenRouterSettings(api_key="project-key", zdr=True),
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(TypeSafeUnavailableError) as raised:
            client.evaluate(state={}, questions={})
    finally:
        client.close()

    assert raised.value.usage is None
    assert len(seen) == 4
    assert all(
        json.loads(request.content)["provider"]
        == {"zdr": True, "data_collection": "deny"}
        for request in seen
    )


def test_compose_takes_the_jev_route_and_reads_zdr_only_from_dotenv() -> None:
    """Every app service gets the route, and ZDR only from ``.env``.

    ``REMEMBERSTACK_TYPESAFE_ROUTE`` is forwarded (default ``openrouter``, so
    Jev runs on the deployment's OpenRouter key and ZDR flag).
    ``REMEMBERSTACK_OPENROUTER_ZDR`` and the OpenRouter base URL are not
    listed under ``environment:``: they reach the services only from ``.env``
    through ``env_file``, so a shell export or an alternate ``--env-file``
    cannot override or clear them.
    """
    from pathlib import Path

    import yaml

    compose = (Path(__file__).resolve().parents[3] / "compose.yaml").read_text(
        encoding="utf-8"
    )
    services = yaml.safe_load(compose)["services"]
    for name in ("setup", "api", "worker-convert", "worker-llm"):
        service = services[name]
        environment = service["environment"]
        assert environment["REMEMBERSTACK_TYPESAFE_ROUTE"] == (
            "${REMEMBERSTACK_TYPESAFE_ROUTE:-openrouter}"
        )
        assert "REMEMBERSTACK_OPENROUTER_ZDR" not in environment
        assert "REMEMBERSTACK_OPENROUTER_BASE_URL" not in environment
        assert service["env_file"] == [{"path": ".env", "required": False}]


@pytest.mark.parametrize(
    "base_url",
    (
        "https://api.typesafe.ai/v1",
        "https://gateway.example/api/v1",
        "http://openrouter.ai/api/v1",
        "https://openrouter.ai:8443/api/v1",
        " https://openrouter.ai/api/v1",
        "/api/v1",
    ),
)
def test_zdr_openrouter_route_refuses_a_host_other_than_openrouter(
    base_url: str,
) -> None:
    """``provider.zdr`` binds only OpenRouter; any other host is refused.

    The refusal happens before a client exists, so no request can leave.
    """
    openrouter = OpenRouterSettings(api_key="project-key", base_url=base_url, zdr=True)
    with pytest.raises(ConfigurationError, match="openrouter.ai"):
        build_systemone_provider(
            settings=TypeSafeSettings(route="openrouter"), openrouter=openrouter
        )
    seen: list[httpx.Request] = []
    with pytest.raises(ConfigurationError, match="openrouter.ai"):
        TypeSafeSystemOneClient(
            settings=TypeSafeSettings(route="openrouter"),
            openrouter=openrouter,
            # A relative URL would resolve against this base: it must not leave.
            client=httpx.Client(
                base_url="https://gateway.example",
                transport=_capture(body=_OPENROUTER_BODY, seen=seen),
            ),
        )
    assert seen == []


def test_deployment_openrouter_settings_cannot_change_after_checks() -> None:
    """Key, endpoint and ZDR are frozen once a deployment's settings exist."""
    from pydantic import ValidationError

    settings = OpenRouterSettings(api_key="project-key", zdr=True)

    for field, value in (
        ("zdr", False),
        ("api_key", "other-project-key"),
        ("base_url", "https://api.typesafe.ai/v1"),
    ):
        with pytest.raises(ValidationError):
            setattr(settings, field, value)
    assert settings.zdr is True
    assert settings.api_key == "project-key"


@pytest.mark.parametrize(
    ("route", "release", "wire"),
    [
        ("typesafe", "jev-1.14", "jev-1.14.0"),
        ("openrouter", "jev-1.14", "typesafe/jev-1.14"),
        ("typesafe", "jev-2.0", "jev-2.0.0"),
        ("openrouter", "jev-10.3", "typesafe/jev-10.3"),
    ],
)
def test_a_pinned_release_maps_to_its_routes_wire_id(
    route: str, release: str, wire: str
) -> None:
    """D166 §6: the release name is route-independent; the client maps it."""
    client = TypeSafeSystemOneClient(
        settings=TypeSafeSettings(route=route, api_key="direct-key"),  # type: ignore[arg-type]
        openrouter=OpenRouterSettings(api_key="openrouter-key"),
    )
    try:
        assert client.wire_model_id(release) == wire
    finally:
        client.close()


@pytest.mark.parametrize(
    "release",
    [
        "jev-latest",
        "jev-1",
        "jev-1.14.0",
        "typesafe/jev-1.14",
        "jev-01.14",
        "Jev-1.14",
        "",
    ],
)
def test_an_unpinned_or_malformed_release_is_refused(release: str) -> None:
    """Only ``jev-<major>.<minor>`` can be pinned; an alias never maps."""
    from rememberstack.adapters.typesafe import jev_wire_model_id

    for route in ("typesafe", "openrouter"):
        with pytest.raises(ConfigurationError, match="jev-<major>.<minor>"):
            jev_wire_model_id(release=release, route=route)  # type: ignore[arg-type]
