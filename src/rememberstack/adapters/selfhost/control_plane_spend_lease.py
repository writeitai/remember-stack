"""Control-plane metadata spend lease (D46). Never sends a memory payload."""

from __future__ import annotations

import logging
import re
from time import monotonic
from typing import Any
from uuid import UUID

import httpx
from pydantic import SecretStr

from rememberstack.model import ReadEmbeddingCost
from rememberstack.model import SpendLeaseRefused
from rememberstack.model import SpendLeaseUnavailable

_logger = logging.getLogger(__name__)


class ControlPlaneSpendLease:
    """POST ``{base}/reserve|commit|release`` with the inbound Bearer."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_s: float = 5.0,
        transport: httpx.BaseTransport | None = None,
        read_meter_token: SecretStr | None = None,
    ) -> None:
        """``base_url`` is the spend prefix, e.g. ``https://host/app/api/v1/spend``."""
        if read_meter_token is not None:
            url = httpx.URL(base_url)
            if url.scheme != "https" or not url.host:
                raise ValueError("attested read cost requires an HTTPS spend lease URL")
            if not re.fullmatch(
                r"umc_mi_[A-Za-z0-9_-]+", read_meter_token.get_secret_value()
            ):
                raise ValueError("invalid read meter credential format")
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._client = httpx.Client(timeout=timeout_s, transport=transport)
        self._read_meter_token = read_meter_token

    def reserve(
        self,
        *,
        authorization: str,
        path_id: str,
        content_length: int | None = None,
        mime: str | None = None,
        operation_name: str | None = None,
    ) -> UUID:
        """Open a metadata hold. Raises refused/unavailable; never sends a body."""
        payload: dict[str, Any] = {"path_id": path_id}
        if content_length is not None:
            payload["content_length"] = content_length
        if mime:
            payload["mime"] = mime
        if operation_name:
            payload["operation_name"] = operation_name
        body = self._post(path="/reserve", authorization=authorization, json=payload)
        try:
            return UUID(str(body["reservation_id"]))
        except (KeyError, TypeError, ValueError) as error:
            raise SpendLeaseUnavailable(
                "spend lease reserve returned no reservation"
            ) from error

    def commit(
        self,
        *,
        authorization: str,
        reservation_id: UUID,
        read_cost: ReadEmbeddingCost | None,
    ) -> None:
        """Commit a hold after successful work.

        Enabled read producers attest the aggregate with the deployment's
        meter token. The incumbent embedding operands remain across the cut.
        """
        payload: dict[str, Any] = {"reservation_id": str(reservation_id)}
        meter_token = None
        if read_cost is not None:
            embedding_cost = read_cost.embedding_cost_usd
            if embedding_cost is None:
                raise SpendLeaseUnavailable("invalid read embedding cost")
            payload["embedding_cost_usd"] = embedding_cost
            payload["embedding_tokens"] = read_cost.tokens
            if self._read_meter_token is not None:
                provider_cost = read_cost.provider_cost_usd
                if provider_cost is None:
                    _logger.error(
                        "The read provider cost could not be attested.",
                        extra={"error_code": "read_provider_cost_unavailable"},
                    )
                else:
                    payload["provider_cost_usd"] = provider_cost
                    meter_token = self._read_meter_token
        self._post(
            path="/commit",
            authorization=authorization,
            json=payload,
            meter_token=meter_token,
            retry_transport=read_cost is not None,
        )

    def release(self, *, authorization: str, reservation_id: UUID) -> None:
        """Release a hold after failed or refused work."""
        self._post(
            path="/release",
            authorization=authorization,
            json={"reservation_id": str(reservation_id)},
        )

    def _post(
        self,
        *,
        path: str,
        authorization: str,
        json: dict[str, Any],
        meter_token: SecretStr | None = None,
        retry_transport: bool = False,
    ) -> dict[str, Any]:
        """POST JSON. Forbidden keys never belong in ``json``."""
        forbidden = {"content", "query", "arguments", "filename"}
        if forbidden.intersection(json):
            raise RuntimeError("spend lease payload must not carry memory fields")
        headers = {"Authorization": authorization}
        if meter_token is not None:
            headers["X-Remember-Meter-Authorization"] = (
                f"Bearer {meter_token.get_secret_value()}"
            )
        attempts = 2 if retry_transport else 1
        deadline = monotonic() + self._timeout_s
        for attempt in range(attempts):
            # Reserve part of the commit deadline for a replay after a read
            # timeout, including when the receiver already settled the lease.
            timeout = max(0.0, deadline - monotonic()) / (attempts - attempt)
            try:
                response = self._client.post(
                    f"{self._base_url}{path}",
                    headers=headers,
                    json=json,
                    timeout=timeout,
                )
                break
            except httpx.TransportError as error:
                # Read commits retry. A lost acknowledgement can be replayed
                # against the same reservation, with the exact same evidence.
                if attempt + 1 < attempts and monotonic() < deadline:
                    continue
                detail = (
                    "spend lease timed out"
                    if isinstance(error, httpx.TimeoutException)
                    else "spend lease unreachable"
                )
                raise SpendLeaseUnavailable(detail) from error
            except httpx.HTTPError as error:
                raise SpendLeaseUnavailable("spend lease unreachable") from error
        else:
            raise AssertionError("bounded spend lease POST did not return")
        # 413: the control plane refuses a hold for an over-size request;
        # the caller gets that answer, not "unavailable".
        if response.status_code in {401, 403, 413, 423}:
            raise SpendLeaseRefused(
                status_code=response.status_code,
                detail=_detail_from_response(response=response),
            )
        if response.status_code >= 400:
            raise SpendLeaseUnavailable(f"spend lease HTTP {response.status_code}")
        if not response.content:
            return {}
        try:
            parsed = response.json()
        except ValueError as error:
            raise SpendLeaseUnavailable("spend lease returned non-JSON") from error
        if not isinstance(parsed, dict):
            raise SpendLeaseUnavailable("spend lease returned a non-object")
        return parsed


def _detail_from_response(*, response: httpx.Response) -> str:
    """Surface CP ``detail`` when it is a string; otherwise a stable code."""
    try:
        parsed = response.json()
    except ValueError:
        return "spend_lease_refused"
    if isinstance(parsed, dict):
        detail = parsed.get("detail")
        if isinstance(detail, str) and detail:
            return detail
    return "spend_lease_refused"
