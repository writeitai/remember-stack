"""D61/D126 substrate adapter for TypeSafe AI System One models."""

from decimal import Decimal
from decimal import InvalidOperation
import re
import time
from typing import Any
from typing import Literal
from typing import Mapping

import httpx
from pydantic import AliasChoices
from pydantic import Field
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

from rememberstack.adapters.openrouter import explicit_unbilled_rejection
from rememberstack.adapters.openrouter import has_wrapped_provider_charge
from rememberstack.adapters.openrouter import OpenRouterSettings
from rememberstack.adapters.provider_identity import native_provider_id
from rememberstack.adapters.provider_identity import provider_accounting_json
from rememberstack.adapters.provider_identity import provider_decimal
from rememberstack.adapters.provider_identity import provider_json_integer
from rememberstack.adapters.provider_identity import ProviderJsonFields
from rememberstack.model import ProviderAccountingError
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.model.provider_cost import issue_provider_call
from rememberstack.model.provider_cost import IssuedProviderCall
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from rememberstack.ports.systemone import SystemOnePort


class ConfigurationError(ValueError):
    """Raised when required TypeSafe configuration is missing or invalid."""


class TypeSafeProviderError(ProviderCallError):
    """A TypeSafe AI provider call failed."""


class TypeSafeUnavailableError(TypeSafeProviderError):
    """A connection or explicit rate/overload rejection exhausted bounded retries."""


class TypeSafeSettings(BaseSettings):
    """TypeSafe AI System One provider settings."""

    model_config = SettingsConfigDict(
        env_prefix="REMEMBERSTACK_TYPESAFE_", extra="ignore"
    )

    api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "REMEMBERSTACK_TYPESAFE_API_KEY",
            "TYPESAFE_AI_API_KEY",
            "typesafe_ai_api_key",
            "api_key",
        ),
    )
    model: str = "jev-latest"
    base_url: str = "https://api.typesafe.ai/v1"
    timeout_s: float = 30.0
    fallback_to_prompt: bool = False
    backup: Literal["none", "openai_decisions"] = "none"
    route: Literal["typesafe", "openrouter"] = "openrouter"
    """Who serves System One. Env: ``REMEMBERSTACK_TYPESAFE_ROUTE``.

    ``openrouter`` (default) calls OpenRouter's TypeSafe-compatible
    ``/systemone`` endpoint with the deployment's OpenRouter settings: its
    key, base URL and ZDR flag. ``api_key`` and ``base_url`` here are then
    ignored, so a host serving several deployments bills each one to its own
    OpenRouter key. Cost comes from OpenRouter's reported ``usage.cost``.
    ``typesafe`` calls TypeSafe's own API with ``api_key`` and ``base_url``.
    """


