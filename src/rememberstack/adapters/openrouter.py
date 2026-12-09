"""The OpenRouter model-provider adapter (D63/D70): the shipped default binding."""

from decimal import Decimal
from decimal import InvalidOperation
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import time
from typing import Annotated
from typing import Any
from typing import cast
from typing import Final
from typing import Mapping
from typing import Protocol
from typing import TypeVar

import httpx
from pydantic import Field
from pydantic import field_validator
from pydantic import model_validator
from pydantic import ValidationError
from pydantic import ValidationInfo
from pydantic_settings import BaseSettings
from pydantic_settings import NoDecode
from pydantic_settings import SettingsConfigDict

from rememberstack.adapters.generation_recorder import GenerationOutcome
from rememberstack.adapters.generation_recorder import GenerationRecord
from rememberstack.adapters.generation_recorder import GenerationRecorder
from rememberstack.adapters.provider_identity import native_provider_id
from rememberstack.adapters.provider_identity import provider_accounting_json
from rememberstack.adapters.provider_identity import provider_decimal
from rememberstack.adapters.provider_identity import provider_json_integer
from rememberstack.adapters.provider_identity import ProviderJsonFields
from rememberstack.adapters.provider_identity import UnreadableProviderNumber
from rememberstack.core.hosted_embedding_ceiling import HOSTED_EMBEDDING_MODEL
from rememberstack.core.hosted_embedding_ceiling import HOSTED_EMBEDDING_PROVIDER
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.model import GeneratedResponse
from rememberstack.model import ModelRequest
from rememberstack.model import ProviderAccountingError
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.model import ReasoningEffort
from rememberstack.model import record_embedding_usage
from rememberstack.model import StructuredResponseModel
from rememberstack.model.model_provider import EmbeddingRejectionCode
from rememberstack.model.model_provider import ProviderEmbeddingInputRejected
from rememberstack.model.provider_cost import issue_provider_call
from rememberstack.model.spend_lease import issue_read_provider_call

ResponseT = TypeVar("ResponseT", bound=StructuredResponseModel)

"""Allowed OpenRouter reasoning-effort values (global pin or per-model map)."""

_ALLOWED_REASONING_EFFORTS: Final[frozenset[str]] = frozenset(
    ("none", "minimal", "low", "medium", "high", "xhigh", "max")
)
_DEFAULT_MAX_COMPLETION_TOKENS: Final[int] = 32_000
_TRANSIENT_UPSTREAM_CODES: Final = frozenset({429, 500, 502, 503, 504, 529})
_GENERATION_USAGE_POLL_DELAYS_S: Final[tuple[float, ...]] = (0.0, 1.0, 2.0, 3.0, 5.0)
_GENERATION_USAGE_TIMEOUT_S: Final[float] = 10.0
_IN_FLIGHT_BUDGET_MAX_RETRY_AFTER_S: Final[float] = 120.0
_UPSTREAM_OVERLOAD_MAX_RETRY_AFTER_S: Final[float] = 30.0
_IN_FLIGHT_BUDGET_RETRIES: Final[int] = 3
_SAFE_FINISH_REASONS: Final[frozenset[str]] = frozenset(
    ("stop", "length", "content_filter", "tool_calls", "error", "cancelled")
)
_logger = logging.getLogger(__name__)


def _parse_provider_name_list(
    *, value: object, field_name: str, strict: bool = False
) -> object:
    """Parse comma-separated or JSON list of OpenRouter provider slugs.

    An absent value or a blank string (Compose unset optionals) becomes
    ``None``. The existing shortlists (``strict=False``) keep their historical
    tolerance: blank entries are dropped, so ``nebius,deepinfra,`` still names
    two hosts. The hard embedding allowlist (``strict=True``) must name at
    least one host and refuses a blank or non-string entry, an empty
    comma-separated entry and a JSON scalar, so a malformed allowlist can never
    collapse into "no allowlist" or silently lose a host.
    """
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        if stripped.startswith("["):
            try:
                value = json.loads(stripped)
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"{field_name} must be comma-separated names or a JSON list"
                ) from error
        elif not strict:
            value = [part.strip() for part in stripped.split(",") if part.strip()]
        else:
            try:
                json.loads(stripped)
            except json.JSONDecodeError:
                pass
            else:
                # ``null``, ``""``, ``1``, ``true``: a JSON scalar is never a
                # host list, and reading it as "unset" would drop an allowlist.
                raise ValueError(
                    f"{field_name} must be comma-separated names or a JSON list"
                )
            parts = [part.strip() for part in stripped.split(",")]
            if not all(parts):
                # ``nebius,`` or ``nebius,,deepinfra``: an empty entry is a
                # typo, and dropping it would silently narrow the list.
                raise ValueError(
                    f"{field_name} must contain only non-blank provider names"
                )
            value = parts
    if not isinstance(value, list) or not value:
        raise ValueError(f"{field_name} must be a non-empty list of strings")
    if not strict:
        legacy = [str(item).strip() for item in value if str(item).strip()]
        return legacy or None
    names: list[str] = []
    for item in cast(list[object], value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field_name} must contain only non-blank provider names")
        names.append(item.strip())
    return names


class StrictSchemaError(ValueError):
    """A response model cannot be expressed under strict structured output.

    This is a programmer error caught before any HTTP request — never a model
    or provider failure — so it gets its own type: broad except blocks around
    provider calls must not be able to misclassify it as a flaky reply.
    """


OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


