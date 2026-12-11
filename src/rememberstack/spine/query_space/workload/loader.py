"""The declared read workload: every supported read pattern (D180, design §7).

A read must cost about the same on a deployment with 40 documents as on one
with millions. The growth test can only hold the engine to that for reads it
knows about, so the supported reads are written down here, as package data:

- ``engine.json`` — the engine's own reads: the four assured operations, the
  other HTTP reads the docs site shows, every runnable SQL statement the docs
  show, and the shipped ``examples.*`` saved queries;
- ``umc_console.json`` — the remember.dev console's statements, exported by
  UMC and kept here unchanged (design §7.3);
- ``known_violations.json`` — patterns that already fail a gate, each with the
  ticket that tracks its fix (design §8.5).

Each entry is one read with representative values. A value that depends on
the data is never a literal: it is a role, ``{"role": "<name>"}``, that the
growth fixture fills in (a fixture role, such as ``hub_entity``), or, in a
next-page entry, that the first page's response fills in (a page role, such
as ``next_cursor``). A role may stand wherever a value stands: as a whole
parameter, as an element of an array, or as a value inside an object such as
a ``time`` argument. ``tags`` stands for the fixture's two role tags as a list
of tag IDs, so it replaces a whole tag list. Text roles keep the docs' names
out of the fixture: ``hub_entity_name`` is ``hub_entity``'s canonical name,
``common_term`` a term in most documents' claims and chunks, and ``section``
the section key of one section of ``heaviest_document`` (the
``section_key`` the section routes take); ``version`` is
``heaviest_document``'s current version ID and ``forget`` the ID of one
forget record. ``after_sort`` and ``after_id``
come from the last displayed row of an SQL first page (its ``sort_key`` and
its ``page_by`` column); ``next_cursor`` is the cursor an HTTP first page
returned.

Loading validates the files completely, so a mistake fails here rather than
as a confusing run of the growth harness: unknown fields and kinds, unknown
roles, page roles outside next-page entries, duplicate or malformed IDs,
dangling ``next_page_of`` references, SQL that the sandbox gate refuses or
that binds a different number of parameters than the entry supplies, and
known violations that name no catalog entry.

Each ``sql`` entry carries its statement hash: the hash the executor computes
from the normalized statement before it folds in parameter types. It is
computed here, from the SQL alone, so production telemetry can compute the
same value (design §9). It is never stored in the JSON, where it could drift
from the statement.
"""

from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
import json
from pathlib import Path
import re
from typing import Final

from rememberstack.model import AssuredOperationName
from rememberstack.surfaces.query_sandbox.errors import SandboxRejection
from rememberstack.surfaces.query_sandbox.grammar import validate_sql

#: The directory that ships the catalog files with the package.
WORKLOAD_DIR: Final = Path(__file__).parent

#: The catalog files, loaded alike. The console's copy is UMC's export.
CATALOG_FILES: Final = ("engine.json", "umc_console.json")

#: Pattern ID -> ticket and the pairs and gates it is known to fail.
KNOWN_VIOLATIONS_FILE: Final = "known_violations.json"

#: Values the synthetic growth fixture supplies (design §8.2).
FIXTURE_ROLES: Final = frozenset(
    {
        "deployment",
        "heaviest_document",
        "typical_document",
        "hub_entity",
        "hub_entity_name",
        "typical_entity",
        "merged_entity",
        "hub_observation",
        "relation",
        "predicate",
        "tags",
        "claim",
        "chunk",
        "version",
        "section",
        "forget",
        "common_term",
        "today",
    }
)

#: Values a next-page entry takes from its first page's response (design §7.2).
SQL_PAGE_ROLES: Final = frozenset({"after_sort", "after_id"})
CURSOR_PAGE_ROLES: Final = frozenset({"next_cursor"})

#: ``page_by`` of a next-page entry that follows an opaque HTTP cursor.
CURSOR: Final = "cursor"

#: Suffix of a next-page entry's ID.
NEXT_PAGE_SUFFIX: Final = ":page2"

_OPERATION_NAMES: Final = "|".join(name.value for name in AssuredOperationName)

#: ``console.<builder>:<variant>``, ``operation.<name>:<variant>``,
#: ``api.<endpoint>:<variant>`` or ``example.<name>``; a next-page entry
#: appends ``:page2``.
_ID_PATTERN: Final = re.compile(
    r"^(?:"
    r"console\.[A-Za-z][A-Za-z0-9_]*:\S+"
    rf"|operation\.(?:{_OPERATION_NAMES}):\S+"
    r"|api\.[a-z][a-z0-9_]*:\S+"
    r"|example\.[a-z][a-z0-9_]*(?::page2)?"
    r")$"
)

