"""Typed failures of the remember client.

Every failure a memory or account call can produce is a :class:`MemoryApiError`
(or a subclass), so one ``except`` covers them all; the subclasses exist for the
cases a caller branches on.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING
from urllib.parse import quote
from urllib.parse import unquote
from uuid import UUID

if TYPE_CHECKING:
    from remember.models import PipelineReadinessReport


_JSON_ESCAPE = re.compile(r'\\(?:u([0-9A-Fa-f]{4})|(["\\/bfnrt]))')
_SURROGATE_PAIR = re.compile("([\ud800-\udbff])([\udc00-\udfff])")
_JSON_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


def _json_unescaped(text: str) -> str:
    """Decode JSON string escapes leniently, leaving anything else as it is."""
    decoded = _JSON_ESCAPE.sub(
        lambda escape: (
            chr(int(escape[1], 16)) if escape[1] else _JSON_SIMPLE_ESCAPES[escape[2]]
        ),
        text,
    )
    # Join escaped UTF-16 surrogate pairs into their code point, as JavaScript
    # strings do; a lone surrogate stays as it is.
    return _SURROGATE_PAIR.sub(
        lambda pair: chr(
            0x10000 + ((ord(pair[1]) - 0xD800) << 10) + (ord(pair[2]) - 0xDC00)
        ),
        decoded,
    )


def _decoded_views(text: str) -> set[str]:
    """The text as written and after up to two rounds of URL or JSON decoding."""
    views = {text}
    for _ in range(2):
        views |= {
            decoded
            for view in views
            for decoded in (unquote(view, errors="replace"), _json_unescaped(view))
        }
    return views


def redact_diagnostic(text: str, *, secrets: tuple[str, ...] = ()) -> str:
    """Remove credentials from diagnostic text, including echoed auth values.

    Known spellings of a credential are replaced where they appear. If the
    credential can still be recovered by URL or JSON decoding (an encoding no
    spelling covers), the whole text is withheld.
    """
    candidates = {value for value in secrets if value}
    for value in tuple(candidates):
        scheme, _, token = value.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            candidates.add(token.strip())
    patterns: list[tuple[str, int]] = []
    for value in candidates:
        # RFC 3986 percent-encoding and JavaScript's encodeURIComponent.
        for encoded in (quote(value, safe=""), quote(value, safe="!*'()")):
            # Fold the hex digits in percent escapes, keeping the key case-sensitive.
            percent_pattern = re.sub(
                r"%[0-9A-F]{2}", lambda escape: f"(?i:{escape[0]})", re.escape(encoded)
            )
            patterns.append((percent_pattern, len(encoded)))
        escaped = [json.dumps(value, ensure_ascii=only)[1:-1] for only in (False, True)]
        # JSON may also escape "/" as "\/".
        escaped += [spelling.replace("/", "\\/") for spelling in escaped]
        for spelling in (value, *escaped):
            patterns.append((re.escape(spelling), len(spelling)))
    if patterns:
        # Prefer the full bearer value and longer escaped spellings at each position.
        patterns.sort(key=lambda spelling: spelling[1], reverse=True)
        text = re.sub("|".join(pattern for pattern, _ in patterns), "[redacted]", text)
        views = _decoded_views(text)
        if any(value in view for value in candidates for view in views):
            return "[redacted]"
    return re.sub(r"(https?://)[^/\s@]+@", r"\1[redacted]@", text)


class MemoryApiError(RuntimeError):
    """The memory API returned an error response or the network failed.

    ``status_code`` is ``0`` when no HTTP response was received. ``code`` is the
    machine-readable error code when the server sent one.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        status_code: int = 0,
        detail: str | None = None,
        code: str | None = None,
        response: object | None = None,
        retryable: bool | None = None,
        request_id: str | None = None,
    ) -> None:
        """Retain structured diagnostics without authorizing automatic retries."""
        eff_detail = detail if detail is not None else (message or "")
        msg = (
            f"API {status_code}: {eff_detail}"
            if (detail is not None or status_code != 0)
            else eff_detail
        )
        super().__init__(msg)
        self.status_code = status_code
        self.detail = eff_detail
        self.code = code
        self.response = response
        self.retryable = retryable
        self.request_id = request_id


class RateLimited(MemoryApiError):
    """The engine's direct-path admission refused the call (``429``).

    ``code`` is ``rate_limited`` or ``concurrency_limited``; ``retry_after`` is
    the server's ``Retry-After`` in seconds when it sent one. The client does
    not retry by itself.
    """

    def __init__(
        self, *, detail: str, code: str | None, retry_after: float | None
    ) -> None:
        """Bind the admission code and the server's retry hint."""
        super().__init__(status_code=429, detail=detail, code=code)
        self.retry_after = retry_after