class OpenRouterSettings(BaseSettings):
    """The OpenRouter binding: key and endpoint, per deployment (D61)."""

    # Frozen: one deployment's key, endpoint and ZDR policy cannot change after
    # an engine or a System One client was built and checked against them.
    model_config = SettingsConfigDict(
        env_prefix="REMEMBERSTACK_OPENROUTER_", frozen=True
    )

    api_key: str = Field(min_length=1)
    base_url: str = Field(default=OPENROUTER_BASE_URL)
    timeout_s: float = Field(default=120.0, gt=0)
    max_completion_tokens: int | None = Field(
        default=_DEFAULT_MAX_COMPLETION_TOKENS, ge=1
    )
    """Combined reasoning-and-content budget for chat completions.

    The 32k default gives reasoning models deliberate generation headroom;
    the provider account cap remains the deployment's monetary boundary.
    Explicit ``None`` omits ``max_tokens`` from the provider payload.
    """
    embedding_provider: str | None = None
    """Optional single OpenRouter embedding provider pin (``provider.only``).

    Prefer ``embedding_provider_order`` when you want a priced shortlist with
    failover (e.g. Nebius then DeepInfra then SiliconFlow). When both are set,
    the order wins. It cannot be combined with ``embedding_provider_only``.
    """
    embedding_provider_order: list[str] | None = None
    """Ordered OpenRouter embedding providers (``provider.order`` + fallbacks).

    Env: ``REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ORDER`` as a
    comma-separated list of *provider slugs* (not quantization tags): e.g.
    ``nebius,deepinfra,siliconflow``. Tags like ``siliconflow/fp8`` are
    endpoint labels; routing uses the base provider slug from the endpoints
    API. See ``design/operations/openrouter-embedding-routing.md``.
    Alone, fallback may leave this list; pair it with
    ``embedding_provider_only`` to keep fallback inside the approved hosts.
    """
    embedding_provider_only: Annotated[list[str] | None, NoDecode] = None
    """Hard OpenRouter embedding provider allowlist (``provider.only``).

    Env: ``REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY`` as a
    comma-separated list of *provider slugs*, e.g. ``nebius,deepinfra``, or a
    JSON list. Decoding is explicit (``NoDecode``): only an absent or blank
    value means unset, and a JSON scalar such as ``null`` or ``""`` is
    refused instead of silently dropping the allowlist. No
    request may reach a host outside the list. With two or more hosts,
    OpenRouter picks among them and falls back within them on failure; with
    one host, fallback is off. An ``embedding_provider_order`` paired with it
    must name the same hosts exactly once and fixes the try order. It cannot
    be combined with the single ``embedding_provider`` pin.
    """
    chat_provider_only: list[str] | None = None
    """Hard OpenRouter chat provider allowlist (``provider.only``, no escape).

    Env: ``REMEMBERSTACK_OPENROUTER_CHAT_PROVIDER_ONLY`` as a comma-separated
    list of *provider slugs*. Unlike the embedding order, there is no
    marketplace escape. Alone it disables fallback. Combine it with an order
    naming exactly the same hosts to allow fallback within this approved set.
    """
    chat_provider_order: list[str] | None = None
    """Ordered OpenRouter chat providers (``provider.order`` + fallbacks).

    Env: ``REMEMBERSTACK_OPENROUTER_CHAT_PROVIDER_ORDER`` as a comma-separated
    list of *provider slugs* (same slug rules as the embedding order). Default
    ``None`` keeps automatic routing: a hardcoded list here would break every
    other model on this shared adapter, so per-model orders (e.g. GLM) belong
    in deployment configuration, not in code. When paired with
    ``chat_provider_only``, it must name the same approved hosts exactly once.
    """
    chat_throttle_retries: int = Field(default=3, ge=0)
    """Dedicated 429 attempts per rotating chat call, separate from the ledger.

    Env: ``REMEMBERSTACK_OPENROUTER_CHAT_THROTTLE_RETRIES``. Throttles delay
    work (rotate + wait); they never consume the caller's attempt budget.
    Unconfigured routing keeps the historic in-post bound (numerically
    identical at this default), so this setting only bites once slugs exist.
    """
    chat_upstream_overload_max_retry_after_s: float = Field(default=30.0, gt=0)
    """Per-wait cap for upstream-overload backoff.

    Env: ``REMEMBERSTACK_OPENROUTER_CHAT_UPSTREAM_OVERLOAD_MAX_RETRY_AFTER_S``. An explicit
    Retry-After below the cap wins; anything larger is clamped to the cap.
    """
    zdr: bool = False
    """Restrict chat and embedding routing to zero-data-retention endpoints.

    Env: ``REMEMBERSTACK_OPENROUTER_ZDR``. When true, every chat and embedding
    request's ``provider`` object carries ``zdr: true`` and
    ``data_collection: deny``, even when no provider list is configured.
    Provider picks already exclude retaining hosts separately — this flag is
    the enforcement. It is independent of the provider lists: a fallback can
    only ever reach a ZDR endpoint. The image-description converter has its
    own ``REMEMBERSTACK_IMAGE_DESCRIPTION_ZDR`` flag.
    """
    reasoning_effort: ReasoningEffort | None = None
    reasoning_effort_map: dict[str, ReasoningEffort] | None = None
    """Optional per-model effort overrides as a JSON object env var
    (`REMEMBERSTACK_OPENROUTER_REASONING_EFFORT_MAP`, e.g.
    `{"openai/gpt-6-luna":"high"}`). A model's
    entry wins over the global `reasoning_effort` for requests to that model;
    absent entries fall back to the global pin (or the model default when the
    global pin is also unset). Values must be one of the allowed effort
    literals."""
    invalid_completion_capture_dir: Path | None = None
    """Private opt-in directory for schema-invalid or unaccounted chat responses.

    Disabled by default because a completion can repeat source material. Files
    are created mode 0600 and contain no prompt, but operators must still treat
    the directory as customer data.
    """

    @field_validator(
        "embedding_provider",
        "reasoning_effort",
        "invalid_completion_capture_dir",
        mode="before",
    )
    @classmethod
    def normalize_optional_string(cls, value: object) -> object:
        """Treat Compose's empty optional values as unset."""
        if not isinstance(value, str):
            return value
        return value.strip() or None

    @field_validator("invalid_completion_capture_dir")
    @classmethod
    def require_absolute_capture_dir(cls, value: Path | None) -> Path | None:
        """Keep debug artifacts in one explicit, predictable private location."""
        if value is not None and not value.is_absolute():
            raise ValueError("invalid_completion_capture_dir must be absolute")
        return value

    @field_validator("embedding_provider_order", mode="before")
    @classmethod
    def parse_embedding_provider_order(cls, value: object) -> object:
        """Parse comma-separated or JSON list of OpenRouter provider slugs."""
        return _parse_provider_name_list(
            value=value, field_name="embedding_provider_order"
        )

    @field_validator("embedding_provider_only", mode="before")
    @classmethod
    def parse_embedding_provider_only(cls, value: object) -> object:
        """Parse comma-separated or JSON list of OpenRouter provider slugs."""
        return _parse_provider_name_list(
            value=value, field_name="embedding_provider_only", strict=True
        )

    @field_validator("chat_provider_only", mode="before")
    @classmethod
    def parse_chat_provider_only(cls, value: object, info: ValidationInfo) -> object:
        """Parse comma-separated or JSON list of OpenRouter provider slugs."""
        return _parse_provider_name_list(
            value=value, field_name=info.field_name or "chat_provider_only"
        )

    @field_validator("chat_provider_order", mode="before")
    @classmethod
    def parse_chat_provider_order(cls, value: object, info: ValidationInfo) -> object:
        """Parse comma-separated or JSON list of OpenRouter provider slugs."""
        return _parse_provider_name_list(
            value=value, field_name=info.field_name or "chat_provider_order"
        )

    @model_validator(mode="after")
    def require_consistent_chat_routing(self) -> "OpenRouterSettings":
        """Keep an optional provider order inside the complete hard allowlist."""
        if self.chat_provider_only and self.chat_provider_order:
            only = self.chat_provider_only
            order = self.chat_provider_order
            if (
                set(only) != set(order)
                or len(only) != len(order)
                or len(set(order)) != len(order)
            ):
                raise ValueError(
                    "chat_provider_order must name chat_provider_only hosts exactly once"
                )
        return self

    @model_validator(mode="after")
    def require_consistent_embedding_routing(self) -> "OpenRouterSettings":
        """Keep embedding routing inside one unambiguous hard allowlist."""
        only = self.embedding_provider_only
        if not only:
            return self
        if self.embedding_provider:
            raise ValueError(
                "embedding_provider cannot be combined with embedding_provider_only"
            )
        order = self.embedding_provider_order
        if len(set(only)) != len(only):
            raise ValueError("embedding_provider_only must name each host once")
        if order and (set(only) != set(order) or len(only) != len(order)):
            raise ValueError(
                "embedding_provider_order must name embedding_provider_only hosts"
                " exactly once"
            )
        return self

    @field_validator("max_completion_tokens", mode="before")
    @classmethod
    def default_empty_max_completion_tokens(cls, value: object) -> object:
        """Treat an empty env value as the deliberate 32k default."""
        if isinstance(value, str) and not value.strip():
            return _DEFAULT_MAX_COMPLETION_TOKENS
        return value

    @field_validator("reasoning_effort_map", mode="before")
    @classmethod
    def parse_reasoning_effort_map(cls, value: object) -> object:
        """Parse the JSON object env form and reject unknown effort literals.

        Compose often supplies empty strings for unset optionals; treat those
        as unset. A JSON string is accepted because pydantic-settings may hand
        the raw env value through before typed decoding on some paths.
        """
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            try:
                value = json.loads(stripped)
            except json.JSONDecodeError as error:
                raise ValueError(
                    "reasoning_effort_map must be a JSON object of model-id → effort"
                ) from error
        if not isinstance(value, dict):
            raise ValueError(
                "reasoning_effort_map must be a JSON object of model-id → effort"
            )
        parsed: dict[str, str] = {}
        for model_id, effort in value.items():
            if not isinstance(model_id, str) or not model_id.strip():
                raise ValueError(
                    "reasoning_effort_map keys must be non-empty model id strings"
                )
            if not isinstance(effort, str) or effort not in _ALLOWED_REASONING_EFFORTS:
                raise ValueError(
                    f"reasoning_effort_map[{model_id!r}]={effort!r} is not an"
                    f" allowed effort"
                    f" ({', '.join(sorted(_ALLOWED_REASONING_EFFORTS))})"
                )
            parsed[model_id.strip()] = effort
        return parsed or None


class OpenRouterProviderError(ProviderCallError):
    """OpenRouter returned an error or an unusable response body."""

    def __init__(
        self,
        message: str,
        *,
        usage: ProviderCallUsage | None = None,
        provider_host: str | None = None,
        retryable_unbilled: bool = False,
        status_code: int | None = None,
    ) -> None:
        """Keep usage for the meter and the serving host for diagnosis."""
        super().__init__(message, usage=usage, status_code=status_code)
        self.provider_host = provider_host
        self.retryable_unbilled = retryable_unbilled


class OpenRouterInvalidResponseError(
    OpenRouterProviderError, ProviderInvalidResponseError
):
    """OpenRouter completed a generation without a schema-valid output."""


class _AccountedResponse(dict[str, Any]):
    """Keep the original response fields and an already verified usage result."""

    def __init__(
        self,
        *,
        body: dict[str, Any],
        usage: ProviderCallUsage | None,
        legacy_embedding_accounted: bool,
    ) -> None:
        super().__init__(body)
        self.usage = usage
        self.legacy_embedding_accounted = legacy_embedding_accounted