_HTTP_METHODS: Final = frozenset({"GET", "POST"})
_OPTION_KEYS: Final = frozenset({"max_rows", "layers"})
_ROUTE_PARAMETER: Final = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::[a-z]+)?\}")
_OPERATION_ROUTE: Final = "/operations/{name}"
_SAVED_QUERY: Final = re.compile(r"^[^.\s]+\.[^.\s]+$")


class EntryKind(StrEnum):
    """How the harness executes an entry (design §8.3)."""

    SQL = "sql"
    HTTP = "http"
    SAVED_QUERY = "saved_query"


class Expectation(StrEnum):
    """The result a run must return before its work counts (design §7.2)."""

    ROWS = "rows"
    MORE = "more"
    ITEM = "item"
    EMPTY = "empty"


class Pair(StrEnum):
    """The two size pairs the growth test runs (design §8.1)."""

    REFERENCE = "reference"
    PULL_REQUEST = "pull_request"


class Gate(StrEnum):
    """The gates a pattern must pass (design §8.4)."""

    GROWTH = "growth"
    TIME = "time"


#: The time gate runs on the reference pair only (design §8.4).
_GATES_BY_PAIR: Final = {
    Pair.REFERENCE: frozenset({Gate.GROWTH, Gate.TIME}),
    Pair.PULL_REQUEST: frozenset({Gate.GROWTH}),
}

_COMMON_FIELDS: Final = frozenset(
    {
        "id",
        "kind",
        "expect",
        "next_page_of",
        "page_by",
        "page_size",
        "not_null",
        "boundaries",
        "source",
    }
)
_KIND_FIELDS: Final = {
    EntryKind.SQL: frozenset({"sql", "parameters", "options"}),
    EntryKind.HTTP: frozenset({"method", "route", "path", "query", "body", "oracle"}),
    EntryKind.SAVED_QUERY: frozenset({"saved_query", "parameters", "options"}),
}
_REQUIRED_FIELDS: Final = {
    EntryKind.SQL: frozenset({"id", "kind", "expect", "sql", "parameters"}),
    EntryKind.HTTP: frozenset({"id", "kind", "expect", "method", "route"}),
    EntryKind.SAVED_QUERY: frozenset({"id", "kind", "expect", "saved_query"}),
}
_PAGE_FIELDS: Final = frozenset({"next_page_of", "page_by", "page_size"})


class WorkloadCatalogError(ValueError):
    """A catalog file is malformed; the message names the file and entry."""


@dataclass(frozen=True)
class Oracle:
    """The expected item IDs of a cursor-paged HTTP read, in its order (§8.3)."""

    sql: str
    parameters: tuple[object, ...]


@dataclass(frozen=True)
class WorkloadEntry:
    """One supported read pattern with representative values (design §7.2)."""

    pattern_id: str
    kind: EntryKind
    expect: Expectation
    sql: str | None
    """For ``sql``: the exact statement."""

    parameters: tuple[object, ...]
    """For ``sql`` and ``saved_query``: the bound values, roles unresolved."""

    options: Mapping[str, object]
    """For ``sql`` and ``saved_query``: execution options, such as ``max_rows``."""

    method: str | None
    route: str | None
    """For ``http``: the route template, such as ``/operations/{name}``."""

    path: Mapping[str, object]
    query: Mapping[str, object]
    body: Mapping[str, object] | None
    saved_query: str | None
    """For ``saved_query``: ``<namespace>.<name>``."""

    oracle: Oracle | None
    next_page_of: str | None
    page_by: str | None
    page_size: int | None
    not_null: tuple[str, ...]
    boundaries: tuple[str, ...]
    source: tuple[str, ...]
    """Docs pages that show this read, for an entry taken from the docs."""

    statement_hash: str | None
    """For ``sql``: the executor's untyped normalized-statement hash."""


@dataclass(frozen=True)
class KnownViolation:
    """A pattern that fails gates today, and the ticket tracking its fix (§8.5)."""

    pattern_id: str
    ticket: str
    gates: Mapping[Pair, tuple[Gate, ...]]
    """The gates it fails, per pair."""


@dataclass(frozen=True)
class WorkloadCatalog:
    """Every supported read pattern and the known violations among them."""

    entries: tuple[WorkloadEntry, ...]
    known_violations: tuple[KnownViolation, ...]


