"""Outcome rules: a run's work counts only for the expected result (D180 §8.3).

Every function here is pure, so the rules are unit-tested without a database.
A run ends in one of three states:

- ``ok``: the result is the one the entry expects;
- ``capped``: a timeout, a deadline boundary or a confirmed ``temp_file_limit``
  (SQLSTATE 53400). Each is how a read whose work grows hits a limit production
  enforces, so it fails the gate of that run ("work above the cap", "over the
  deadline");
- ``not_measured``: any other error or a wrong result. It is a fixture or
  infrastructure fault and fails the whole run: an empty index or a refused
  read must never pass as a fast one.
"""

from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import math
from typing import Final

from rememberstack.spine.query_space.workload.loader import Expectation
from rememberstack.spine.query_space.workload.loader import WorkloadEntry
from rememberstack.surfaces.query_sandbox.errors import QueryErrorCode

#: ``statement_timeout`` (query_canceled) and ``transaction_timeout``.
TIMEOUT_SQLSTATES: Final = frozenset({"57014", "25P04"})
#: ``temp_file_limit`` exceeded (configuration_limit_exceeded).
TEMP_FILE_LIMIT_SQLSTATE: Final = "53400"

#: Boundaries that mean the read ran out of time rather than out of work.
DEADLINE_BOUNDARIES: Final = frozenset({"deadline", "time_budget"})

#: P1 terminations that are complete answers, not early stops (D142 §8.6).
_COMPLETE_TERMINATIONS: Final = frozenset({"completed", "k_filled", "exhausted"})

#: Fixture roles whose value is the ID of one row an item read must carry.
_ROW_ROLES: Final = frozenset(
    {
        "heaviest_document",
        "typical_document",
        "hub_entity",
        "typical_entity",
        "merged_entity",
        "hub_observation",
        "relation",
        "claim",
        "chunk",
        "forget",
    }
)

#: The cursor procedure's request limit (design §8.3).
MAX_CURSOR_REQUESTS: Final = 20


class Status(StrEnum):
    """How one run ended."""

    OK = "ok"
    CAPPED = "capped"
    NOT_MEASURED = "not_measured"


@dataclass(frozen=True)
class Outcome:
    """One run's outcome; ``category`` groups failures in the report."""

    status: Status
    category: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        """Whether the run returned the expected result."""
        return self.status is Status.OK


OK: Final = Outcome(status=Status.OK)


def capped(*, category: str, detail: str = "") -> Outcome:
    """A run stopped by a production limit: a gate failure of that run."""
    return Outcome(status=Status.CAPPED, category=category, detail=detail)


def not_measured(*, category: str, detail: str = "") -> Outcome:
    """A run whose result is wrong or that failed for another reason."""
    return Outcome(status=Status.NOT_MEASURED, category=category, detail=detail)


class MissingRole(KeyError):
    """An entry names a role the fixture or the first page did not supply."""


