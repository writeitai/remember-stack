"""Decode provider accounting and validate its native request identity."""

from collections.abc import Mapping
from decimal import Decimal
from decimal import InvalidOperation
from functools import partial
import re

import httpx


def _unique_json_fields(
    fields: list[tuple[str, object]], *, guarded_fields: frozenset[str] | None
) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        names = [
            name
            for name, _ in fields
            if guarded_fields is None or name in guarded_fields
        ]
        if len(set(names)) != len(names):
            raise ValueError("provider accounting response has a duplicate JSON field")
    return result


_ZERO_WITH_EXPONENT = re.compile(r"[+-]?(?:0+(?:\.0*)?|\.0+)[eE][+-]?[0-9]+")


def provider_decimal(raw: str) -> Decimal:
    """Keep a reported number exact, including zero with an oversized exponent."""
    try:
        return Decimal(raw)
    except InvalidOperation:
        if _ZERO_WITH_EXPONENT.fullmatch(raw.strip()):
            return Decimal(0)
        raise


def _accounting_number(raw: str) -> Decimal | None:
    """Keep exact numbers and let the caller validate the accounting fields."""
    try:
        return provider_decimal(raw)
    except InvalidOperation:
        return None


def provider_json_integer(raw: str) -> int | None:
    """Keep normal integers without losing the response to an unrelated large one."""
    try:
        return int(raw)
    except ValueError:
        return None


def provider_accounting_json(
    response: httpx.Response, *, guarded_fields: frozenset[str] | None = None
) -> object:
    """Preserve decimal charges and reject JSON with ambiguous fields."""
    return response.json(
        parse_float=_accounting_number,
        parse_int=provider_json_integer,
        object_pairs_hook=partial(_unique_json_fields, guarded_fields=guarded_fields),
    )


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