class OpenRouterModelProvider:
    """Structured generations and embeddings over the OpenRouter HTTP API."""

    def __init__(
        self,
        *,
        settings: OpenRouterSettings,
        recorder: GenerationRecorder | None = None,
    ) -> None:
        """Bind one HTTP client to the configured endpoint and key.

        ``recorder`` is an opt-in full-payload sink for benchmark diagnosis;
        ``None`` (the default) records nothing.
        """
        self._settings = settings
        self._recorder = recorder
        self._client = httpx.Client(
            base_url=settings.base_url,
            headers={"Authorization": f"Bearer {settings.api_key}"},
            timeout=settings.timeout_s,
        )

    def generate(
        self, *, request: ModelRequest, response_type: type[ResponseT]
    ) -> GeneratedResponse[ResponseT]:
        """One chat completion constrained to the caller's declared JSON schema."""
        started_ns = time.monotonic_ns()
        payload: dict[str, object] = {
            "model": request.model,
            "messages": [{"role": "user", "content": request.prompt}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": response_type.__name__,
                    "strict": True,
                    "schema": _strict_json_schema(response_type),
                },
            },
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if self._settings.max_completion_tokens is not None:
            payload["max_tokens"] = self._settings.max_completion_tokens
        effort = self._reasoning_effort_for(request=request)
        if effort is not None:
            payload["reasoning"] = {"effort": effort}
        provider = self._chat_provider_payload()
        if provider is not None:
            payload["provider"] = provider

        try:
            content, usage, body, provider_host = self._completion_text(
                payload=payload,
                response_type=response_type,
                started_ns=started_ns,
                request=request,
            )
        except OpenRouterInvalidResponseError as error:
            self._record_generation(
                request=request,
                response_type_name=response_type.__name__,
                raw_content=None,
                outcome="invalid",
                error=str(error),
                usage=error.usage,
                latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
                provider_host=error.provider_host,
            )
            raise
        except OpenRouterProviderError as error:
            self._record_generation(
                request=request,
                response_type_name=response_type.__name__,
                raw_content=None,
                outcome="transport_error",
                error=str(error),
                usage=error.usage,
                latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
                provider_host=error.provider_host,
            )
            raise
        except ProviderAccountingError as error:
            self._record_generation(
                request=request,
                response_type_name=response_type.__name__,
                raw_content=None,
                outcome="invalid",
                error=str(error),
                usage=None,
                latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
            )
            raise

        try:
            decoded = json.loads(content)
        except json.JSONDecodeError as err:
            decoded = None
            try:
                stripped = content.strip()
                if stripped.startswith("{") or stripped.startswith("["):
                    decoded, _ = json.JSONDecoder().raw_decode(stripped)
            except Exception:  # error-contract: raised later as an invalid completion
                decoded = None

            if decoded is None:
                self._capture_invalid_completion(
                    body=body,
                    content=content,
                    failure_kind="json_decode",
                    request=request,
                    response_type=response_type,
                    usage=usage,
                )
                self._record_generation(
                    request=request,
                    response_type_name=response_type.__name__,
                    raw_content=content,
                    outcome="invalid",
                    error=f"{response_type.__name__}: completion content is not JSON",
                    usage=usage,
                    latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
                    provider_host=provider_host,
                )
                raise OpenRouterInvalidResponseError(
                    f"{response_type.__name__}: completion content is not JSON"
                    " ("
                    f"{_invalid_completion_diagnosis(body=body, content=content, request=request, usage=usage)}"
                    ")",
                    usage=usage,
                    provider_host=provider_host,
                ) from err
        try:
            output = response_type.model_validate(decoded)
        except ValidationError as error:
            self._capture_invalid_completion(
                body=body,
                content=content,
                failure_kind="schema_validation",
                request=request,
                response_type=response_type,
                usage=usage,
            )
            self._record_generation(
                request=request,
                response_type_name=response_type.__name__,
                raw_content=content,
                outcome="invalid",
                error=(
                    f"completion body failed {response_type.__name__} validation"
                    f" ({_validation_error_names(error=error)})"
                ),
                usage=usage,
                latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
                provider_host=provider_host,
            )
            raise OpenRouterInvalidResponseError(
                f"completion body failed {response_type.__name__} validation"
                " ("
                f"{_invalid_completion_diagnosis(body=body, content=content, request=request, usage=usage)}"
                f"; {_validation_error_names(error=error)}"
                ")",
                usage=usage,
                provider_host=provider_host,
            ) from None
        self._record_generation(
            request=request,
            response_type_name=response_type.__name__,
            raw_content=content,
            outcome="succeeded",
            error=None,
            usage=usage,
            latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
            provider_host=provider_host,
        )
        return GeneratedResponse(output=output, usage=usage)

    def _record_generation(
        self,
        *,
        request: ModelRequest,
        response_type_name: str,
        raw_content: str | None,
        outcome: GenerationOutcome,
        error: str | None,
        usage: ProviderCallUsage | None,
        latency_ms: int,
        provider_host: str | None = None,
    ) -> None:
        """Report one generation to the opt-in recorder, if any is bound.

        A failing recorder must never turn a good generation into an
        exception, nor replace the provider error the ledger needs.
        ``provider_host`` names the serving host when known (rotated attempt
        or resolved response); ``None`` records no host rather than a guess.
        """
        if self._recorder is None:
            return
        try:
            self._recorder.record(
                record=GenerationRecord(
                    provider="openrouter",
                    requested_model=request.model,
                    resolved_model=(usage.model_name if usage is not None else None),
                    response_type_name=response_type_name,
                    prompt=request.prompt,
                    raw_content=raw_content,
                    outcome=outcome,
                    error=error,
                    usage=usage,
                    latency_ms=latency_ms,
                    run_tag="",
                    provider_host=provider_host,
                )
            )
        except Exception:  # error-contract: exempt optional telemetry export
            _logger.warning("OpenRouter generation record was dropped.")

    def _capture_invalid_completion(
        self,
        *,
        body: dict[str, Any],
        content: str,
        failure_kind: str,
        request: ModelRequest,
        response_type: type[ResponseT],
        usage: ProviderCallUsage,
    ) -> None:
        """Persist one raw invalid completion only when explicitly enabled."""
        capture_dir = self._settings.invalid_completion_capture_dir
        if capture_dir is None:
            return
        captured_at_ns = time.time_ns()
        digest = _content_sha256(content=content)
        artifact = {
            "captured_at_unix_ns": captured_at_ns,
            "failure_kind": failure_kind,
            "response_type": response_type.__name__,
            "requested_model": request.model,
            "resolved_model": usage.model_name,
            "finish_reason": _choice_value(body=body, key="finish_reason"),
            "native_finish_reason": _choice_value(
                body=body, key="native_finish_reason"
            ),
            "tokens_in": usage.tokens_in,
            "tokens_out": usage.tokens_out,
            "cost_usd": str(usage.cost_usd),
            "content_length": len(content),
            "content_sha256": digest,
            "content": content,
        }
        self._write_invalid_capture(
            artifact=artifact, captured_at_ns=captured_at_ns, digest=digest
        )

    def _capture_accounting_failure(
        self, *, body: dict[str, Any], error: ProviderAccountingError
    ) -> None:
        """Keep an unaccounted response privately without inventing usage or retrying."""
        if self._settings.invalid_completion_capture_dir is None:
            return
        try:
            captured_at_ns = time.time_ns()
            digest = _content_sha256(content=json.dumps(body, ensure_ascii=True))
            self._write_invalid_capture(
                artifact={
                    "captured_at_unix_ns": captured_at_ns,
                    "failure_kind": "usage_accounting",
                    "accounting_error": str(error),
                    "provider_response": body,
                },
                captured_at_ns=captured_at_ns,
                digest=digest,
            )
        except (TypeError, ValueError):
            _logger.warning(
                "could not serialize invalid OpenRouter accounting response"
            )

    def _write_invalid_capture(
        self, *, artifact: dict[str, Any], captured_at_ns: int, digest: str
    ) -> None:
        """Write one explicitly enabled private artifact without replacing its error."""
        capture_dir = self._settings.invalid_completion_capture_dir
        if capture_dir is None:
            return
        target: Path | None = None
        created = False
        try:
            capture_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = capture_dir / (
                f"{captured_at_ns}-{os.getpid()}-{digest[:12]}.json"
            )
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            created = True
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(artifact, stream, ensure_ascii=True, indent=2)
                stream.write("\n")
        except (
            OSError,
            TypeError,
            ValueError,
        ):  # error-contract: exempt optional invalid-response diagnostic capture
            if created and target is not None:
                try:
                    target.unlink(missing_ok=True)
                except (  # error-contract: exempt cleanup of the rejected diagnostic capture
                    OSError
                ):
                    pass
            _logger.warning("could not capture invalid OpenRouter completion")

    def _reasoning_effort_for(self, *, request: ModelRequest) -> ReasoningEffort | None:
        """Resolve explicit request effort before deployment-level defaults.

        An explicitly supplied ``None`` means omit the provider field. Requests
        from existing engine seats do not set the field, so they retain the
        per-model-map and global-setting behavior unchanged.
        """
        if "reasoning_effort" in request.model_fields_set:
            return request.reasoning_effort
        mapped = self._settings.reasoning_effort_map
        if mapped is not None and request.model in mapped:
            return mapped[request.model]
        return self._settings.reasoning_effort

    def _completion_text(
        self,
        *,
        payload: dict[str, object],
        response_type: type[ResponseT],
        started_ns: int,
        request: ModelRequest,
    ) -> tuple[str, ProviderCallUsage, dict[str, Any], str | None]:
        """Post, rotate past overloaded providers, and return usable completion text.

        Without configured chat slugs this is one logical call: usage accounting
        stays one-to-one and 429s draw from the dedicated throttle budget. With
        slugs, each overloaded host is retired after one attempt and the call
        advances to the next survivor; every absorbed 429 is recorded with
        ``outcome="transport_error"`` so throttles stay visible as attempts,
        never as gaps. Retrying a terminal failure remains the work ledger's
        job. Returns the serving host alongside the parsed triple; ``None``
        when the host could not be determined.
        """
        slugs = self._chat_rotation_slugs()
        if not slugs:
            body = self._post(path="/chat/completions", payload=payload)
            usage = self._completion_usage(body=body, started_ns=started_ns)
            content = _completion_content(body=body)
            if content is None:
                raise OpenRouterInvalidResponseError(
                    f"{response_type.__name__}: provider returned no completion"
                    f" content ({_completion_diagnosis(body=body)})",
                    usage=usage,
                    provider_host=self._resolve_provider_host(
                        body=body, targeted_slug=None
                    ),
                )
            return (
                content,
                usage,
                body,
                self._resolve_provider_host(body=body, targeted_slug=None),
            )
        return self._completion_text_rotating(
            payload=payload,
            response_type=response_type,
            started_ns=started_ns,
            request=request,
            slugs=slugs,
        )

    def _completion_text_rotating(
        self,
        *,
        payload: dict[str, object],
        response_type: type[ResponseT],
        started_ns: int,
        request: ModelRequest,
        slugs: tuple[str, ...],
    ) -> tuple[str, ProviderCallUsage, dict[str, Any], str | None]:
        """Advance past overloaded chat providers, retrying the last survivor.

        Distinct slugs are tried at most once each; when no survivors remain,
        the last slug is retried in place until the throttle budget runs out
        (preserving today's single-slug behavior). The terminal failure is
        never recorded here and never slept on: it raises with its host
        attached so ``generate()`` records it exactly once.
        """
        settings = self._settings
        remaining = list(slugs)
        throttle_used = 0
        budget402_used = 0
        last_error = "no chat providers configured"
        last_slug: str | None = None
        while remaining:
            slug = remaining[0]
            last_slug = slug
            rotation_payload = self._chat_provider_payload_for(slugs=tuple(remaining))
            assert rotation_payload is not None  # slugs non-empty by loop guard
            payload["provider"] = rotation_payload
            attempt_start_ns = time.monotonic_ns()
            response = self._post_once(path="/chat/completions", payload=payload)
            attempt_ms = (time.monotonic_ns() - attempt_start_ns) // 1_000_000
            if response.status_code == 402:
                retry_after = _in_flight_budget_retry_after(
                    response=response, status_code=response.status_code
                )
                if (
                    retry_after is not None
                    and budget402_used < _IN_FLIGHT_BUDGET_RETRIES
                ):
                    _logger.warning(
                        "OpenRouter in-flight budget exhausted; retrying after %.1fs",
                        retry_after,
                    )
                    time.sleep(retry_after)
                    budget402_used += 1
                    continue
                raise OpenRouterProviderError(
                    f"OpenRouter /chat/completions returned 402: {response.text[:500]}",
                    provider_host=slug,
                )
            if _retryable_upstream_error(response=response):
                last_error = (
                    f"OpenRouter /chat/completions returned {response.status_code}: "
                    f"transient capacity error: {response.text[:500]}"
                )
                if throttle_used >= settings.chat_throttle_retries:
                    raise OpenRouterProviderError(
                        last_error,
                        provider_host=slug,
                        status_code=response.status_code,
                        retryable_unbilled=unbilled_capacity_rejection(
                            response=response
                        ),
                    )
                self._record_generation(
                    request=request,
                    response_type_name=response_type.__name__,
                    raw_content=None,
                    outcome="transport_error",
                    error=last_error,
                    usage=None,
                    latency_ms=attempt_ms,
                    provider_host=slug,
                )
                wait_s = _throttle_wait_s(
                    throttle_used=throttle_used,
                    response=response,
                    cap_s=settings.chat_upstream_overload_max_retry_after_s,
                )
                if len(remaining) > 1:
                    _logger.warning(
                        "OpenRouter %s overloaded; rotating after %.1fs", slug, wait_s
                    )
                    time.sleep(wait_s)
                    remaining.pop(0)
                else:
                    _logger.warning(
                        "OpenRouter %s overloaded; retrying last survivor after %.1fs",
                        slug,
                        wait_s,
                    )
                    time.sleep(wait_s)
                throttle_used += 1
                continue
            if response.status_code >= 400:
                raise OpenRouterProviderError(
                    f"OpenRouter /chat/completions returned {response.status_code}: "
                    f"{response.text[:500]}",
                    provider_host=slug,
                    status_code=response.status_code,
                )
            body = _success_body(
                response=response, path="/chat/completions", provider_host=slug
            )
            usage = self._completion_usage(body=body, started_ns=started_ns)
            content = _completion_content(body=body)
            if content is None:
                raise OpenRouterInvalidResponseError(
                    f"{response_type.__name__}: provider returned no completion"
                    f" content ({_completion_diagnosis(body=body)})",
                    usage=usage,
                    provider_host=self._resolve_provider_host(
                        body=body, targeted_slug=slug
                    ),
                )
            return (
                content,
                usage,
                body,
                self._resolve_provider_host(body=body, targeted_slug=slug),
            )
        raise OpenRouterProviderError(last_error, provider_host=last_slug)

    def _resolve_provider_host(
        self, *, body: dict[str, Any], targeted_slug: str | None
    ) -> str | None:
        """Identify the serving host: response field, lookup, targeted slug.

        The response-body ``provider`` field wins when present. Otherwise a
        generation lookup by response id returns the authoritative
        ``provider_name`` — attempted only when a recorder is bound, so
        production calls pay no extra request. The targeted rotation slug is
        the last resort (a hint under ``allow_fallbacks``, not proof).
        """
        provider = body.get("provider")
        if isinstance(provider, str) and provider:
            return provider
        if self._recorder is not None:
            generation_id = body.get("id")
            if isinstance(generation_id, str) and generation_id:
                try:
                    metadata = self._get_generation(generation_id=generation_id)
                except (  # error-contract: exempt optional provider-name enrichment
                    OpenRouterProviderError
                ):
                    metadata = None
                if isinstance(metadata, dict):
                    name = metadata.get("provider_name")
                    if isinstance(name, str) and name:
                        return name
                    data = metadata.get("data")
                    if isinstance(data, dict):
                        name = data.get("provider_name")
                        if isinstance(name, str) and name:
                            return name
        return targeted_slug

    def _completion_usage(
        self, *, body: dict[str, Any], started_ns: int
    ) -> ProviderCallUsage:
        """Use inline accounting, or recover it by the existing generation id."""
        if isinstance(body, _AccountedResponse) and body.usage is not None:
            return body.usage
        try:
            return recover_completion_usage(
                body=body, started_ns=started_ns, fetch_generation=self._get_generation
            )
        except ProviderAccountingError as error:
            self._capture_accounting_failure(body=body, error=error)
            raise

    def _chat_provider_payload(self) -> dict[str, object] | None:
        """Build the chat provider routing from settings, or leave it alone.

        ``chat_provider_order`` names an ordered shortlist with fallbacks;
        ``chat_provider_only`` names approved hosts with no marketplace
        escape; unset keeps automatic routing (and keeps the embedding pin
        from constraining chat, as before). Every emitted dict carries
        ``data_collection: deny``; ``zdr`` adds the zero-retention restriction.
        """
        return self._chat_provider_payload_for(slugs=None)

    def _chat_provider_payload_for(
        self, *, slugs: tuple[str, ...] | None
    ) -> dict[str, object] | None:
        """Build one chat provider routing dict, optionally pruned to survivors.

        ``slugs=None`` uses the configured lists verbatim (the initial
        attempt); a tuple restricts routing to those survivors (one rotation
        step). Returns ``None`` only when nothing is configured and ZDR is off.
        """
        settings = self._settings
        order = settings.chat_provider_order
        only = settings.chat_provider_only
        if slugs is None:
            if order:
                slugs = tuple(order)
            elif only:
                slugs = tuple(only)
            else:
                slugs = ()
        if not slugs and not settings.zdr:
            return None
        payload: dict[str, object] = {"data_collection": "deny"}
        if order:
            payload["order"] = list(slugs)
            payload["allow_fallbacks"] = True
        if only:
            payload["only"] = list(slugs)
            if not order:
                payload["allow_fallbacks"] = False
        if settings.zdr:
            payload["zdr"] = True
        return payload

    def _chat_rotation_slugs(self) -> tuple[str, ...]:
        """Return the chat slugs eligible for overload rotation, in order."""
        order = self._settings.chat_provider_order
        if order:
            return tuple(order)
        only = self._settings.chat_provider_only
        return tuple(only) if only else ()

    def _embedding_provider_payload(self) -> dict[str, object] | None:
        """Build OpenRouter provider routing for embedding requests.

        ``embedding_provider_only`` is the hard allowlist: alone, OpenRouter
        picks among its hosts and falls back within them (fallback is off for
        a single host); with the same hosts as ``embedding_provider_order`` it
        tries them in that order. ``embedding_provider_order`` alone prefers
        named hosts but may fall back to any marketplace host. A single
        ``embedding_provider`` remains hard-only (no marketplace escape).
        ``zdr`` adds ``zdr: true`` and ``data_collection: deny`` to every
        request, including one with no provider list. Returns ``None`` only
        when nothing is configured and ZDR is off.
        """
        settings = self._settings
        only = settings.embedding_provider_only
        order = settings.embedding_provider_order
        payload: dict[str, object] = {}
        if only:
            if order:
                payload["order"] = list(order)
            payload["only"] = list(only)
            payload["allow_fallbacks"] = len(only) > 1
        elif order:
            payload["order"] = list(order)
            payload["allow_fallbacks"] = True
        elif settings.embedding_provider:
            payload["only"] = [settings.embedding_provider]
            payload["allow_fallbacks"] = False
        if settings.zdr:
            payload["data_collection"] = "deny"
            payload["zdr"] = True
        return payload or None

    def uses_hosted_embedding_ceiling(self, *, model: str) -> bool:
        """Match the endpoint and sole host the D162 ceiling qualifies."""
        if model != HOSTED_EMBEDDING_MODEL or self._client.build_request(
            "POST", "/embeddings"
        ).url != httpx.URL("https://openrouter.ai/api/v1/embeddings"):
            return False
        routing = self._embedding_provider_payload() or {}
        if routing.get("order") == [HOSTED_EMBEDDING_PROVIDER]:
            del routing["order"]
        return routing == {
            "only": [HOSTED_EMBEDDING_PROVIDER],
            "allow_fallbacks": False,
            "data_collection": "deny",
            "zdr": True,
        }

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        """One embeddings call for the caller's batch."""
        started_ns = time.monotonic_ns()
        payload: dict[str, object] = {
            "model": request.model,
            "input": list(request.texts),
        }
        if request.dimensions is not None:
            payload["dimensions"] = request.dimensions
        provider = self._embedding_provider_payload()
        if provider is not None:
            payload["provider"] = provider
        hosted_passage = request.hosted_passage and self.uses_hosted_embedding_ceiling(
            model=request.model
        )
        if hosted_passage:
            body = self._post(
                path="/embeddings", payload=payload, classify_embedding_input=True
            )
        else:
            body = self._post(path="/embeddings", payload=payload)
        if isinstance(body, _AccountedResponse) and body.usage is not None:
            usage = body.usage
        else:
            usage = _usage(
                body=body, latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000
            )
            # The normal decoder can still serve the vector. The lease needs
            # exact transport evidence to report its embedding operands.
            if (
                not isinstance(body, _AccountedResponse)
                or not body.legacy_embedding_accounted
            ):
                record_embedding_usage(
                    usage=usage, transport_observed=True, exact_embedding_usage=False
                )
        if hosted_passage and _has_embedding_error(body=body):
            raise _embedding_error_without_data(
                status_code=_embedding_error_status(body=body) or 200, usage=usage
            )
        try:
            ordered = sorted(body["data"], key=lambda item: item["index"])
            raw_vectors = [item["embedding"] for item in ordered]
            if hosted_passage and any(
                not isinstance(vector, list)
                or any(type(value) not in (int, float) for value in vector)
                for vector in raw_vectors
            ):
                raise OpenRouterInvalidResponseError(
                    "embedding vectors must be JSON arrays of numbers", usage=usage
                )
            vectors = tuple(tuple(vector) for vector in raw_vectors)
        except (KeyError, TypeError, ValueError) as err:
            # Malformed response body: content/shape failure so embed poison-split
            # can isolate a bad batch (not a total-outage retry of every chunk).
            raise OpenRouterInvalidResponseError(
                "unusable embeddings body", usage=usage
            ) from err
        if len(vectors) != len(request.texts):
            raise OpenRouterInvalidResponseError(
                f"embedding count {len(vectors)} != batch size {len(request.texts)}",
                usage=usage,
            )
        if hosted_passage and any(
            type(item["index"]) is not int or item["index"] != index
            for index, item in enumerate(ordered)
        ):
            raise OpenRouterInvalidResponseError(
                "embedding response must index every input exactly once", usage=usage
            )
        if any(len(vector) == 0 for vector in vectors):
            raise OpenRouterInvalidResponseError(
                "provider returned an empty embedding vector", usage=usage
            )
        if request.dimensions is not None and any(
            len(vector) != request.dimensions for vector in vectors
        ):
            raise OpenRouterInvalidResponseError(
                "provider returned an embedding dimension that differs from the request",
                usage=usage,
            )
        try:
            return EmbeddingResponse(vectors=vectors, usage=usage)
        except ValidationError as error:
            # Invalid numeric output can affect the whole provider. Keep the
            # worker's outage path so it does not split and discard chunks.
            raise OpenRouterProviderError(
                "provider returned invalid embedding vectors", usage=usage
            ) from error

    def _post(
        self,
        *,
        path: str,
        payload: dict[str, object],
        classify_embedding_input: bool = False,
    ) -> dict[str, Any]:
        """POST one JSON request; non-2xx responses become typed errors.

        A success status whose body is not a JSON object also becomes a typed
        error (see ``_success_body``); it is never retried here.

        Call shape is pinned by adapter tests: unconfigured chat routing and
        embeddings share this historic bound (numerically identical to the
        default chat throttle budget). Rotation uses ``_post_once`` plus the
        dedicated throttle budget instead.
        """
        for attempt in range(_IN_FLIGHT_BUDGET_RETRIES + 1):
            response = self._post_once(path=path, payload=payload)
            status_code = response.status_code
            body = None
            if classify_embedding_input:
                body = (
                    _success_body(response=response, path=path, provider_host=None)
                    if response.is_success
                    else None
                )
                rejection = _embedding_input_rejection(response, success_body=body)
                if rejection is not None:
                    raise ProviderEmbeddingInputRejected(
                        code=rejection, status_code=response.status_code
                    )
                if body is not None:
                    if not _has_embedding_error(body=body):
                        return body
                    status_code = _embedding_error_status(body=body) or status_code
            retry_after = (
                _in_flight_budget_retry_after(
                    response=response, status_code=status_code
                )
                if body is None or body.get("usage") is None
                else None
            )
            if retry_after is not None and attempt < _IN_FLIGHT_BUDGET_RETRIES:
                _logger.warning(
                    "OpenRouter in-flight budget exhausted; retrying after %.1fs",
                    retry_after,
                )
                time.sleep(retry_after)
                continue
            overload_wait = _upstream_overload_retry_after(
                response=response,
                attempt=attempt,
                hosted_embedding_error=body is not None,
            )
            if overload_wait is not None and attempt < _IN_FLIGHT_BUDGET_RETRIES:
                _logger.warning(
                    "OpenRouter upstream overloaded; retrying after %.1fs",
                    overload_wait,
                )
                time.sleep(overload_wait)
                continue
            if overload_wait is not None:
                raise OpenRouterProviderError(
                    f"OpenRouter {path} returned {status_code}: "
                    "transient capacity retries exhausted",
                    status_code=status_code,
                    retryable_unbilled=unbilled_capacity_rejection(response=response),
                )
            if response.status_code >= 400:
                raise OpenRouterProviderError(
                    f"OpenRouter {path} returned {response.status_code}: "
                    f"{response.text[:500]}",
                    status_code=response.status_code,
                )
            if body is not None:
                # The hosted error envelope has no vectors. Keep any reported
                # usage on the usual accounting path. An error-only reply,
                # even with a request ID, can be retried by the worker.
                if body.get("usage") is None:
                    raise _embedding_error_without_data(status_code=status_code)
                return body
            return _success_body(response=response, path=path, provider_host=None)
        raise AssertionError("bounded OpenRouter POST retry loop did not return")

    def _post_once(self, *, path: str, payload: dict[str, object]) -> httpx.Response:
        """POST once and return the raw response for the caller to classify."""
        started_ns = time.monotonic_ns()
        call = issue_provider_call(provider="openrouter", model=str(payload["model"]))
        read_call = issue_read_provider_call()
        response = self._client.post(path, json=payload)
        if call is None and read_call is None:
            return response
        try:
            body = provider_accounting_json(
                response, track_duplicates=read_call is not None and call is None
            )
        except ValueError:
            return response
        if not isinstance(body, dict):
            return response
        ambiguous_identity = isinstance(body, ProviderJsonFields) and body.ambiguous(
            "id"
        )
        if (
            not ambiguous_identity
            and not _ambiguous_unbilled_evidence(body)
            and explicit_unbilled_rejection(response=response, body=body)
        ):
            if call is not None:
                call.unbilled()
            if read_call is not None:
                read_call.unbilled()
            return response
        native_id = (
            None
            if ambiguous_identity
            else native_provider_id(body=body, response=response)
        )
        raw_usage = body.get("usage")
        if (isinstance(body, ProviderJsonFields) and body.ambiguous("usage")) or (
            isinstance(raw_usage, ProviderJsonFields)
            and raw_usage.ambiguous("cost", "prompt_tokens")
        ):
            return response
        # A read slot can use inline usage without a native ID. Supplied
        # identities and output counts must agree for aggregate attestation.
        identity_agrees = native_id is not None or (
            call is None
            and "id" not in body
            and "x-generation-id" not in response.headers
        )
        attestable = (
            identity_agrees
            and not (isinstance(body, ProviderJsonFields) and body.ambiguous("model"))
            and not (
                isinstance(raw_usage, ProviderJsonFields)
                and raw_usage.ambiguous("completion_tokens")
            )
        )
        read_embedding = read_call is not None and path == "/embeddings"
        # The incumbent embedding operands use the input-token count and cost.
        if not attestable and not read_embedding:
            return response
        if path == "/chat/completions" and response.is_success:
            if "error" in body and _retryable_upstream_error(response=response):
                # Retry policy can recognize a capacity error with incomplete
                # evidence. Only definitive evidence above closes its slot.
                return response
            accounting_body = body if native_id is None else dict(body, id=native_id)
            usage = self._completion_usage(body=accounting_body, started_ns=started_ns)
        elif isinstance(raw_usage, dict):
            latency_ms = (time.monotonic_ns() - started_ns) // 1_000_000
            try:
                usage = _usage(body=body, latency_ms=latency_ms)
            except ProviderAccountingError:  # error-contract: expected incomplete evidence; the caller classifies the response with the slot unresolved
                if read_embedding and "completion_tokens" in raw_usage:
                    embedding_usage = dict(raw_usage)
                    del embedding_usage["completion_tokens"]
                    try:
                        legacy_usage = _usage(
                            body=dict(body, usage=embedding_usage),
                            latency_ms=latency_ms,
                        )
                    except ProviderAccountingError:  # error-contract: expected if an incumbent operand is unavailable
                        return response
                    record_embedding_usage(usage=legacy_usage, transport_observed=True)
                    response.extensions["rememberstack.legacy_embedding_accounted"] = (
                        True
                    )
                return response
        else:
            return response
        if not has_wrapped_provider_charge(body) and _inline_cost_agrees(
            raw_usage, usage.cost_usd
        ):
            if call is not None and native_id is not None:
                call.record(native_id=native_id, cost_usd=usage.cost_usd)
            if read_call is not None and attestable:
                read_call.record(cost_usd=usage.cost_usd)
        if read_embedding:
            # Paid attempts count even if the response's vector is unusable
            # or a successful read falls back after a billed provider error.
            record_embedding_usage(usage=usage, transport_observed=True)
        if response.is_success and (read_embedding or path == "/chat/completions"):
            response.extensions["rememberstack.accounted_usage"] = usage
        return response

    def _get_generation(self, *, generation_id: str) -> dict[str, Any]:
        """Fetch metadata for one already-created generation without its content."""
        return read_generation_metadata(
            client=self._client,
            generation_id=generation_id,
            timeout_s=self._settings.timeout_s,
        )


