"""Decode provider accounting and validate its native request identity."""

from collections.abc import Callable
from collections.abc import Mapping
from decimal import Decimal
from decimal import InvalidOperation

import httpx


def _unique_json_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("provider accounting response has a duplicate JSON field")
    return result


def provider_accounting_json(
    response: httpx.Response, *, parse_float: Callable[[str], object] = Decimal
) -> object:
    """Preserve decimal charges and reject JSON with ambiguous fields."""
    try:
        return response.json(
            parse_float=parse_float, object_pairs_hook=_unique_json_fields
        )
    except InvalidOperation as error:
        raise ValueError("provider accounting number exceeds decimal range") from error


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
    if "id" in body:
        if not isinstance(body_id, str) or not body_id.strip():
            return None
        identities.add(body_id)
    return identities.pop() if len(identities) == 1 else None