def load_catalog(*, directory: Path | None = None) -> WorkloadCatalog:
    """Load and validate the catalog files; raise ``WorkloadCatalogError``.

    ``directory`` defaults to the package's own copy.
    """
    root = WORKLOAD_DIR if directory is None else directory
    entries: list[WorkloadEntry] = []
    for name in CATALOG_FILES:
        raw = _read_json(path=root / name)
        if not isinstance(raw, list):
            raise WorkloadCatalogError(f"{name}: expected a JSON list of entries")
        entries.extend(
            _parse_entry(raw=item, where=f"{name}[{index}]")
            for index, item in enumerate(raw)
        )
    _check_entries(entries=entries)
    raw_violations = _read_json(path=root / KNOWN_VIOLATIONS_FILE)
    violations = _parse_known_violations(
        raw=raw_violations, known_ids=frozenset(entry.pattern_id for entry in entries)
    )
    return WorkloadCatalog(entries=tuple(entries), known_violations=violations)


def _read_json(*, path: Path) -> object:
    """Parse one catalog file."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise WorkloadCatalogError(f"{path.name}: invalid JSON: {error}") from error


def _parse_entry(*, raw: object, where: str) -> WorkloadEntry:
    """Validate one entry's own fields and build it."""
    fields = _object(value=raw, where=where)
    pattern_id = _string(value=fields.get("id"), where=f"{where}.id")
    where = f"{where} ({pattern_id})"
    if not _ID_PATTERN.match(pattern_id):
        raise WorkloadCatalogError(f"{where}: malformed pattern ID")
    kind_name = _string(value=fields.get("kind"), where=f"{where}.kind")
    if kind_name not in EntryKind:
        raise WorkloadCatalogError(f"{where}: unknown kind {kind_name!r}")
    kind = EntryKind(kind_name)
    unknown = set(fields) - _COMMON_FIELDS - _KIND_FIELDS[kind]
    if unknown:
        raise WorkloadCatalogError(
            f"{where}: unknown field(s) for {kind}: {', '.join(sorted(unknown))}"
        )
    missing = _REQUIRED_FIELDS[kind] - set(fields)
    if missing:
        raise WorkloadCatalogError(
            f"{where}: missing field(s): {', '.join(sorted(missing))}"
        )
    expect_name = _string(value=fields["expect"], where=f"{where}.expect")
    if expect_name not in Expectation:
        raise WorkloadCatalogError(f"{where}: unknown expect {expect_name!r}")
    entry = WorkloadEntry(
        pattern_id=pattern_id,
        kind=kind,
        expect=Expectation(expect_name),
        sql=_optional_string(fields=fields, key="sql", where=where),
        parameters=tuple(
            _array(value=fields.get("parameters", []), where=f"{where}.parameters")
        ),
        options=_options(value=fields.get("options", {}), where=f"{where}.options"),
        method=_optional_string(fields=fields, key="method", where=where),
        route=_optional_string(fields=fields, key="route", where=where),
        path=_object(value=fields.get("path", {}), where=f"{where}.path"),
        query=_object(value=fields.get("query", {}), where=f"{where}.query"),
        body=(
            _object(value=fields["body"], where=f"{where}.body")
            if "body" in fields
            else None
        ),
        saved_query=_optional_string(fields=fields, key="saved_query", where=where),
        oracle=(
            _oracle(value=fields["oracle"], where=f"{where}.oracle")
            if "oracle" in fields
            else None
        ),
        next_page_of=_optional_string(fields=fields, key="next_page_of", where=where),
        page_by=_optional_string(fields=fields, key="page_by", where=where),
        page_size=_optional_positive_int(fields=fields, key="page_size", where=where),
        not_null=_strings(value=fields.get("not_null", []), where=f"{where}.not_null"),
        boundaries=_strings(
            value=fields.get("boundaries", []), where=f"{where}.boundaries"
        ),
        source=_strings(value=fields.get("source", []), where=f"{where}.source"),
        statement_hash=(
            _gate(sql=fields["sql"], parameters=fields["parameters"], where=where)
            if kind is EntryKind.SQL
            else None
        ),
    )
    _check_paging(entry=entry, fields=fields, where=where)
    _check_roles(entry=entry, where=where)
    if kind is EntryKind.HTTP:
        _check_http(entry=entry, where=where)
    if entry.saved_query is not None and not _SAVED_QUERY.match(entry.saved_query):
        raise WorkloadCatalogError(f"{where}: saved_query is <namespace>.<name>")
    return entry