_JSON_TYPE_NAMES: dict[type, str] = {
    list: "array",
    str: "string",
    int: "number",
    float: "number",
    bool: "boolean",
    type(None): "null",
}


def _has_embedding_error(*, body: dict[str, Any]) -> bool:
    """Recognize an error envelope in a success response with no vectors."""
    error = body.get("error")
    return not body.get("data") and (isinstance(error, dict) or bool(error))


def _has_unusable_embedding_number(data: object) -> bool:
    pending = [data]
    while pending:
        item = pending.pop()
        if isinstance(item, UnreadableProviderNumber) or (
            isinstance(item, float) and not math.isfinite(item)
        ):
            return True
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            pending.extend(item.values())
            if isinstance(item, ProviderJsonFields):
                for values in item.overwritten.values():
                    pending.extend(values)
    return False


def _embedding_error_status(*, body: dict[str, Any]) -> int | None:
    """Give the worker an HTTP error status when the envelope supplies one."""
    error = body.get("error")
    code = str(error.get("code")) if isinstance(error, dict) else ""
    if len(code) == 3 and code.isascii() and code.isdecimal():
        status = int(code)
        if 400 <= status < 600:
            return status
    return None


def _embedding_error_without_data(
    *, status_code: int, usage: ProviderCallUsage | None = None
) -> OpenRouterProviderError:
    return OpenRouterProviderError(
        f"OpenRouter /embeddings provider error without embedding data (status {status_code})",
        status_code=status_code,
        usage=usage,
    )


