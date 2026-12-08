"""Bound the document provenance strings shown to Decision API models (D174)."""

from collections.abc import Mapping
from collections.abc import Sequence
from datetime import datetime
from datetime import timezone
import re

type Provenance = dict[str, str | list[str]]

TAG_LIMIT = 16
AUTHOR_LIMIT = 5
SOURCES_PER_CANDIDATE = 3
_TEXT_CAPS = {"source_kind": 64, "title": 200, "location": 256, "date": 10}
_LIST_CAPS = {"tags": TAG_LIMIT, "authors": AUTHOR_LIMIT}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_URL = re.compile(r"((?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//)([^/?#]+)([^?#]*)")

IDENTITY_SOURCE_GUIDANCE = (
    "Distinct repositories, projects, workspaces or organizational containers, "
    "as shown by container-level tags or roots in `location`, weigh against "
    "identity for local names such as numbered decisions and internal services. "
    "Different files, folders, document kinds or authors within one project "
    "commonly refer to the same entity. People, external organizations, shared "
    "tools and explicitly cross-referenced items may match across projects when "
    "specific identifying facts agree. A shared project, folder or tag is context "
    "and is never proof of identity."
)


def clean_source_text(value: str | None) -> str:
    """Collapse runs of control characters and remove surrounding whitespace."""
    return _CONTROL.sub(" ", value or "").strip()


def source_location(*values: str | None) -> str:
    """Choose the first nonblank location and strip URL credentials and suffixes."""
    for raw in values:
        value = clean_source_text(raw)
        if value:
            match = _URL.match(value)
            if match is None:
                return value
            prefix, authority, path = match.groups()
            return prefix + authority.rsplit("@", 1)[-1] + path
    return ""


def source_date(asserted_at: datetime | None) -> str | None:
    """Render the assertion's UTC calendar date."""
    if asserted_at is None:
        return None
    if asserted_at.tzinfo is None:
        asserted_at = asserted_at.replace(tzinfo=timezone.utc)
    return asserted_at.astimezone(timezone.utc).date().isoformat()


def bounded_provenance(
    fields: Mapping[str, str | Sequence[str]], *, max_chars_per_text: int = 256
) -> Provenance:
    """Copy the known fields under their per-field caps before request trimming."""
    bounded: Provenance = {}
    for key, cap in _TEXT_CAPS.items():
        value = fields.get(key)
        if isinstance(value, str):
            value = (
                source_location(value)
                if key == "location"
                else clean_source_text(value)
            )
            if value or key == "source_kind":
                bounded[key] = value[: min(cap, max_chars_per_text)]
    for key, count in _LIST_CAPS.items():
        items = fields.get(key)
        if items is not None and not isinstance(items, str):
            limit = min(128, max_chars_per_text)
            values = list(
                dict.fromkeys(clean_source_text(item)[:limit] for item in items)
            )
            values = [value for value in values if value]
            if key == "tags":
                values.sort(key=lambda value: (value.lower(), value))
            if values:
                bounded[key] = values[:count]
    return bounded


def _serialized_chars(value: str | list[str]) -> int:
    """Count characters within JSON strings, including escapes after cleaning."""
    if isinstance(value, str):
        return len(value) + value.count('"') + value.count("\\")
    return sum(_serialized_chars(text) for text in value)


def trim_provenance(sources: Sequence[Provenance], *, budget: int) -> None:
    """Trim copies from lowest to highest priority, one field at a time."""
    excess = (
        sum(_serialized_chars(value) for source in sources for value in source.values())
        - budget
    )
    for field in ("authors", "tags", "title", "location", "source_kind", "date"):
        for source in reversed(sources):
            if excess <= 0:
                return
            value = source.get(field)
            if field == "tags" and isinstance(value, list):
                while value and excess > 0:
                    excess -= _serialized_chars(value.pop())
                if not value:
                    del source[field]
            elif value is not None:
                del source[field]
                excess -= _serialized_chars(value)