def _check_paging(
    *, entry: WorkloadEntry, fields: Mapping[str, object], where: str
) -> None:
    """A next-page entry has all three page fields; a cursor page has an oracle."""
    present = _PAGE_FIELDS & set(fields)
    if present and present != _PAGE_FIELDS:
        raise WorkloadCatalogError(
            f"{where}: a next-page entry needs next_page_of, page_by and page_size"
        )
    if (entry.next_page_of is not None) != entry.pattern_id.endswith(NEXT_PAGE_SUFFIX):
        raise WorkloadCatalogError(
            f"{where}: exactly the entries with next_page_of end in {NEXT_PAGE_SUFFIX}"
        )
    if entry.next_page_of is not None and (
        entry.pattern_id != f"{entry.next_page_of}{NEXT_PAGE_SUFFIX}"
    ):
        raise WorkloadCatalogError(
            f"{where}: a next-page ID is its first page's ID plus {NEXT_PAGE_SUFFIX}"
        )
    cursor_paged = entry.page_by == CURSOR
    if entry.next_page_of is not None and cursor_paged != (
        entry.kind is EntryKind.HTTP
    ):
        raise WorkloadCatalogError(
            f"{where}: an http read pages by cursor, a statement by its ID column"
        )
    if (entry.oracle is not None) != cursor_paged:
        raise WorkloadCatalogError(
            f"{where}: exactly the cursor-paged next-page entries carry an oracle"
        )


def _check_roles(*, entry: WorkloadEntry, where: str) -> None:
    """Every role is known, and page roles appear only where a page supplies them."""
    if entry.next_page_of is None:
        page_roles: frozenset[str] = frozenset()
    elif entry.page_by == CURSOR:
        page_roles = CURSOR_PAGE_ROLES
    else:
        page_roles = SQL_PAGE_ROLES
    values = (entry.parameters, entry.path, entry.query, entry.body)
    for role in _roles_in(value=values, where=where):
        if role not in FIXTURE_ROLES | page_roles:
            raise WorkloadCatalogError(f"{where}: role {role!r} is not available here")
    if entry.oracle is not None:
        for role in _roles_in(value=entry.oracle.parameters, where=where):
            if role not in FIXTURE_ROLES:
                raise WorkloadCatalogError(
                    f"{where}: the oracle may bind fixture roles only, not {role!r}"
                )


def _roles_in(*, value: object, where: str) -> Iterator[str]:
    """Every role named anywhere inside one JSON value."""
    if isinstance(value, Mapping):
        if "role" in value:
            role = value["role"]
            if len(value) != 1 or not isinstance(role, str):
                raise WorkloadCatalogError(
                    f'{where}: a role is written {{"role": "<name>"}}, alone'
                )
            yield role
            return
        for item in value.values():
            yield from _roles_in(value=item, where=where)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _roles_in(value=item, where=where)


def _check_http(*, entry: WorkloadEntry, where: str) -> None:
    """The method is a read's, and path values fill exactly the route's slots."""
    if entry.method not in _HTTP_METHODS:
        raise WorkloadCatalogError(f"{where}: unsupported method {entry.method!r}")
    route = entry.route or ""
    if not route.startswith("/"):
        raise WorkloadCatalogError(f"{where}: a route starts with /")
    slots = set(_ROUTE_PARAMETER.findall(route))
    if slots != set(entry.path):
        raise WorkloadCatalogError(
            f"{where}: path values {sorted(entry.path)} do not fill {route}"
        )
    if entry.pattern_id.startswith("operation."):
        name = entry.pattern_id.removeprefix("operation.").split(":", 1)[0]
        if (
            entry.method != "POST"
            or route != _OPERATION_ROUTE
            or entry.path != {"name": name}
        ):
            raise WorkloadCatalogError(
                f"{where}: an operation entry is POST {_OPERATION_ROUTE} "
                f"with name {name!r}"
            )


def _check_entries(*, entries: list[WorkloadEntry]) -> None:
    """IDs are unique across files and every next page names a first page."""
    by_id: dict[str, WorkloadEntry] = {}
    for entry in entries:
        if entry.pattern_id in by_id:
            raise WorkloadCatalogError(f"duplicate pattern ID {entry.pattern_id!r}")
        by_id[entry.pattern_id] = entry
    for entry in entries:
        if entry.next_page_of is None:
            continue
        first = by_id.get(entry.next_page_of)
        if first is None:
            raise WorkloadCatalogError(
                f"{entry.pattern_id}: next_page_of {entry.next_page_of!r} is not"
                " in the catalog"
            )
        if first.kind is not entry.kind:
            raise WorkloadCatalogError(
                f"{entry.pattern_id}: a next page has its first page's kind"
            )