def _embedding_input_rejection(
    response: httpx.Response, *, success_body: dict[str, Any] | None
) -> EmbeddingRejectionCode | None:
    """Read explicit input error codes, including structured upstream errors.

    Explicit input codes take precedence over an outer capacity status. A size
    code in either layer takes precedence over other input rejections.
    """
    if success_body is not None and not _has_embedding_error(body=success_body):
        return None
    if success_body is None and not response.is_error:
        return None
    body = _provider_error_fields(response)
    if (
        body is None
        or not _unbilled_embedding_input_error(body)
        or has_wrapped_provider_charge(body, allow_partial_tokens=True)
    ):
        return None
    error = body.get("error")
    if not isinstance(error, ProviderJsonFields) or not _unbilled_embedding_input_error(
        error
    ):
        return None
    details = [error]
    metadata = error.get("metadata")
    if isinstance(metadata, ProviderJsonFields):
        if metadata.ambiguous("raw"):
            return None
        raw = _wrapped_provider_error(metadata)
        if isinstance(raw, ProviderJsonFields):
            if not _unbilled_embedding_input_error(raw):
                return None
            upstream = raw.get("error", raw)
            if isinstance(upstream, ProviderJsonFields):
                if not _unbilled_embedding_input_error(upstream):
                    return None
                details.append(upstream)
    rejection = None
    for detail in details:
        codes = {
            code
            for name in ("code", "type")
            if isinstance(code := detail.get(name), str)
        }
        if codes & {
            "context_length_exceeded",
            "input_length_exceeded",
            "input_too_large",
            "input_too_long",
            "max_input_tokens_exceeded",
        }:
            return "embedding.input_too_large"
        if codes & {"embedding_input_rejected", "invalid_embedding_input"} or (
            codes & {"invalid_input", "content_policy_violation"}
            and detail.get("param") == "input"
        ):
            rejection = "embedding.input_rejected"
    return rejection