_JEV_RELEASE = re.compile(r"jev-(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def jev_wire_model_id(*, release: str, route: Literal["typesafe", "openrouter"]) -> str:
    """Map a pinned Jev release to the wire model id of one System One route.

    ``jev-X.Y`` is ``jev-X.Y.0`` on TypeSafe's own API and ``typesafe/jev-X.Y``
    on OpenRouter. Anything not of the form ``jev-<major>.<minor>``, a floating
    alias such as ``jev-latest`` included, cannot be pinned and is refused.
    """
    if _JEV_RELEASE.fullmatch(release) is None:
        raise ConfigurationError(
            f"Jev release {release!r} is not of the form jev-<major>.<minor>;"
            " set REMEMBERSTACK_IDENTITY_JEV_RELEASE to a pinned release"
        )
    return f"{release}.0" if route == "typesafe" else f"typesafe/{release}"


#: Hosts that serve OpenRouter's API. ``provider.zdr`` only has authority
#: there; any other host (TypeSafe's own API, a proxy) is not bound by it.
_OPENROUTER_HOSTS: frozenset[str] = frozenset({"openrouter.ai"})


def systemone_url(*, base_url: str) -> httpx.URL:
    """Return the ``/systemone`` request URL exactly as it will be posted."""
    return httpx.URL(f"{base_url.rstrip('/')}/systemone")


def require_openrouter_origin(*, base_url: str) -> None:
    """Under ZDR, System One may only be sent to OpenRouter itself over HTTPS.

    The base URL is OpenRouter's API root, e.g. ``https://openrouter.ai/api/v1``;
    its origin must be ``https://openrouter.ai``. The check runs on the final
    request URL as HTTPX parses it, so a URL HTTPX would treat as relative
    (and resolve against an injected client's base URL) is refused.
    """
    try:
        url = systemone_url(base_url=base_url)
    except httpx.InvalidURL:
        url = None
    if (
        url is None
        or base_url != base_url.strip()
        or not url.is_absolute_url
        or url.scheme != "https"
        or url.host not in _OPENROUTER_HOSTS
        or url.port not in (None, 443)
    ):
        raise ConfigurationError(
            "REMEMBERSTACK_OPENROUTER_ZDR=true with REMEMBERSTACK_TYPESAFE_ROUTE="
            "openrouter needs REMEMBERSTACK_OPENROUTER_BASE_URL on"
            " https://openrouter.ai: provider.zdr has no authority over another host"
        )


class TypeSafeSystemOneClient(SystemOnePort):
    """TypeSafe AI System One client implementing SystemOnePort (D61/D126)."""

    def __init__(
        self,
        settings: TypeSafeSettings | None = None,
        *,
        client: httpx.Client | None = None,
        openrouter: OpenRouterSettings | None = None,
    ) -> None:
        """Initialize the client, failing fast on missing or unsafe configuration.

        On the ``openrouter`` route the deployment's ``openrouter`` settings
        are required and are the only source of the key, base URL and ZDR
        flag; the TypeSafe key and URL are never used, so no construction
        path can fall back to a process-wide TypeSafe key. Under ZDR every
        request carries OpenRouter's zero-data-retention routing preferences.
        On the ``typesafe`` route a deployment that asks for ZDR is refused:
        TypeSafe's own API has no such control.
        """
        resolved = settings or TypeSafeSettings()
        zdr = False
        if resolved.route == "openrouter":
            if openrouter is None:
                raise ConfigurationError(
                    "REMEMBERSTACK_TYPESAFE_ROUTE=openrouter needs the deployment's"
                    " OpenRouter settings"
                )
            resolved = resolved.model_copy(
                update={"api_key": openrouter.api_key, "base_url": openrouter.base_url}
            )
            zdr = openrouter.zdr
            if zdr:
                require_openrouter_origin(base_url=openrouter.base_url)
        elif openrouter is not None and openrouter.zdr:
            raise ConfigurationError(
                "REMEMBERSTACK_OPENROUTER_ZDR=true needs"
                " REMEMBERSTACK_TYPESAFE_ROUTE=openrouter for Jev: TypeSafe's own"
                " API cannot be held to zero data retention"
            )
        self._settings = resolved
        if not self._settings.api_key or not self._settings.api_key.strip():
            raise ConfigurationError(
                "REMEMBERSTACK_OPENROUTER_API_KEY is required for System One via"
                " OpenRouter"
                if self._settings.route == "openrouter"
                else "REMEMBERSTACK_TYPESAFE_API_KEY is required for TypeSafe AI"
                " System One client"
            )
        self._zdr = zdr
        self._url = systemone_url(base_url=self._settings.base_url)
        self._client = client or httpx.Client(timeout=self._settings.timeout_s)

    def wire_model_id(self, release: str) -> str:
        """The wire model id of a pinned Jev release on this client's route."""
        return jev_wire_model_id(release=release, route=self._settings.route)

    def evaluate(
        self,
        *,
        model: str | None = None,
        state: Mapping[str, Any],
        questions: Mapping[str, Any],
        timeout_s: float | None = None,
    ) -> tuple[Mapping[str, Any], ProviderCallUsage]:
        """Evaluate state against typed questions, returning answers and usage."""
        target_model = model or self._settings.model
        url = self._url
        headers = {
            "Authorization": f"Bearer {self._settings.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, object] = {
            "model": target_model,
            "state": dict(state),
            "questions": dict(questions),
        }
        if self._zdr:
            # Jev is TypeSafe-only on OpenRouter; zdr selects its ZDR endpoint.
            payload["provider"] = {"zdr": True, "data_collection": "deny"}
        reported_cost = self._settings.route == "openrouter"
        timeout = timeout_s if timeout_s is not None else self._settings.timeout_s
        retry_delays = (0.5, 1.0, 2.0)
        last_error: Exception | None = None
        backup_eligible = True

        for attempt, delay in enumerate((0.0, *retry_delays)):
            if delay > 0.0:
                time.sleep(delay)
            started_at = time.monotonic()
            call = issue_provider_call(
                provider="openrouter" if reported_cost else "typesafe",
                model=target_model,
                unit=None if reported_cost else "input_token",
            )
            try:
                response = self._client.post(
                    url, headers=headers, json=payload, timeout=timeout
                )
            except (httpx.TimeoutException, httpx.NetworkError) as error:
                connection_failure = isinstance(
                    error, (httpx.ConnectError, httpx.ConnectTimeout)
                )
                backup_eligible = backup_eligible and connection_failure
                last_error = error
                if attempt < len(retry_delays):
                    continue
                error_type = (
                    TypeSafeUnavailableError
                    if backup_eligible
                    else TypeSafeProviderError
                )
                raise error_type(
                    f"TypeSafe request failed after {len(retry_delays)} retries: {error}"
                ) from error

            transient_status = response.status_code in (429, 500, 502, 503, 504, 529)
            retry_body: object = None
            if transient_status:
                try:
                    retry_body = response.json(
                        parse_int=provider_json_integer,
                        object_pairs_hook=ProviderJsonFields,
                    )
                except ValueError:
                    pass
            accounting_body: object = retry_body
            unbilled = False
            if call is not None:
                try:
                    accounting_body = provider_accounting_json(response)
                except ValueError:
                    accounting_body = None
                if (
                    reported_cost
                    and isinstance(accounting_body, dict)
                    and explicit_unbilled_rejection(
                        response=response, body=accounting_body
                    )
                ):
                    call.unbilled()
                    unbilled = True
            if transient_status:
                # Ambiguous cost cannot resolve the slot, but any completion
                # fields still prevent retrying a potentially billed request.
                if isinstance(retry_body, dict) and (
                    any(key in retry_body for key in ("answers", "usage"))
                    or (reported_cost and has_wrapped_provider_charge(retry_body))
                ):
                    failure = TypeSafeProviderError(
                        "TypeSafe error response carried completion accounting",
                        status_code=response.status_code,
                    )
                    try:
                        failure.usage = _typesafe_usage(
                            body=accounting_body,
                            target_model=target_model,
                            elapsed_s=time.monotonic() - started_at,
                            reported_cost=reported_cost,
                        )
                        _record_cost(
                            call=call,
                            response=response,
                            body=accounting_body,
                            usage=failure.usage,
                            reported_cost=reported_cost,
                            failed=not unbilled,
                        )
                    except (
                        ProviderAccountingError,
                        ProviderCostEvidenceRejected,
                    ) as error:
                        if call is None:
                            raise
                        raise failure from error
                    raise failure
                unavailable = response.status_code in (429, 529) and isinstance(
                    retry_body, dict
                )
                backup_eligible = backup_eligible and unavailable
                error_type = (
                    TypeSafeUnavailableError
                    if backup_eligible
                    else TypeSafeProviderError
                )
                last_error = error_type(
                    f"TypeSafe returned {response.status_code}: {response.text}",
                    status_code=response.status_code,
                )
                if attempt < len(retry_delays):
                    continue
                raise last_error

            if response.status_code >= 400:
                failure = TypeSafeProviderError(
                    f"TypeSafe returned {response.status_code}: {response.text}",
                    status_code=response.status_code,
                )
                if (
                    call is not None
                    and isinstance(accounting_body, dict)
                    and (
                        "usage" in accounting_body
                        or (
                            reported_cost
                            and has_wrapped_provider_charge(accounting_body)
                        )
                    )
                ):
                    try:
                        failure.usage = _typesafe_usage(
                            body=accounting_body,
                            target_model=target_model,
                            elapsed_s=time.monotonic() - started_at,
                            reported_cost=reported_cost,
                        )
                        _record_cost(
                            call=call,
                            response=response,
                            body=accounting_body,
                            usage=failure.usage,
                            reported_cost=reported_cost,
                            failed=not unbilled,
                        )
                    except (
                        ProviderAccountingError,
                        ProviderCostEvidenceRejected,
                    ) as error:
                        raise failure from error
                raise failure

            elapsed_s = time.monotonic() - started_at
            try:
                data = response.json(parse_int=provider_json_integer)
                accounting = accounting_body if call else data
            except Exception as error:
                raise ProviderAccountingError(
                    f"TypeSafe returned malformed JSON: {error}"
                ) from error

            call_usage = _typesafe_usage(
                body=accounting,
                target_model=target_model,
                elapsed_s=elapsed_s,
                reported_cost=reported_cost,
            )
            _record_cost(
                call=call,
                response=response,
                body=data,
                usage=call_usage,
                reported_cost=reported_cost,
            )

            answers = data.get("answers")
            if not isinstance(answers, dict):
                raise ProviderInvalidResponseError(
                    "TypeSafe response missing 'answers'", usage=call_usage
                )

            return answers, call_usage

        if last_error is not None:
            raise last_error
        raise TypeSafeProviderError("TypeSafe request failed")

    def close(self) -> None:
        """Release the owned transport at process shutdown."""
        self._client.close()


def _record_cost(
    *,
    call: IssuedProviderCall | None,
    response: httpx.Response,
    body: object,
    usage: ProviderCallUsage,
    reported_cost: bool,
    failed: bool = False,
) -> None:
    """Resolve a managed slot from the response's native identity and cost.

    A failed response whose slot cannot be resolved, because it carries usage
    but no native identity or a charge inside an error wrapper, raises
    ``ProviderAccountingError``: the call may have been billed, so it must not
    be repeated as an outage.
    """
    if call is None or not isinstance(body, Mapping):
        return
    if reported_cost and has_wrapped_provider_charge(body):
        if failed:
            raise ProviderAccountingError(
                "OpenRouter error response carried a wrapped provider charge"
            )
        return
    identity = native_provider_id(
        body=body,
        response=response,
        header_name="x-generation-id" if reported_cost else "x-request-id",
    )
    if identity is None and failed:
        raise ProviderAccountingError(
            "TypeSafe error response carried usage but no native request id"
        )
    if identity is not None:
        call.record(
            native_id=identity,
            cost_usd=usage.cost_usd,
            billable_units=None if reported_cost else usage.tokens_in,
            serving_model=body.get("model")
            if isinstance(body.get("model"), str)
            else None,
        )


def _typesafe_usage(
    *, body: object, target_model: str, elapsed_s: float, reported_cost: bool
) -> ProviderCallUsage:
    """Preserve known accounting before parsing answers or considering fallback.

    TypeSafe's own API is priced locally ($0.042 per million input tokens).
    Through OpenRouter (``reported_cost``) the billed ``usage.cost`` is
    required, as for OpenRouter chat, and so are ``output_tokens`` and the
    serving ``model``, which is recorded verbatim (OpenRouter already names
    it canonically, e.g. ``typesafe/jev-1.13-20260917``). The direct route
    keeps its historical ``typesafe/<model>`` form.
    """
    if not isinstance(body, Mapping) or not isinstance(body.get("usage"), Mapping):
        raise ProviderAccountingError("TypeSafe response carries no token usage")
    usage = body["usage"]
    if reported_cost and (
        "output_tokens" not in usage
        or not isinstance(body.get("model"), str)
        or not str(body.get("model")).strip()
    ):
        # OpenRouter's schema requires both; a default would under-record
        # output tokens or attribute the call to the configured alias.
        raise ProviderAccountingError(
            "OpenRouter System One response lacks output tokens or the serving model"
        )
    incoming = usage.get("input_tokens")
    outgoing = usage.get("output_tokens", 0)
    if (
        type(incoming) is not int
        or type(outgoing) is not int
        or incoming < 0
        or outgoing < 0
    ):
        raise ProviderAccountingError("TypeSafe response carries no valid token usage")
    if reported_cost:
        # OpenRouter returns the canonical serving model; record it verbatim.
        model_name = str(body["model"])
        cost_usd = _reported_cost(raw=usage.get("cost"))
    else:
        model_name = f"typesafe/{body.get('model') or target_model}"
        cost_usd = Decimal(incoming) * Decimal("0.000000042")
    return ProviderCallUsage(
        model_name=model_name,
        tokens_in=incoming,
        tokens_out=outgoing,
        cost_usd=cost_usd,
        latency_ms=int(elapsed_s * 1000),
    )


def _reported_cost(*, raw: object) -> Decimal:
    """Parse OpenRouter's billed ``usage.cost``; absence is an accounting gap."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str, Decimal)):
        raise ProviderAccountingError("OpenRouter System One response carries no cost")
    try:
        cost = provider_decimal(str(raw))
    except InvalidOperation as error:
        raise ProviderAccountingError(
            "OpenRouter System One response carries an invalid cost"
        ) from error
    if not cost.is_finite() or cost < 0:
        raise ProviderAccountingError(
            "OpenRouter System One response carries an invalid cost"
        )
    return cost
