"""Explicit availability fallback for the System One substrate boundary."""

import logging
from typing import Any
from typing import Mapping

from pydantic import ValidationError

from rememberstack.adapters.openai_decisions import OpenAIDecisionsClient
from rememberstack.adapters.openai_decisions import OpenAIDecisionsSettings
from rememberstack.adapters.openrouter import OpenRouterSettings
from rememberstack.adapters.typesafe import ConfigurationError
from rememberstack.adapters.typesafe import require_openrouter_origin
from rememberstack.adapters.typesafe import TypeSafeSettings
from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
from rememberstack.adapters.typesafe import TypeSafeUnavailableError
from rememberstack.model import ProviderCallUsage
from rememberstack.ports.systemone import SystemOnePort

_logger = logging.getLogger(__name__)


class AvailabilityFallbackSystemOne:
    """Use one approved backup only after a classified primary rejection."""

    def __init__(
        self, *, primary: SystemOnePort, backup: SystemOnePort, backup_model: str
    ) -> None:
        """Keep provider selection explicit rather than forwarding a Jev model ID."""
        self._primary = primary
        self._backup = backup
        self._backup_model = backup_model

    def evaluate(
        self,
        *,
        model: str | None = None,
        state: Mapping[str, Any],
        questions: Mapping[str, Any],
        timeout_s: float | None = None,
    ) -> tuple[Mapping[str, Any], ProviderCallUsage]:
        """Do not treat uncertainty, invalid outputs or accounting gaps as outages."""
        try:
            return self._primary.evaluate(
                model=model, state=state, questions=questions, timeout_s=timeout_s
            )
        except TypeSafeUnavailableError as error:
            if error.usage is not None:
                raise
            _logger.warning(
                "systemone_backup_used primary=typesafe backup=openai_decisions"
            )
        return self._backup.evaluate(
            model=self._backup_model,
            state=state,
            questions=questions,
            timeout_s=timeout_s,
        )


def validate_systemone_routing(
    *,
    settings: TypeSafeSettings,
    openrouter: OpenRouterSettings | None,
    backup_settings: OpenAIDecisionsSettings | None = None,
) -> OpenAIDecisionsSettings | None:
    """Check retention and return the validated native backup settings if enabled.

    Pure and cheap, so a profile can call it when it is built, before any
    task arrives. ``openrouter`` is the deployment's provider settings.

    - ``route="openrouter"`` needs the deployment's OpenRouter settings.
    - A ZDR deployment (``openrouter.zdr``) must use ``route="openrouter"``:
      TypeSafe's own API has no zero-data-retention control, so the direct
      route would send customer content outside it.
    - Under ZDR the native OpenAI Decisions backup is refused: it would send
      the same content to OpenAI outside OpenRouter's ZDR routing.
    - Under ZDR on the ``openrouter`` route, the base URL must be OpenRouter
      itself over HTTPS: ``provider.zdr`` has no authority over another host.
    """
    zdr = openrouter is not None and openrouter.zdr
    if settings.route == "openrouter" and openrouter is None:
        raise ConfigurationError(
            "REMEMBERSTACK_TYPESAFE_ROUTE=openrouter needs the deployment's"
            " OpenRouter settings"
        )
    if zdr and settings.route != "openrouter":
        raise ConfigurationError(
            "REMEMBERSTACK_OPENROUTER_ZDR=true needs"
            " REMEMBERSTACK_TYPESAFE_ROUTE=openrouter for Jev: TypeSafe's own API"
            " cannot be held to zero data retention"
        )
    if zdr and settings.route == "openrouter" and openrouter is not None:
        require_openrouter_origin(base_url=openrouter.base_url)
    if zdr and settings.backup != "none":
        raise ConfigurationError(
            "REMEMBERSTACK_TYPESAFE_BACKUP must be none when"
            " REMEMBERSTACK_OPENROUTER_ZDR=true"
        )
    if settings.backup == "none":
        return None
    problems = None
    if backup_settings is None:
        try:
            backup_settings = OpenAIDecisionsSettings()
        except ValidationError as error:
            problems = ", ".join(
                issue["msg"] for issue in error.errors(include_input=False)
            )
    if backup_settings is None:
        raise ConfigurationError(
            f"Invalid OpenAI Decisions backup settings ({problems})"
        )
    if (
        backup_settings.api_key is None
        or not backup_settings.api_key.get_secret_value().strip()
    ):
        raise ConfigurationError("REMEMBERSTACK_OPENAI_DECISIONS_API_KEY is required")
    return backup_settings


def build_systemone_provider(
    *,
    settings: TypeSafeSettings,
    openrouter: OpenRouterSettings | None = None,
    backup_settings: OpenAIDecisionsSettings | None = None,
) -> SystemOnePort:
    """Keep Jev primary, and fail configuration early when an opted-in key is absent.

    ``openrouter`` is the deployment's provider settings. With
    ``route="openrouter"`` they supply the key, base URL and ZDR flag, so each
    deployment pays with its own key. :func:`validate_systemone_routing`
    refuses every combination that could bypass zero data retention.
    """
    native_settings = validate_systemone_routing(
        settings=settings, openrouter=openrouter, backup_settings=backup_settings
    )
    if native_settings is None:
        return TypeSafeSystemOneClient(settings=settings, openrouter=openrouter)
    backup = OpenAIDecisionsClient(settings=native_settings)
    try:
        primary = TypeSafeSystemOneClient(settings=settings, openrouter=openrouter)
    except Exception:
        backup.close()
        raise
    return AvailabilityFallbackSystemOne(
        primary=primary, backup=backup, backup_model=native_settings.model
    )