def _wrapped_provider_error(metadata: dict[str, Any]) -> dict[str, Any] | None:
    raw = metadata.get("raw")
    if isinstance(raw, str):
        try:
            raw = json.loads(
                raw,
                parse_int=provider_json_integer,
                object_pairs_hook=ProviderJsonFields,
            )
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def has_wrapped_provider_charge(
    body: Mapping[str, Any], *, allow_partial_tokens: bool = False
) -> bool:
    """Treat ambiguous or billed error wrappers as evidence of possible work."""
    wrapper_names = ("error", "metadata", "raw")
    alternate_cost_fields = ("cost", "total_cost", "cost_details")
    if any(name in body for name in alternate_cost_fields):
        return True
    usage = body.get("usage")
    if isinstance(usage, dict) and "total_cost" in usage:
        # Inline usage uses `cost`. `total_cost` is authoritative on the
        # generation lookup, not as a second price in the POST receipt.
        return True
    if isinstance(body, ProviderJsonFields) and body.ambiguous(*wrapper_names):
        return True
    wrappers = [(name, body.get(name)) for name in wrapper_names]
    while wrappers:
        wrapper, fields = wrappers.pop()
        if fields is None:
            continue
        if isinstance(fields, str):
            if fields.lstrip().startswith(("{", "[")):
                try:
                    fields = json.loads(
                        fields,
                        parse_int=provider_json_integer,
                        object_pairs_hook=ProviderJsonFields,
                    )
                except ValueError:
                    return True
            elif wrapper in ("error", "raw"):
                continue
        # An unsupported wrapper shape cannot attest that an attempt was free.
        if not isinstance(fields, dict):
            return True
        if (
            (
                isinstance(fields, ProviderJsonFields)
                and fields.ambiguous(
                    "usage", "data", "choices", "answers", "error", "metadata", "raw"
                )
            )
            or any(name in fields for name in alternate_cost_fields)
            or any(
                fields.get(name) not in (None, [])
                for name in ("data", "choices", "answers")
            )
        ):
            return True
        usage = fields.get("usage")
        if usage is not None and not (
            allow_partial_tokens and _is_partial_embedding_usage(usage)
        ):
            return True
        wrappers.extend((name, fields.get(name)) for name in wrapper_names)
    return False


def _unbilled_embedding_input_error(body: ProviderJsonFields) -> bool:
    """Split only error envelopes with neither a result nor potential billing."""
    if (
        body.ambiguous(
            "usage", "data", "choices", "error", "code", "type", "param", "metadata"
        )
        or body.get("data") not in (None, [])
        or body.get("choices") not in (None, [])
    ):
        return False
    usage = body.get("usage")
    if usage is None:
        return True
    # Hosted input validation can report token counts without a price. Other
    # or malformed usage fields can indicate a response for already-paid work.
    return _is_partial_embedding_usage(usage)


def _is_partial_embedding_usage(usage: object) -> bool:
    return (
        isinstance(usage, dict)
        and not (isinstance(usage, ProviderJsonFields) and usage.duplicates)
        and all(
            name in ("prompt_tokens", "completion_tokens", "total_tokens")
            and type(value) is int
            and value >= 0
            for name, value in usage.items()
        )
    )


def _success_body(
    *, response: httpx.Response, path: str, provider_host: str | None
) -> dict[str, Any]:
    """Decode a success-status POST body as the JSON object OpenRouter promises.

    Every OpenRouter POST reply is a JSON object: a completion, an embedding
    batch or an error envelope. An empty, whitespace-only, non-JSON or
    non-object body is a broken provider reply. It becomes the ordinary typed
    ``OpenRouterProviderError`` so callers record and handle it like any other
    transport failure. Without this, a bare ``json.JSONDecodeError`` escaped
    the adapter with no endpoint or host.

    The reply came with a success status, so the provider may already have
    charged for it. The error therefore carries no usage (unknown, not zero),
    is never marked ``retryable_unbilled``, and is not retried here.

    The message holds only safe facts: endpoint, status, body size, a body
    class, and the decoder's fixed reason and character offset. It never
    includes body text, headers or credentials, because a partial body can
    contain model output derived from user content.

    The error is raised after the ``except`` block, so it has no chained
    decoder exception (neither ``__cause__`` nor ``__context__``). A
    traceback of it therefore shows no decoder message and offers no path to
    the decoder's ``doc`` attribute, which holds the raw body. This covers the
    message and the exception chain only; the response object itself still
    lives in the callers' frames.
    """
    body: object = None
    decode_failure: str | None = None
    try:
        body = response.json(
            parse_int=provider_json_integer,
            object_pairs_hook=ProviderJsonFields if path == "/embeddings" else None,
        )
    except json.JSONDecodeError as error:
        decode_failure = f"decode_error={error.msg!r}, decode_pos={error.pos}"
    except ValueError:
        decode_failure = "decode_error='invalid text encoding'"
    if decode_failure is not None:
        size = len(response.content)
        if size == 0:
            body_class = "empty"
        elif not response.content.strip():
            body_class = "whitespace_only"
        else:
            body_class = "not_json"
        raise OpenRouterProviderError(
            f"OpenRouter {path} returned {response.status_code} with an"
            f" undecodable body (body={body_class}, body_bytes={size},"
            f" {decode_failure})",
            provider_host=provider_host,
            status_code=response.status_code,
        )
    if not isinstance(body, dict):
        json_type = _JSON_TYPE_NAMES.get(type(body), "other")
        raise OpenRouterProviderError(
            f"OpenRouter {path} returned {response.status_code} with a non-object"
            f" JSON body (json_type={json_type},"
            f" body_bytes={len(response.content)})",
            provider_host=provider_host,
            status_code=response.status_code,
        )
    response_usage = response.extensions.get("rememberstack.accounted_usage")
    usage = response_usage if isinstance(response_usage, ProviderCallUsage) else None
    if isinstance(body, ProviderJsonFields) and any(
        _has_unusable_embedding_number(data)
        for data in (body.get("data"), *body.overwritten.get("data", []))
    ):
        raise OpenRouterProviderError(
            "provider returned an unreadable embedding response",
            usage=usage,
            provider_host=provider_host,
            status_code=response.status_code,
        )
    legacy_embedding_accounted = (
        response.extensions.get("rememberstack.legacy_embedding_accounted") is True
    )
    return (
        _AccountedResponse(
            body=body,
            usage=usage,
            legacy_embedding_accounted=legacy_embedding_accounted,
        )
        if usage is not None or legacy_embedding_accounted
        else body
    )


def _in_flight_budget_retry_after(
    *, response: httpx.Response, status_code: int
) -> float | None:
    """Return one bounded wait only for OpenRouter's transient credit reservation."""
    if status_code != 402:
        return None
    body = _provider_error_fields(response)
    if (
        body is None
        or body.ambiguous("usage", "choices", "data")
        or body.get("usage") is not None
        or "choices" in body
        or body.get("data") not in (None, [])
        or _ambiguous_unbilled_evidence(body)
        or has_wrapped_provider_charge(body)
    ):
        return None
    error = body.get("error")
    metadata = error.get("metadata") if isinstance(error, dict) else None
    if not isinstance(metadata, dict) or metadata.get("reason") != (
        "in_flight_budget_exhausted"
    ):
        return None
    retry_after: object = response.headers.get("Retry-After")
    provider_headers = metadata.get("headers")
    if retry_after is None and isinstance(provider_headers, dict):
        retry_after = provider_headers.get("Retry-After")
    try:
        parsed = (
            float(retry_after) if isinstance(retry_after, (int, float, str)) else None
        )
    except (TypeError, ValueError):
        parsed = None
    if parsed is None or parsed < 0:
        return _IN_FLIGHT_BUDGET_MAX_RETRY_AFTER_S
    return min(parsed, _IN_FLIGHT_BUDGET_MAX_RETRY_AFTER_S)


def _response_retry_after_s(*, response: httpx.Response) -> float | None:
    """Parse an explicit Retry-After from headers or provider metadata."""
    retry_after: object = response.headers.get("Retry-After")
    try:
        body = response.json(parse_int=provider_json_integer)
        metadata = body["error"]["metadata"]
    except (KeyError, TypeError, ValueError):
        metadata = None
    if isinstance(metadata, dict):
        if retry_after is None:
            retry_after = metadata.get("retry_after") or metadata.get("Retry-After")
        provider_headers = metadata.get("headers")
        if retry_after is None and isinstance(provider_headers, dict):
            retry_after = provider_headers.get("Retry-After")
    try:
        parsed = (
            float(retry_after) if isinstance(retry_after, (int, float, str)) else None
        )
    except (TypeError, ValueError):
        return None
    return parsed