def substitute(*, value: object, roles: Mapping[str, object]) -> object:
    """Replace every ``{"role": name}`` in a JSON value with the role's value.

    Roles stand anywhere a value does: as a whole parameter, as an element of
    an array or as a value inside an object.
    """
    if isinstance(value, Mapping):
        if set(value) == {"role"}:
            name = value["role"]
            if name not in roles:
                raise MissingRole(name)
            return roles[name]
        return {key: substitute(value=item, roles=roles) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [substitute(value=item, roles=roles) for item in value]
    return value


def bound_ids(*, entry: WorkloadEntry, roles: Mapping[str, object]) -> frozenset[str]:
    """The row IDs the entry binds; an item read must carry one of them."""
    names = set(
        _role_names(value=(entry.parameters, entry.path, entry.query, entry.body))
    )
    return frozenset(str(roles[name]).lower() for name in names & _ROW_ROLES)


def _role_names(*, value: object) -> Iterator[str]:
    """Every role named inside one JSON value."""
    if isinstance(value, Mapping):
        if set(value) == {"role"}:
            yield str(value["role"])
            return
        for item in value.values():
            yield from _role_names(value=item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _role_names(value=item)


def fault_outcome(
    *, sqlstates: Collection[str], timed_out: bool, category: str, detail: str
) -> Outcome:
    """Classify a failed read: a limit production enforces, or not measured.

    ``temp_file_limit`` counts only when the driver error or the server log
    confirms SQLSTATE 53400; a resource error without it is not measured.
    """
    if TEMP_FILE_LIMIT_SQLSTATE in sqlstates:
        return capped(category="temp_file_limit")
    if timed_out or set(sqlstates) & TIMEOUT_SQLSTATES:
        return capped(category="timeout")
    return not_measured(category=category, detail=detail)


def sql_outcome(
    *,
    entry: WorkloadEntry,
    result: Mapping[str, object],
    sqlstates: Collection[str],
    ids: Collection[str],
    page_size: int | None,
    first_row_id: str | None,
) -> Outcome:
    """Check one ``QueryResult/v1`` (JSON form) against the entry.

    ``page_size`` is the page size of a first page's next-page entry (its
    ``more`` check) or of a next-page entry. ``first_row_id`` is, for an SQL
    next page, the first page's lookahead row ID the next page must start with.
    """
    code = result.get("error_code")
    if code is not None:
        if code == QueryErrorCode.STATEMENT_TIMEOUT:
            return capped(category="timeout")
        return fault_outcome(
            sqlstates=sqlstates,
            timed_out=False,
            category="error",
            detail=f"{code}: {result.get('error_message')}",
        )
    boundary = check_boundaries(
        disclosed=sql_boundaries(result=result), allowed=entry.boundaries
    )
    if boundary is not None:
        return boundary
    rows = result_rows(result=result)
    expected = _sql_expectation(entry=entry, rows=rows, ids=ids, page_size=page_size)
    if expected is not None:
        return expected
    for column in entry.not_null:
        if any(row.get(column) is None for row in rows):
            return not_measured(category="not_null", detail=column)
    if first_row_id is not None:
        page_by = entry.page_by or ""
        first = str(rows[0].get(page_by)) if rows else None
        if first != first_row_id:
            return not_measured(
                category="keyset",
                detail="the next page does not start at the lookahead row",
            )
    return OK


def result_rows(*, result: Mapping[str, object]) -> list[dict[str, object]]:
    """A ``QueryResult/v1``'s rows as column-name mappings."""
    names = [str(column.get("name")) for column in _objects(result.get("columns"))]
    rows = result.get("rows")
    if not isinstance(rows, list):
        return []
    return [dict(zip(names, row, strict=True)) for row in rows if isinstance(row, list)]


def _sql_expectation(
    *,
    entry: WorkloadEntry,
    rows: Sequence[Mapping[str, object]],
    ids: Collection[str],
    page_size: int | None,
) -> Outcome | None:
    """None when the rows are what ``expect`` says."""
    match entry.expect:
        case Expectation.EMPTY:
            passed = not rows
        case Expectation.ROWS:
            passed = bool(rows)
        case Expectation.MORE:
            passed = page_size is not None and len(rows) > page_size
        case Expectation.ITEM:
            passed = any(
                row.get("item") is not None and contains_id(value=row["item"], ids=ids)
                for row in rows
            )
    if passed:
        return None
    return not_measured(
        category=f"expect_{entry.expect.value}", detail=f"{len(rows)} row(s)"
    )


def sql_boundaries(*, result: Mapping[str, object]) -> frozenset[str]:
    """The boundaries a ``QueryResult/v1`` discloses: caps and early stops."""
    reasons: set[str] = set()
    if result.get("truncated") and result.get("truncation_reason"):
        reasons.add(str(result["truncation_reason"]))
    for invocation in _objects(result.get("semantic_invocations")):
        if invocation.get("termination_reason"):
            reasons.add(str(invocation["termination_reason"]))
    for invocation in _objects(result.get("graph_invocations")):
        if invocation.get("truncated") and invocation.get("truncation_reason"):
            reasons.add(str(invocation["truncation_reason"]))
    return _named(reasons=reasons)


def http_boundaries(*, body: object) -> frozenset[str]:
    """The early stops an HTTP response discloses in its truncation markers.

    A marker is a D49 ``Truncation`` object anywhere in the response. A cap at
    the requested size (no reason, or a complete P1 answer such as
    ``p1_k_filled``) is the page itself, not a boundary; every named early
    stop is one.
    """
    reasons = {
        str(marker["reason"])
        for marker in _walk_objects(value=body)
        if {"truncated", "returned", "estimated_total"} <= set(marker)
        and marker["truncated"] is True
        and marker.get("reason")
    }
    return _named(reasons=reasons)


def _named(*, reasons: set[str]) -> frozenset[str]:
    """Boundary names without the ``p1_`` prefix, complete answers dropped."""
    names = {reason.removeprefix("p1_") for reason in reasons}
    return frozenset(names - _COMPLETE_TERMINATIONS)


def check_boundaries(
    *, disclosed: frozenset[str], allowed: Collection[str]
) -> Outcome | None:
    """A deadline caps the run; any other unlisted boundary is not measured."""
    deadline = sorted(disclosed & DEADLINE_BOUNDARIES)
    if deadline:
        return capped(category="deadline_boundary", detail=", ".join(deadline))
    unlisted = sorted(disclosed - set(allowed))
    if unlisted:
        return not_measured(category="boundary", detail=", ".join(unlisted))
    return None


def http_outcome(
    *,
    entry: WorkloadEntry,
    status_code: int,
    body: object,
    sqlstates: Collection[str],
    timed_out: bool,
    ids: Collection[str],
    cursor_page: bool,
) -> Outcome:
    """Check one HTTP response against the entry.

    A cursor-paged next page is checked against its oracle sequence instead
    of ``expect`` (D154 lets it return a short or empty page with a cursor).
    """
    if status_code != 200:
        detail = body.get("detail") if isinstance(body, dict) else body
        return fault_outcome(
            sqlstates=sqlstates,
            timed_out=timed_out,
            category=f"http_{status_code}",
            detail=str(detail)[:200],
        )
    if timed_out:
        return capped(
            category="deadline_boundary",
            detail="the operation ran out of its database time budget",
        )
    boundary = check_boundaries(
        disclosed=http_boundaries(body=body), allowed=entry.boundaries
    )
    if boundary is not None or cursor_page:
        return boundary or OK
    match entry.expect:
        case Expectation.ROWS:
            passed = item_count(body=body) > 0
        case Expectation.EMPTY:
            passed = item_count(body=body) == 0
        case Expectation.MORE:
            passed = isinstance(body, dict) and bool(body.get("next_cursor"))
        case Expectation.ITEM:
            passed = contains_id(value=body, ids=ids)
    if passed:
        return OK
    return not_measured(
        category=f"expect_{entry.expect.value}",
        detail=f"{item_count(body=body)} item(s)",
    )


def item_count(*, body: object) -> int:
    """The rows or items an HTTP response returns.

    A list response counts its elements. An object counts the elements of
    every array inside it (an envelope with only empty lists and a negative
    is empty); an object with no array at all is one item, such as a
    deployment description.
    """
    if isinstance(body, list):
        return len(body)
    arrays = list(_walk_arrays(value=body))
    if not arrays:
        return 1
    return sum(len(array) for array in arrays)


def contains_id(*, value: object, ids: Collection[str]) -> bool:
    """Whether any string inside a JSON value is one of the bound IDs."""
    if isinstance(value, str):
        return value.lower() in ids
    if isinstance(value, Mapping):
        return any(contains_id(value=item, ids=ids) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(contains_id(value=item, ids=ids) for item in value)
    return False


def page_items(*, body: object) -> list[str]:
    """The item IDs of one cursor page, in order.

    The items are the first non-empty top-level list of objects; an item's ID
    is its first field whose name ends in ``_id`` (``doc_id``, ``fact_id``,
    ``merge_id``).
    """
    if not isinstance(body, dict):
        return []
    for value in body.values():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return [_item_id(item=item) for item in value]
    return []


def _item_id(*, item: Mapping[str, object]) -> str:
    """An item's first ``*_id`` field."""
    for key, value in item.items():
        if key.endswith("_id"):
            return str(value).lower()
    return ""


@dataclass(frozen=True)
class CursorPage:
    """One response of a cursor-paged read."""

    outcome: Outcome
    ids: Sequence[str]
    next_cursor: str | None


def follow_cursor(
    *, fetch: Callable[[str | None], CursorPage], oracle: Sequence[str], page_size: int
) -> tuple[Outcome, str | None]:
    """Check a cursor-paged read against its oracle sequence (design §8.3).

    ``fetch(None)`` reads the first page and ``fetch(cursor)`` a later one.
    The target is ``min(2 × page_size, len(oracle))`` items; the cursor is
    followed, at most 20 requests, until a whole response brings the
    collected items to the target. All collected IDs must equal the oracle's
    prefix of the same length. A response without a cursor while the oracle
    has more, a cursor that repeats one already seen, or reaching the request
    limit fails. Returns the outcome and the first response's cursor, which
    the next-page entry binds as ``next_cursor``.
    """
    expected = [item.lower() for item in oracle]
    target = min(2 * page_size, len(expected))
    collected: list[str] = []
    seen: set[str] = set()
    first_cursor: str | None = None
    cursor: str | None = None
    for request in range(MAX_CURSOR_REQUESTS):
        page = fetch(cursor)
        if not page.outcome.ok:
            return page.outcome, first_cursor
        if request == 0:
            first_cursor = page.next_cursor
        collected.extend(page.ids)
        if len(collected) >= target:
            break
        if page.next_cursor is None:
            return not_measured(
                category="cursor",
                detail=f"no cursor after {len(collected)} of {target} items",
            ), first_cursor
        if page.next_cursor in seen:
            return not_measured(
                category="cursor", detail="a cursor repeated"
            ), first_cursor
        seen.add(page.next_cursor)
        cursor = page.next_cursor
    else:
        return not_measured(
            category="cursor", detail=f"{MAX_CURSOR_REQUESTS} requests did not suffice"
        ), first_cursor
    if collected != expected[: len(collected)]:
        return not_measured(
            category="cursor", detail="the items differ from the oracle's sequence"
        ), first_cursor
    return OK, first_cursor


def nearest_rank_percentile(*, samples: Sequence[float], percentile: int) -> float:
    """The nearest-rank percentile: the smallest sample with that share at or below."""
    if not samples:
        raise ValueError("no samples")
    ordered = sorted(samples)
    rank = math.ceil(percentile / 100 * len(ordered))
    return ordered[max(rank, 1) - 1]


def _objects(value: object) -> list[Mapping[str, object]]:
    """The objects of a JSON array, or nothing."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _walk_objects(*, value: object) -> Iterator[Mapping[str, object]]:
    """Every JSON object inside a value, the value included."""
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk_objects(value=item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_objects(value=item)


def _walk_arrays(*, value: object) -> Iterator[list[object]]:
    """Every JSON array inside a value."""
    if isinstance(value, Mapping):
        for item in value.values():
            yield from _walk_arrays(value=item)
    elif isinstance(value, list):
        yield value
        for item in value:
            yield from _walk_arrays(value=item)
