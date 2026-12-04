"""Validate one native supplier identity from a paid response."""

from collections.abc import Mapping

import httpx


def native_provider_id(
    *,
    body: Mapping[str, object],
    response: httpx.Response,
    header_name: str = "x-generation-id",
) -> str | None:
    """Accept an exact native identity when the available sources agree."""
    body_id = body.get("id")
    header_values = response.headers.get_list(header_name)
    if any(not value.strip() or "," in value for value in header_values):
        return None
    identities = set(header_values)
    if body_id is not None:
        if not isinstance(body_id, str) or not body_id.strip():
            return None
        identities.add(body_id)
    return identities.pop() if len(identities) == 1 else None