def _provider_error_fields(response: httpx.Response) -> ProviderJsonFields | None:
    try:
        body = response.json(
            parse_int=provider_json_integer, object_pairs_hook=ProviderJsonFields
        )
    except ValueError:
        return None
    return body if isinstance(body, ProviderJsonFields) else None


def unbilled_capacity_rejection(*, response: httpx.Response) -> bool:
    """Identify an explicit unbilled rejection, never infer it from a timeout."""
    body = _provider_error_fields(response)
    return (
        body is not None
        and not has_wrapped_provider_charge(body)
        and _is_unbilled_capacity_response(response=response, body=body)
    )


def _is_unbilled_capacity_response(
    *, response: httpx.Response, body: ProviderJsonFields
) -> bool:
    if (
        _ambiguous_unbilled_evidence(body)
        or "usage" in body
        or "choices" in body
        or body.get("data") not in (None, [])
    ):
        return False
    error = body.get("error")
    if not isinstance(error, dict):
        return False
    code = error.get("code")
    if str(code).isdecimal() and 400 <= int(str(code)) < 500 and str(code) != "429":
        return False
    if (
        (
            response.status_code == 200
            or response.status_code in _TRANSIENT_UPSTREAM_CODES
        )
        and (
            code is None
            or str(code) in {str(value) for value in _TRANSIENT_UPSTREAM_CODES}
        )
        and (
            "flex processing is temporarily unavailable"
            in str(error.get("message", "")).lower()
            or (
                isinstance(error.get("metadata"), dict)
                and error["metadata"].get("error_type") == "provider_unavailable"
            )
        )
    ):
        # OpenRouter can allocate an id for an unbilled failed attempt. Its
        # documented billing policy excludes failed model-token attempts;
        # preserve choices/usage as a strict boundary against replaying output.
        return True
    return "id" not in body and response.status_code in (429, 503)


def _ambiguous_unbilled_evidence(body: dict[str, Any]) -> bool:
    if not isinstance(body, ProviderJsonFields):
        return False
    if body.ambiguous("error"):
        return True
    error = body.get("error")
    if not isinstance(error, ProviderJsonFields):
        return False
    if error.ambiguous("code", "metadata"):
        return True
    metadata = error.get("metadata")
    return isinstance(metadata, ProviderJsonFields) and metadata.ambiguous(
        "reason", "limit_source", "error_type"
    )


def explicit_unbilled_rejection(
    *, response: httpx.Response, body: dict[str, Any]
) -> bool:
    """A status alone cannot establish that an issued request incurred no cost."""
    if any(key in body for key in ("usage", "choices", "data", "answers")):
        return False
    if has_wrapped_provider_charge(body):
        return False
    if ("id" in body or response.headers.get_list("x-generation-id")) and (
        native_provider_id(body=body, response=response) is None
    ):
        return False
    error = body.get("error")
    if not isinstance(error, dict):
        return False
    metadata = error.get("metadata")
    if not isinstance(metadata, dict):
        return False
    code = str(error.get("code"))
    if response.status_code != 200:
        status = str(response.status_code)
        if "code" in error and code != status:
            return False
        code = status
    if code == "402" and metadata.get("reason") == "in_flight_budget_exhausted":
        return True
    if (
        code == "429"
        and metadata.get("limit_source") == "openrouter_free_tier_per_minute"
        and "id" not in body
        and not response.headers.get_list("x-generation-id")
    ):
        # The gateway identifies its own limiter before provider routing.
        return True
    return (
        code in {str(value) for value in _TRANSIENT_UPSTREAM_CODES}
        and metadata.get("error_type") == "provider_unavailable"
    )


def _retryable_upstream_error(
    *, response: httpx.Response, hosted_embedding_error: bool = False
) -> bool:
    """Recognize capacity errors, including unbilled HTTP-200 error envelopes.

    Never regenerate a completion carrying choices or usage. Authentication,
    validation and ordinary successful-but-malformed responses are not capacity
    retries. This applies equally to Flex and standard providers.
    """
    transient_codes = _TRANSIENT_UPSTREAM_CODES
    body = _provider_error_fields(response)
    if body is not None:
        if has_wrapped_provider_charge(body):
            return False
        if _is_unbilled_capacity_response(response=response, body=body):
            return True
    # A request ID, empty vectors, or null usage can accompany an error-only
    # hosted embedding response.
    hosted_error_only = hosted_embedding_error and response.status_code == 200
    if body is not None and (
        body.ambiguous("usage", "choices", "data")
        or "choices" in body
        or body.get("data") not in (None, [])
        or ("usage" in body and (not hosted_error_only or body["usage"] is not None))
        or ("id" in body and not hosted_error_only)
    ):
        return False
    error = body.get("error") if body is not None else None
    if isinstance(error, dict):
        code = str(error.get("code", ""))
        if code.isdecimal() and 400 <= int(code) < 500 and code != "429":
            return False
    if response.status_code in transient_codes:
        return True
    if response.status_code != 200 or not isinstance(error, dict):
        return False
    code = str(error.get("code", ""))
    if code.isdecimal():
        return int(code) in transient_codes
    message = str(error.get("message", "")).lower()
    return any(
        phrase in message
        for phrase in (
            "temporarily unavailable",
            "try again",
            "overloaded",
            "rate limit",
        )
    )


def _upstream_overload_retry_after(
    *, response: httpx.Response, attempt: int, hosted_embedding_error: bool = False
) -> float | None:
    """Return one bounded wait for an upstream capacity error.

    An explicit Retry-After (header or provider metadata) wins, capped
    at the bound; otherwise a small linear backoff keeps a hot shared pool
    from being hammered while the worker's own attempt budget still applies.
    """
    if not _retryable_upstream_error(
        response=response, hosted_embedding_error=hosted_embedding_error
    ):
        return None
    parsed = _response_retry_after_s(response=response)
    if parsed is None or parsed < 0:
        parsed = min(2.0 * (attempt + 1), _UPSTREAM_OVERLOAD_MAX_RETRY_AFTER_S)
    return min(parsed, _UPSTREAM_OVERLOAD_MAX_RETRY_AFTER_S)


def _throttle_wait_s(
    *, throttle_used: int, response: httpx.Response, cap_s: float
) -> float:
    """Return one bounded, jittered wait for an upstream-overload throttle.

    An explicit non-negative Retry-After wins, clamped to ``cap_s``; otherwise
    exponential backoff with full jitter keeps retries from marching in lockstep
    into the same hot pool.
    """
    parsed = _response_retry_after_s(response=response)
    if parsed is not None and parsed >= 0:
        return min(parsed, cap_s)
    return min(cap_s, random.uniform(0.0, 2.0**throttle_used))


def _strict_json_schema(response_type: type[StructuredResponseModel]) -> dict[str, Any]:
    """Adapt Pydantic defaults to the strict schema subset used by OpenAI routes."""
    schema = response_type.model_json_schema()
    _require_all_object_properties(schema)
    return schema


def _require_all_object_properties(node: object) -> None:
    """Make every declared property required and remove unsupported defaults."""
    if isinstance(node, list):
        for item in node:
            _require_all_object_properties(item)
        return
    if not isinstance(node, dict):
        return

    node.pop("default", None)
    if (
        "$ref" in node
        and set(node).issubset({"$ref", "description", "title"})
        and len(node) > 1
    ):
        # Azure strict output rejects metadata siblings on $ref. A one-branch
        # anyOf preserves the referenced type and the field-specific guidance.
        node["anyOf"] = [{"$ref": node.pop("$ref")}]
    properties = node.get("properties")
    if isinstance(properties, dict):
        node["required"] = list(properties)
        node["additionalProperties"] = False
    elif node.get("type") == "object":
        # A free-form object cannot be expressed under strict mode: compliant
        # providers require every object closed (Azure rejects the request with
        # HTTP 400), and closing an object with no properties would forbid all
        # content. Encode arbitrary payloads as a JSON string field instead.
        raise StrictSchemaError(
            "strict schema contains an open object (no properties); free-form"
            " objects are unrepresentable under strict structured output"
        )
    for value in node.values():
        _require_all_object_properties(value)


def _completion_content(*, body: dict[str, Any]) -> str | None:
    """Return usable completion text, or None when the provider sent none.

    Blank-but-present content counts as none: an empty string is not a partial
    answer, it is the provider declining to answer.
    """
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(content, str) or not content.strip():
        return None
    return content


def _completion_diagnosis(*, body: dict[str, Any]) -> str:
    """Summarise why a completion was unusable, using provider metadata only.

    The previous error said only "unusable completion body", which could not
    distinguish truncation from a refusal from an empty response, so a recurring
    production failure had no diagnosable cause.

    This is deliberately metadata-only. Model output can restate customer
    material, and these strings reach `processing_state.last_error` and the logs,
    so no completion text, prompt, provider error message, or credential is ever
    included -- only flags, lengths, and enumerated reasons.
    """
    parts: list[str] = []
    try:
        choice = body["choices"][0]
    except (KeyError, IndexError, TypeError):
        return "choices=absent"
    if not isinstance(choice, dict):
        return "choices[0]=malformed"
    finish = choice.get("finish_reason")
    native = choice.get("native_finish_reason")
    parts.append(f"finish_reason={finish!r}")
    if native != finish:
        parts.append(f"native_finish_reason={native!r}")
    message = choice.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if content is None:
            parts.append("content=null")
        else:
            parts.append(f"content=blank(len={len(str(content))})")
        parts.append(f"reasoning_present={bool(message.get('reasoning'))}")
        parts.append(f"refusal_present={bool(message.get('refusal'))}")
    # Only the shape of a provider error: its message can echo the prompt.
    error = body.get("error")
    if isinstance(error, dict):
        parts.append(f"error_code={error.get('code')!r}")
    elif error:
        parts.append("error_present=True")
    parts.append(f"model={body.get('model')!r}")
    return ", ".join(parts)


