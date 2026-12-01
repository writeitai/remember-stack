"""The one structured tool error envelope every MCP host reports failures with.

A failed ``tools/call`` is a result with ``isError: true`` and one JSON text
block::

    {"error": {"code": "rate_limited", "status_code": 429, "detail": "…",
               "retryable": true, "agent_action": "…", "retry_after": 3}}

- ``code`` — a stable machine-readable code: the engine's own code when it
  sent one (``relation_not_allowed``, ``rate_limited``, …), else one of the
  codes below.
- ``status_code`` — the engine's HTTP status; ``0`` when no answer arrived;
  ``null`` when there was no HTTP exchange (the host refused the call itself,
  or an in-process engine answered).
- ``detail`` — what went wrong, for the agent to read.
- ``retryable`` / ``agent_action`` — whether a retry can help, and what to do.
- ``reason_code``, ``request_id``, ``retry_after`` — only when known.

Every tool family — writes, assured operations, SQL query tools — and every
host uses this one shape.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import replace
import json
from math import isfinite
from typing import Final

from pydantic import ValidationError

from remember.mcp_tools._definitions import ARCHIVE_TOOL_NAMES
from remember.mcp_tools._definitions import INGEST_TOOL_NAME
from remember.query_sandbox.errors import SandboxRejection

#: Open-query codes for which the same call can succeed later.
_RETRYABLE_QUERY_CODES: Final = frozenset(
    {
        "quota_exceeded",
        "concurrency_exceeded",
        "saved_query_revalidation_pending",
        "statement_timeout",
        "lock_timeout",
        "pg_unavailable",
        "p1_unavailable",
        "graph_unavailable",
        "corpus_body_unavailable",
        "generation_unavailable",
    }
)
_SPEND_CODES: Final = frozenset(
    {
        "spend_safety",
        "reservation_refused",
        "spend_cap",
        "budget_exceeded",
        "spend_reservation_refused",
    }
)
#: ``code:reason`` detail prefixes a deployment may send instead of a code.
_PREFIX_CODES: Final = _SPEND_CODES | {
    "dispatch_refused",
    "dispatch_parked",
    "body_too_large",
    "empty_body",
}


@dataclass(frozen=True, slots=True)
class ToolError:
    """One structured MCP tool error (see the module docstring)."""

    code: str
    detail: str
    status_code: int | None
    retryable: bool
    agent_action: str
    reason_code: str | None = None
    request_id: str | None = None
    retry_after: float | None = None

    def as_dict(self) -> dict[str, object]:
        """The JSON envelope ``{"error": {…}}``, unset optionals omitted."""
        error: dict[str, object] = {
            "code": self.code,
            "status_code": self.status_code,
            "detail": self.detail,
            "retryable": self.retryable,
            "agent_action": self.agent_action,
        }
        if self.reason_code is not None:
            error["reason_code"] = self.reason_code
        if self.request_id is not None:
            error["request_id"] = self.request_id
        if (
            self.retry_after is not None
            and isfinite(self.retry_after)
            and self.retry_after >= 0
        ):
            error["retry_after"] = self.retry_after
        return {"error": error}


class ToolArgumentError(Exception):
    """Client-side argument or body resolution failed before a backend call."""

    def __init__(self, *, error: ToolError) -> None:
        super().__init__(error.detail)
        self.error = error


def error_result(error: ToolError) -> dict[str, object]:
    """The MCP ``tools/call`` error result carrying ``error``."""
    return {
        "content": [
            {"type": "text", "text": json.dumps(error.as_dict(), sort_keys=True)}
        ],
        "isError": True,
    }


def invalid_arguments(*, detail: str) -> ToolError:
    """The ``invalid_arguments`` refusal of a call the host did not send."""
    return ToolError(
        code="invalid_arguments",
        detail=detail,
        status_code=None,
        retryable=False,
        agent_action="Fix the tool arguments and retry.",
    )


def layer_unavailable(*, layer: str, detail: str) -> ToolError:
    """D143: the call needs a processing layer the deployment does not serve."""
    return ToolError(
        code="layer_unavailable",
        detail=detail,
        status_code=409,
        retryable=False,
        agent_action=(
            f"This deployment does not process the {layer} layer. Use the tools"
            " tools/list offers, such as claims_and_sources_context."
        ),
    )


def write_outcome_unknown(status_code: int | None) -> bool:
    """Whether a failed write may have reached commit."""
    return status_code == 0 or (status_code is not None and 500 <= status_code < 600)


def map_error(
    error: BaseException,
    *,
    tool_name: str | None = None,
    arguments: Mapping[str, object] | None = None,
) -> ToolError:
    """Map a failure and give write-specific guidance when the tool is known."""
    mapped = _map_error(error)
    action = write_outcome_action(
        mapped.status_code, code=mapped.code, tool_name=tool_name, arguments=arguments
    )
    return replace(mapped, agent_action=action) if action is not None else mapped


def write_outcome_action(
    status_code: int | None,
    *,
    code: str,
    tool_name: str | None,
    arguments: Mapping[str, object] | None = None,
) -> str | None:
    """Give write-specific guidance after a transport or server failure."""
    # In-process ingest can fail while cleaning up the original after commit.
    if (
        tool_name == INGEST_TOOL_NAME
        and status_code is None
        and code == "internal_error"
    ):
        return _unknown_ingest_action(arguments or {})
    if not write_outcome_unknown(status_code):
        return None
    if tool_name == INGEST_TOOL_NAME:
        return _unknown_ingest_action(arguments or {})
    if tool_name in ARCHIVE_TOOL_NAMES:
        return (
            "Tell the user the archive state change has an unknown outcome."
            " Do not resend. Another caller may have changed the archive state."
            " Read archived_at for the doc_id in the document inventory"
            " (GET /documents?include_archived=true) if available. Otherwise,"
            " call search_documents with that doc_id in doc_ids and include_archived=true."
            " Report the current state if found. If there is no match, report"
            " that the current archive state is unknown."
        )
    return None


def _unknown_ingest_action(arguments: Mapping[str, object]) -> str:
    """Apply the D165 replay rules to the original tool arguments in order."""
    action = "Tell the user the ingest outcome is unknown. Do not resend automatically."
    if arguments.get("allow_forgotten") is True:
        return (
            action + " The request used allow_forgotten=true. Ask the user to decide"
            " again whether to re-add the document."
        )
    # Tool arguments do not prove that the document survived. The agent must
    # apply this condition before the guidance specific to each body mode.
    action += (
        " If you cannot establish that the same doc_id has been retained since"
        " the first attempt, ask the user to decide again."
    )
    path = arguments.get("path")
    version_key = arguments.get("version_key")
    if isinstance(path, str) and path:
        path_label = json.dumps(path, ensure_ascii=False)
        key_label = (
            f" and version_key {json.dumps(version_key, ensure_ascii=False)}"
            if isinstance(version_key, str) and version_key
            else ""
        )
        return (
            action + f" The file at {path_label} may have changed."
            f" Report the path{key_label} to the user. Do not resend."
        )
    if (
        isinstance(version_key, str)
        and version_key
        and (
            isinstance(arguments.get("text"), str)
            or isinstance(arguments.get("content_base64"), str)
        )
    ):
        return (
            action + " If this version_key was reserved for this write and the same"
            " doc_id is retained, resending exactly the same call cannot create a"
            " second version for that key. Tell the user that a replay re-resolves"
            " tag selectors at registration and re-applies tags, names and effective"
            " periods. It can assign a different tag or undo an intervening change."
            " Ask the user to decide, or decide only if you can serialize every"
            " write to the document until earlier attempts can no longer commit"
            " and keep tag bindings stable through registration. A version_key_conflict"
            " for that reserved key means an attempt committed as version_id."
            " Read the current version separately."
        )
    return (
        action + " Do not add a version_key to a retry. Version history shows commits"
        " so far. An earlier attempt may still commit. Ask the user to decide whether to resend."
    )


def _map_error(error: BaseException) -> ToolError:
    """Map any failure of a tool call into the envelope.

    - An HTTP-style error (``status_code`` and ``detail`` attributes, such as
      ``MemoryApiError``) keeps the engine's status and, when it sent one,
      its code; ``429`` becomes ``rate_limited`` / ``concurrency_limited``
      with ``retry_after``.
    - ``SandboxRejection`` keeps its open-query code.
    - ``ValidationError`` — the backend answered in an unexpected shape.
    - ``ValueError`` — a typed client-side contract failure.
    - ``ConnectionError`` / ``TimeoutError`` — retryable ``transport_error``.
    - Anything else — non-retryable ``internal_error`` with a generic
      detail (no internals); callers log the traceback.

    Duck-typed on the attributes so an in-process port adapter can raise an
    ordinary exception that maps the same way.
    """
    status_code = getattr(error, "status_code", None)
    detail = getattr(error, "detail", None)
    if isinstance(status_code, int) and detail is not None:
        explicit = getattr(error, "code", None)
        if explicit == "layer_unavailable":
            # D143: the same envelope the in-process server returns.
            return layer_unavailable(
                layer=str(getattr(error, "layer", "") or ""), detail=str(detail)
            )
        retry_after = getattr(error, "retry_after", None)
        mapped = _map_http_error(
            status_code=status_code,
            detail=str(detail),
            explicit_code=explicit if isinstance(explicit, str) and explicit else None,
            retry_after=float(retry_after)
            if isinstance(retry_after, int | float)
            else None,
        )
        request_id = getattr(error, "request_id", None)
        return replace(
            mapped, request_id=request_id if isinstance(request_id, str) else None
        )
    if isinstance(error, SandboxRejection):
        code = error.code.value
        retryable = code in _RETRYABLE_QUERY_CODES
        return ToolError(
            code=code,
            detail=error.message,
            status_code=None,
            retryable=retryable,
            agent_action=(
                "Retry later with back-off."
                if retryable
                else "Read the detail and fix the query or its arguments."
            ),
        )
    if isinstance(error, ValidationError):
        return ToolError(
            code="local_backend_error",
            detail="Local backend returned an invalid result.",
            status_code=None,
            retryable=False,
            agent_action=(
                "Report a composition/contract defect; do not retry the same call."
            ),
        )
    if isinstance(error, UnicodeEncodeError):
        return ToolError(
            code="encoding_error",
            detail=f"Body is not encodable as UTF-8: {error}",
            status_code=None,
            retryable=False,
            agent_action=(
                "Remove lone surrogates / invalid code points, or send"
                " content_base64 for binary."
            ),
        )
    if isinstance(error, ValueError):
        return invalid_arguments(detail=str(error) or "Invalid arguments.")
    if isinstance(error, (ConnectionError, TimeoutError)):
        return _transport_error(detail=str(error) or error.__class__.__name__)
    return ToolError(
        code="internal_error",
        # Never the exception text: it may carry internals. Callers log it.
        detail="Unexpected internal failure; the server logged the details.",
        status_code=None,
        retryable=False,
        agent_action=(
            "Unexpected internal failure. Do not busy-retry; report the error"
            " (and any request_id) to an operator or as a product defect."
        ),
    )


def _transport_error(*, detail: str) -> ToolError:
    return ToolError(
        code="transport_error",
        detail=detail,
        status_code=0,
        retryable=True,
        agent_action="Retry with back-off; check the deployment URL and network.",
    )


def _map_http_error(
    *,
    status_code: int,
    detail: str,
    explicit_code: str | None,
    retry_after: float | None,
) -> ToolError:
    """Map an engine (or cloud) HTTP failure to the envelope."""
    code, reason_code = _split_detail_code(detail=detail)
    if explicit_code is not None:
        code = explicit_code
    if status_code == 0:
        return _transport_error(
            detail=detail or "Transport failure talking to the deployment."
        )
    if code in _SPEND_CODES or detail.startswith("spend_safety"):
        return ToolError(
            code="spend_safety",
            detail=detail or "Spend or reservation safety refused this work.",
            status_code=status_code,
            retryable=False,
            agent_action=(
                "Surface the spend/reservation refusal to the user/operator; do"
                " not busy-retry. Adjust budgets or wait for a new reservation."
            ),
            reason_code=reason_code,
        )
    if status_code == 429:
        return ToolError(
            code=code
            if code in ("rate_limited", "concurrency_limited")
            else "rate_limited",
            detail=detail or "Too many requests.",
            status_code=429,
            retryable=True,
            agent_action=(
                "Wait retry_after seconds (if given), then retry; do not retry"
                " sooner. Lower the request rate or run fewer calls at once."
            ),
            retry_after=retry_after,
        )
    if code == "body_too_large" or status_code == 413:
        return ToolError(
            code="body_too_large",
            detail=detail or "Ingest body exceeds the deployment size limit.",
            status_code=status_code,
            retryable=False,
            agent_action="Split or shorten the document; do not retry the same payload.",
            reason_code=reason_code,
        )
    if code == "empty_body":
        return ToolError(
            code="empty_body",
            detail=detail or "Ingest body is empty.",
            status_code=status_code,
            retryable=False,
            agent_action="Provide non-empty path / text / content_base64 content.",
            reason_code=reason_code,
        )
    if code == "dispatch_refused":
        return ToolError(
            code="dispatch_refused",
            detail=detail,
            status_code=status_code,
            retryable=False,
            agent_action=(
                "Surface the reason to the user/operator; do not busy-retry."
                " Typical causes: spend cap, missing policy, halt."
            ),
            reason_code=reason_code,
        )
    if code == "dispatch_parked":
        return ToolError(
            code="dispatch_parked",
            detail=detail,
            status_code=status_code,
            retryable=False,
            agent_action=(
                "Stop automated retries and notify a human; park is policy, not"
                " a transient blip."
            ),
            reason_code=reason_code,
        )
    if status_code == 401:
        return ToolError(
            code="unauthorized",
            detail=detail or "Unauthorized.",
            status_code=401,
            retryable=False,
            agent_action=(
                "The key is missing, expired or revoked: run `remember login`"
                " or replace REMEMBER_API_KEY."
            ),
        )
    if status_code == 403:
        return ToolError(
            code="insufficient_permission",
            detail=detail or "Forbidden.",
            status_code=403,
            retryable=False,
            agent_action=(
                "The key may not do this here: use a key with the needed"
                " permission for this deployment."
            ),
        )
    retryable = status_code >= 500 or code in _RETRYABLE_QUERY_CODES
    if explicit_code is None:
        code = "engine_unavailable" if status_code >= 500 else "engine_client_error"
    return ToolError(
        code=code,
        detail=detail or f"Engine answered HTTP {status_code}.",
        status_code=status_code,
        retryable=retryable,
        agent_action=(
            "Retry with back-off (3–5 attempts, 2s→30s). If still failing,"
            " report an operator outage."
            if retryable
            else "Read the detail; fix the call. Do not retry it unchanged."
        ),
        reason_code=reason_code,
    )


def _split_detail_code(*, detail: str) -> tuple[str, str | None]:
    """Split a ``code:reason`` detail sent in place of a code."""
    head, separator, tail = detail.partition(":")
    if separator and head in _PREFIX_CODES:
        return head, tail or None
    return detail, None