def _parse_known_violations(
    *, raw: object, known_ids: frozenset[str]
) -> tuple[KnownViolation, ...]:
    """Validate ``known_violations.json``: pattern ID -> ticket and gates per pair."""
    where = KNOWN_VIOLATIONS_FILE
    violations = []
    for pattern_id, value in _object(value=raw, where=where).items():
        here = f"{where} ({pattern_id})"
        if pattern_id not in known_ids:
            raise WorkloadCatalogError(f"{here}: not a catalog pattern ID")
        fields = _object(value=value, where=here)
        if set(fields) != {"ticket", "pairs"}:
            raise WorkloadCatalogError(f"{here}: expected exactly ticket and pairs")
        pairs = _object(value=fields["pairs"], where=f"{here}.pairs")
        if not pairs:
            raise WorkloadCatalogError(f"{here}: lists no pair")
        gates: dict[Pair, tuple[Gate, ...]] = {}
        for pair_name, raw_gates in pairs.items():
            if pair_name not in Pair:
                raise WorkloadCatalogError(f"{here}: unknown pair {pair_name!r}")
            pair = Pair(pair_name)
            names = _strings(value=raw_gates, where=f"{here}.pairs.{pair_name}")
            if not names or len(set(names)) != len(names):
                raise WorkloadCatalogError(f"{here}: {pair_name} needs distinct gates")
            if not set(names) <= _GATES_BY_PAIR[pair]:
                raise WorkloadCatalogError(
                    f"{here}: {pair_name} runs only "
                    f"{', '.join(sorted(_GATES_BY_PAIR[pair]))}"
                )
            gates[pair] = tuple(Gate(name) for name in names)
        violations.append(
            KnownViolation(
                pattern_id=pattern_id,
                ticket=_string(value=fields["ticket"], where=f"{here}.ticket"),
                gates=gates,
            )
        )
    return tuple(violations)


def _gate(*, sql: object, parameters: object, where: str) -> str:
    """Run the sandbox gate as the executor does; return the statement hash."""
    statement = _string(value=sql, where=f"{where}.sql")
    bound = _array(value=parameters, where=f"{where}.parameters")
    try:
        validated = validate_sql(statement)
    except SandboxRejection as rejection:
        raise WorkloadCatalogError(
            f"{where}: the sandbox gate refuses the SQL: {rejection}"
        ) from rejection
    if validated.parameter_count != len(bound):
        raise WorkloadCatalogError(
            f"{where}: the SQL binds {validated.parameter_count} parameter(s),"
            f" the entry supplies {len(bound)}"
        )
    return validated.query_hash


def _oracle(*, value: object, where: str) -> Oracle:
    """An oracle is gated SQL with its parameters."""
    fields = _object(value=value, where=where)
    if set(fields) != {"sql", "parameters"}:
        raise WorkloadCatalogError(f"{where}: expected exactly sql and parameters")
    _gate(sql=fields["sql"], parameters=fields["parameters"], where=where)
    return Oracle(
        sql=_string(value=fields["sql"], where=f"{where}.sql"),
        parameters=tuple(_array(value=fields["parameters"], where=where)),
    )


def _options(*, value: object, where: str) -> Mapping[str, object]:
    """Execution options outside the statement."""
    options = _object(value=value, where=where)
    unknown = set(options) - _OPTION_KEYS
    if unknown:
        raise WorkloadCatalogError(
            f"{where}: unknown option(s): {', '.join(sorted(unknown))}"
        )
    return options


def _object(*, value: object, where: str) -> dict[str, object]:
    """A JSON object."""
    if not isinstance(value, dict):
        raise WorkloadCatalogError(f"{where}: expected an object")
    return value


def _array(*, value: object, where: str) -> list[object]:
    """A JSON array."""
    if not isinstance(value, list):
        raise WorkloadCatalogError(f"{where}: expected an array")
    return value


def _string(*, value: object, where: str) -> str:
    """A non-empty JSON string."""
    if not isinstance(value, str) or not value:
        raise WorkloadCatalogError(f"{where}: expected a non-empty string")
    return value


def _strings(*, value: object, where: str) -> tuple[str, ...]:
    """An array of non-empty strings."""
    return tuple(
        _string(value=item, where=where) for item in _array(value=value, where=where)
    )


def _optional_string(
    *, fields: Mapping[str, object], key: str, where: str
) -> str | None:
    """A non-empty string field, or None when absent."""
    if key not in fields:
        return None
    return _string(value=fields[key], where=f"{where}.{key}")


def _optional_positive_int(
    *, fields: Mapping[str, object], key: str, where: str
) -> int | None:
    """A positive integer field, or None when absent."""
    if key not in fields:
        return None
    value = fields[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise WorkloadCatalogError(f"{where}.{key}: expected a positive integer")
    return value