def _content_fingerprint(*, content: str) -> str:
    """Identify non-JSON content without reproducing it.

    A length and digest let an operator tell "the same refusal every time" from
    "different prose each time" and correlate occurrences across runs, while
    keeping possibly-customer-derived model output out of errors and logs.
    """
    digest = _content_sha256(content=content)[:12]
    return f"len={len(content)}, sha256_12={digest}"


def _content_sha256(*, content: str) -> str:
    """Hash any provider string, including an unpaired Unicode surrogate."""
    return hashlib.sha256(content.encode("utf-8", errors="surrogatepass")).hexdigest()


def _choice_value(*, body: dict[str, Any], key: str) -> object:
    """Read one non-content completion-choice field for safe diagnostics."""
    try:
        choice = body["choices"][0]
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(choice, dict):
        return None
    return choice.get(key)


def _validation_error_names(*, error: ValidationError, limit: int = 5) -> str:
    """Name the failing fields of a rejected completion without its text.

    Only each error's location path and enumerated type appear: the offending
    input values and the raw content stay out because model output can restate
    source material and these strings reach run records and logs. At most
    ``limit`` entries are listed so one pathological answer cannot flood a log.
    """
    parts: list[str] = []
    for entry in error.errors()[:limit]:
        raw_loc = entry.get("loc", ())
        loc = ".".join(str(step) for step in raw_loc) if raw_loc else "<root>"
        parts.append(f"{loc}.{entry.get('type', 'unknown')}")
    remaining = error.error_count() - len(parts)
    if remaining > 0:
        parts.append(f"+{remaining} more")
    return f"validation_errors=[{', '.join(parts)}]"


def _invalid_completion_diagnosis(
    *,
    body: dict[str, Any],
    content: str,
    request: ModelRequest,
    usage: ProviderCallUsage,
) -> str:
    """Describe malformed content without copying source-derived text to logs."""
    return ", ".join(
        (
            _content_fingerprint(content=content),
            f"finish_reason={_safe_finish_reason(body=body, key='finish_reason')!r}",
            "native_finish_reason="
            f"{_safe_finish_reason(body=body, key='native_finish_reason')!r}",
            f"completion_tokens={usage.tokens_out}",
            f"requested_model={request.model!r}",
        )
    )


def _safe_finish_reason(*, body: dict[str, Any], key: str) -> str | None:
    """Return a known finish reason without logging arbitrary provider text."""
    value = _choice_value(body=body, key=key)
    if value is None:
        return None
    if isinstance(value, str) and value in _SAFE_FINISH_REASONS:
        return value
    return "unexpected"


class GenerationMetadataFetcher(Protocol):
    """Lookup OpenRouter generation metadata without creating a new generation."""

    def __call__(self, *, generation_id: str) -> dict[str, Any]:
        """Return the ``/generation`` JSON body for one existing generation id."""
        ...


def recover_completion_usage(
    *,
    body: dict[str, Any],
    started_ns: int,
    fetch_generation: GenerationMetadataFetcher,
) -> ProviderCallUsage:
    """Use inline accounting, or recover it by the existing generation id.

    OpenRouter documents inline usage on every non-streaming response, but
    also exposes the same accounting asynchronously by generation id. The
    metadata fallback never creates another paid generation. It remains
    fail-closed when the response has no id or metadata stays unavailable.
    """
    try:
        return _usage(
            body=body,
            latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
            require_output_tokens=True,
        )
    except ProviderAccountingError as inline_error:
        inline_reason = str(inline_error)
        generation_id = body.get("id")
        if not isinstance(generation_id, str) or not generation_id.strip():
            raise _completion_accounting_error(
                body=body,
                inline_reason=inline_reason,
                metadata_attempts=0,
                metadata_error=inline_error,
            ) from inline_error
        last_error: Exception = inline_error

    for delay_s in _GENERATION_USAGE_POLL_DELAYS_S:
        if delay_s:
            time.sleep(delay_s)
        try:
            metadata = fetch_generation(generation_id=generation_id)
            return _generation_usage(
                body=metadata,
                fallback_model=body.get("model"),
                generation_id=generation_id,
                latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
            )
        except (  # error-contract: raised later when the usage retry budget is exhausted
            httpx.HTTPError,
            OpenRouterProviderError,
            ProviderAccountingError,
        ) as error:
            last_error = error
    raise _completion_accounting_error(
        body=body,
        inline_reason=inline_reason,
        metadata_attempts=len(_GENERATION_USAGE_POLL_DELAYS_S),
        metadata_error=last_error,
    ) from last_error


def _completion_accounting_error(
    *,
    body: dict[str, Any],
    inline_reason: str,
    metadata_attempts: int,
    metadata_error: Exception,
) -> ProviderAccountingError:
    """Retain bounded reconciliation identifiers without copying provider content."""
    raw_id = body.get("id")
    generation_id = (
        raw_id
        if isinstance(raw_id, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", raw_id)
        else None
    )
    known_reasons = {
        "OpenRouter response carries no usage accounting": "missing_usage",
        "OpenRouter response carries no resolved model identity": "missing_model",
        "OpenRouter response carries incomplete completion usage accounting": "missing_output_tokens",
        "OpenRouter response carries invalid usage accounting": "invalid_usage",
    }
    status = (
        metadata_error.status_code
        if isinstance(metadata_error, OpenRouterProviderError)
        else None
    )
    raw_error = body.get("error")
    raw_code = raw_error.get("code") if isinstance(raw_error, dict) else None
    error_code = (
        raw_code
        if isinstance(raw_code, int)
        and not isinstance(raw_code, bool)
        and 100 <= raw_code <= 599
        else None
    )
    return ProviderAccountingError(
        "OpenRouter response carries unusable usage accounting and generation"
        " metadata did not recover it"
        f" (generation_id={generation_id!r}; inline_reason={known_reasons.get(inline_reason, 'other')};"
        f" metadata_attempts={metadata_attempts}; metadata_status={status};"
        f" response_error_code={error_code}; has_choices={'choices' in body};"
        f" has_usage={'usage' in body})"
    )


def read_generation_metadata(
    *, client: httpx.Client, generation_id: str, timeout_s: float
) -> dict[str, Any]:
    """Fetch metadata for one already-created generation without its content."""
    response = client.get(
        "/generation",
        params={"id": generation_id},
        timeout=min(timeout_s, _GENERATION_USAGE_TIMEOUT_S),
    )
    if response.status_code >= 400:
        raise OpenRouterProviderError(
            f"OpenRouter /generation returned {response.status_code}",
            status_code=response.status_code,
        )
    try:
        body = provider_accounting_json(response)
    except ValueError as error:
        raise OpenRouterProviderError(
            "OpenRouter /generation returned non-JSON metadata"
        ) from error
    if not isinstance(body, dict):
        raise OpenRouterProviderError(
            "OpenRouter /generation returned malformed metadata"
        )
    return body


def _usage(
    *, body: dict[str, Any], latency_ms: int, require_output_tokens: bool = False
) -> ProviderCallUsage:
    """Validate accounting; chat requires output tokens while embeddings do not."""
    raw = body.get("usage")
    if not isinstance(raw, dict):
        raise ProviderAccountingError("OpenRouter response carries no usage accounting")
    model_name = body.get("model")
    if not isinstance(model_name, str) or not model_name.strip():
        raise ProviderAccountingError(
            "OpenRouter response carries no resolved model identity"
        )
    if require_output_tokens and "completion_tokens" not in raw:
        raise ProviderAccountingError(
            "OpenRouter response carries incomplete completion usage accounting"
        )
    try:
        return ProviderCallUsage(
            model_name=model_name,
            tokens_in=_provider_token_count(raw["prompt_tokens"]),
            tokens_out=_provider_token_count(raw.get("completion_tokens", 0)),
            cost_usd=provider_decimal(str(raw["cost"])),
            latency_ms=latency_ms,
        )
    except (InvalidOperation, KeyError, TypeError, ValueError) as err:
        raise ProviderAccountingError(
            "OpenRouter response carries invalid usage accounting"
        ) from err


def _provider_token_count(raw: Any) -> Any:
    if not isinstance(raw, Decimal):
        return raw
    # Validate scale and size before handing an exact Decimal to the integer
    # validator, which can expand a provider-controlled exponent.
    if not raw.is_finite() or raw.adjusted() > 18 or raw != raw.to_integral_value():
        raise ValueError("invalid exact provider token count")
    return 0 if raw.is_zero() else int(raw)


def _inline_cost_agrees(raw_usage: object, resolved_cost: Decimal) -> bool:
    if raw_usage is None:
        return True
    if not isinstance(raw_usage, dict):
        return False
    inline_price = raw_usage.get("cost")
    if inline_price is None:
        return True
    try:
        inline_cost = provider_decimal(str(inline_price))
    except InvalidOperation:
        return False
    return inline_cost.is_finite() and inline_cost == resolved_cost


def _generation_usage(
    *, body: dict[str, Any], fallback_model: object, generation_id: str, latency_ms: int
) -> ProviderCallUsage:
    """Normalize OpenRouter generation metadata into the ordinary usage proof."""
    data = body.get("data")
    if not isinstance(data, dict):
        raise ProviderAccountingError(
            "OpenRouter generation metadata carries no usage accounting"
        )
    if data.get("id") != generation_id:
        raise ProviderAccountingError(
            "OpenRouter generation metadata does not match the requested generation"
        )
    model_name = data.get("model") or fallback_model
    return _usage(
        body={
            "model": model_name,
            "usage": {
                "prompt_tokens": data.get("tokens_prompt"),
                "completion_tokens": data.get("tokens_completion"),
                "cost": data.get("total_cost"),
            },
        },
        latency_ms=latency_ms,
        require_output_tokens=True,
    )
