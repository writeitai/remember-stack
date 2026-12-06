"""Decode provider accounting and validate its native request identity."""

from collections.abc import Mapping
from decimal import Decimal
from decimal import InvalidOperation
import re

import httpx


def _unique_json_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("provider accounting response has a duplicate JSON field")
    return result


class ProviderJsonFields(dict[str, object]):
    """Keep local duplicates visible to a policy that consumes selected fields."""

    def __init__(self, fields: list[tuple[str, object]]) -> None:
        super().__init__()
        self.duplicates: set[str] = set()
        self.overwritten: dict[str, list[object]] = {}
        for name, value in fields:
            if name in self:
                self.duplicates.add(name)
                self.overwritten.setdefault(name, []).append(self[name])
            self[name] = value

    def ambiguous(self, *names: str) -> bool:
        return not self.duplicates.isdisjoint(names)


_ZERO_WITH_EXPONENT = re.compile(r"[+-]?(?:0+(?:\.0*)?|\.0+)[eE][+-]?[0-9]+")


def provider_decimal(raw: str) -> Decimal:
    """Keep a reported number exact, including zero with an oversized exponent."""
    try:
        return Decimal(raw)
    except InvalidOperation:
        if _ZERO_WITH_EXPONENT.fullmatch(raw.strip()):
            return Decimal(0)
        raise


class UnreadableProviderNumber:
    """Keep an unsupported JSON number distinct from an explicit null."""


_INVALID_NUMBER = UnreadableProviderNumber()


def _accounting_number(raw: str) -> Decimal | UnreadableProviderNumber:
    """Keep exact numbers and let the caller validate the accounting fields."""
    try:
        return provider_decimal(raw)
    except InvalidOperation:
        return _INVALID_NUMBER


def provider_json_integer(raw: str) -> int | UnreadableProviderNumber:
    """Keep valid integers and preserve the presence of unsupported ones."""
    try:
        return int(raw)
    except ValueError:
        return _INVALID_NUMBER


def provider_accounting_json(
    response: httpx.Response, *, track_duplicates: bool = False
) -> object:
    """Preserve decimal charges and surface duplicates for accounting policy."""
    return response.json(
        parse_float=_accounting_number,
        parse_int=provider_json_integer,
        object_pairs_hook=ProviderJsonFields
        if track_duplicates
        else _unique_json_fields,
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