class LayerUnavailable(MemoryApiError):
    """The read needs a processing layer the deployment does not serve (``409``).

    ``layer`` is ``claims`` or ``facts`` (D143). ``code`` is ``layer_unavailable``.
    Check ``processing_layers()`` and use a read the deployment serves.
    """

    def __init__(self, *, detail: str, layer: str) -> None:
        """Bind the missing layer."""
        super().__init__(status_code=409, detail=detail, code="layer_unavailable")
        self.layer = layer


class UnknownTag(MemoryApiError):
    """The call named tags the deployment has not registered (D156).

    ``tags`` lists every unregistered tag as the call gave it; nothing was
    stored. ``code`` is ``unknown_tag``. Register a tag with ``create_tag`` or
    check the spelling with ``list_tags``.
    """

    def __init__(self, *, tags: tuple[str, ...], status_code: int = 422) -> None:
        """Bind the unregistered tags."""
        super().__init__(
            status_code=status_code,
            detail="unknown tags: " + ", ".join(tags),
            code="unknown_tag",
        )
        self.tags = tags


class IdentityRefused(MemoryApiError):
    """An identity operation was refused and changed nothing (D166 §8.4).

    ``code`` names the refusal, for example ``unknown_merge``,
    ``survivor_unrooted``, ``same_entity`` or ``already_merged``.
    ``merge_ids`` is set for ``already_merged``: the merges between the two
    entities, one of which to unmerge before keeping them apart.
    """

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        detail: str,
        merge_ids: tuple[UUID, ...] = (),
    ) -> None:
        """Bind the refusal code and, for ``already_merged``, its merges."""
        super().__init__(status_code=status_code, detail=detail, code=code)
        self.merge_ids = merge_ids


class ProjectResolutionError(MemoryApiError):
    """A signed key's project could not be resolved to a deployment.

    Raised for an unknown project, a project the key does not cover, an
    unusable answer, or an issuer that cannot be reached. A signed key never
    falls back to a local engine.
    """


class StoredKeyRefused(MemoryApiError):
    """The stored key may not be sent to the requested destination.

    A key read from the credential file goes only to its issuer, to the
    issuer-resolved deployment, or to the engine URL recorded beside it. A
    different destination needs a key supplied explicitly (argument or
    ``REMEMBER_API_KEY``).
    """


class AccountApiUnavailable(MemoryApiError):
    """``client.account`` has no account API to call.

    The key has no issuer (a self-hosted shared secret), or the issuer's
    metadata names no ``remember_account_endpoint``. Memory calls are
    unaffected.
    """


class AgentPermissionDisabled(MemoryApiError):
    """An organisation owner's agent permission switch refused the call (``403``)."""

    def __init__(
        self, *, detail: str, action: str | None, settings_url: str | None
    ) -> None:
        """Carry the issuer's instructions and Settings link for the owner."""
        super().__init__(
            status_code=403, detail=detail, code="agent_permission_disabled"
        )
        self.action = action
        self.settings_url = settings_url


class ConnectorNotFoundError(Exception):
    """A connector id is not present in this deployment."""


class PipelineDeadLettered(RuntimeError):
    """A required pipeline stage of a waited-on version is ``dead_letter``.

    ``dead_letter`` means the stage used up its retry attempts; unlike
    ``failed`` (a retry is scheduled), it never heals by waiting, so a wait
    stops here instead of running out its timeout. ``dead_lettered`` lists
    every ``(version_id, stage, status)`` found, and ``report`` is the
    readiness report that showed them. A deployment operator can inspect and
    replay dead-lettered work once the cause is fixed.
    """

    def __init__(
        self,
        *,
        dead_lettered: tuple[tuple[UUID, str, str], ...],
        report: PipelineReadinessReport,
    ) -> None:
        """Bind the dead-lettered stages and the report that showed them."""
        listed = "; ".join(
            f"version {version_id} stage {stage} is {status}"
            for version_id, stage, status in dead_lettered
        )
        super().__init__(
            f"pipeline processing stopped: {listed}. A dead-lettered stage has"
            " used all its retries and will not become ready by waiting"
        )
        self.dead_lettered = dead_lettered
        self.report = report


class _PipelineReadinessTimeout(TimeoutError):
    """Retain the most recent report and retryable request failure, if any."""

    def __init__(
        self,
        message: str,
        *,
        report: PipelineReadinessReport | None,
        last_error: MemoryApiError | None,
    ) -> None:
        super().__init__(message)
        self.report = report
        self.last_error = last_error
