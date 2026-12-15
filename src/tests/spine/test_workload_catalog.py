"""Database-free proofs for the read workload catalog loader (D180, design §7).

The growth harness trusts the catalog completely: it runs what the entries
say, binds what their roles name and compares against what their oracles
return. So every malformed entry must be refused when the catalog loads, and
the shipped files must load cleanly.
"""

from collections.abc import Callable
import json
from pathlib import Path

import pytest

from rememberstack.spine.query_space.workload.loader import EntryKind
from rememberstack.spine.query_space.workload.loader import Expectation
from rememberstack.spine.query_space.workload.loader import Gate
from rememberstack.spine.query_space.workload.loader import load_catalog
from rememberstack.spine.query_space.workload.loader import Pair
from rememberstack.spine.query_space.workload.loader import WorkloadCatalogError
from rememberstack.surfaces.query_sandbox.examples import EXAMPLE_QUERIES
from rememberstack.surfaces.query_sandbox.grammar import validate_sql

_LIST_SQL = (
    "SELECT doc_id, first_seen_at AS sort_key FROM documents_live"
    " ORDER BY first_seen_at DESC, doc_id DESC LIMIT 51"
)
_NEXT_SQL = (
    "SELECT doc_id, first_seen_at AS sort_key FROM documents_live"
    " WHERE (first_seen_at, doc_id) < ($1::timestamptz, $2::uuid)"
    " ORDER BY first_seen_at DESC, doc_id DESC LIMIT 51"
)
_ORACLE_SQL = (
    "SELECT doc_id FROM documents_live"
    " ORDER BY first_seen_at DESC, doc_id DESC LIMIT 101"
)

Entries = list[dict[str, object]]


def _valid_engine() -> Entries:
    """One entry of each kind and both kinds of next page."""
    return [
        {
            "id": "example.documents_list",
            "kind": "sql",
            "sql": _LIST_SQL,
            "parameters": [],
            "options": {"max_rows": 51},
            "expect": "more",
        },
        {
            "id": "example.documents_list:page2",
            "kind": "sql",
            "sql": _NEXT_SQL,
            "parameters": [{"role": "after_sort"}, {"role": "after_id"}],
            "next_page_of": "example.documents_list",
            "page_by": "doc_id",
            "page_size": 50,
            "expect": "rows",
        },
        {
            "id": "operation.facts_context:at",
            "kind": "http",
            "method": "POST",
            "route": "/operations/{name}",
            "path": {"name": "facts_context"},
            "body": {
                "query": "Who owns the invoice exporter?",
                "entity_ids": [{"role": "hub_entity"}],
                "time": {"mode": "at", "at": {"role": "today"}},
            },
            "expect": "rows",
            "boundaries": ["result_budget"],
            "source": ["guides/ask-about-the-past"],
        },
        {
            "id": "api.list_documents:default",
            "kind": "http",
            "method": "GET",
            "route": "/documents",
            "expect": "more",
        },
        {
            "id": "api.list_documents:default:page2",
            "kind": "http",
            "method": "GET",
            "route": "/documents",
            "query": {"cursor": {"role": "next_cursor"}},
            "oracle": {"sql": _ORACLE_SQL, "parameters": []},
            "next_page_of": "api.list_documents:default",
            "page_by": "cursor",
            "page_size": 50,
            "expect": "rows",
        },
        {
            "id": "example.claims_about",
            "kind": "saved_query",
            "saved_query": "examples.claims_about",
            "parameters": [{"role": "hub_entity"}],
            "options": {"max_rows": 20},
            "expect": "rows",
            "not_null": ["claim_id"],
        },
    ]


def _write(
    *,
    directory: Path,
    engine: object,
    console: object = None,
    violations: object = None,
) -> None:
    """Write the three catalog files into ``directory``."""
    files = {
        "engine.json": engine,
        "umc_console.json": [] if console is None else console,
        "known_violations.json": {} if violations is None else violations,
    }
    for name, content in files.items():
        (directory / name).write_text(json.dumps(content), encoding="utf-8")


def test_shipped_catalog_loads_and_hashes_every_statement() -> None:
    """The packaged files validate; each SQL entry carries the executor's hash."""
    catalog = load_catalog()

    assert catalog.entries
    assert catalog.known_violations == ()
    for entry in catalog.entries:
        if entry.kind is EntryKind.SQL:
            assert entry.sql is not None
            assert entry.statement_hash == validate_sql(entry.sql).query_hash
        else:
            assert entry.statement_hash is None


def test_every_shipped_example_saved_query_has_one_entry() -> None:
    """A new shipped example is not done until the catalog runs it (§7.1)."""
    catalog = load_catalog()
    saved = {
        entry.saved_query: entry
        for entry in catalog.entries
        if entry.kind is EntryKind.SAVED_QUERY
    }

    assert set(saved) == {f"examples.{name}" for name in EXAMPLE_QUERIES}
    for name, (_purpose, sql) in EXAMPLE_QUERIES.items():
        entry = saved[f"examples.{name}"]
        assert len(entry.parameters) == validate_sql(sql).parameter_count, name


def test_valid_catalog_loads_into_typed_entries(tmp_path: Path) -> None:
    """Fields, roles and options come through unchanged; violations are typed."""
    _write(
        directory=tmp_path,
        engine=_valid_engine(),
        console=[
            {
                "id": "console.documentSearch:default",
                "kind": "sql",
                "sql": _LIST_SQL,
                "parameters": [],
                "expect": "more",
            }
        ],
        violations={
            "operation.facts_context:at": {
                "ticket": "RS-1",
                "pairs": {"reference": ["growth", "time"], "pull_request": ["growth"]},
            }
        },
    )

    catalog = load_catalog(directory=tmp_path)

    by_id = {entry.pattern_id: entry for entry in catalog.entries}
    assert len(by_id) == 7
    page = by_id["example.documents_list:page2"]
    assert page.next_page_of == "example.documents_list"
    assert (page.page_by, page.page_size) == ("doc_id", 50)
    assert page.parameters == ({"role": "after_sort"}, {"role": "after_id"})
    assert page.statement_hash == validate_sql(_NEXT_SQL).query_hash
    operation = by_id["operation.facts_context:at"]
    assert operation.kind is EntryKind.HTTP
    assert operation.expect is Expectation.ROWS
    assert operation.body is not None
    assert operation.body["time"] == {"mode": "at", "at": {"role": "today"}}
    assert operation.boundaries == ("result_budget",)
    assert operation.source == ("guides/ask-about-the-past",)
    cursor_page = by_id["api.list_documents:default:page2"]
    assert cursor_page.oracle is not None
    assert cursor_page.oracle.sql == _ORACLE_SQL
    saved = by_id["example.claims_about"]
    assert saved.saved_query == "examples.claims_about"
    assert saved.options == {"max_rows": 20}
    assert saved.not_null == ("claim_id",)
    console = by_id["console.documentSearch:default"]
    assert console.statement_hash == by_id["example.documents_list"].statement_hash
    (violation,) = catalog.known_violations
    assert violation.pattern_id == "operation.facts_context:at"
    assert violation.ticket == "RS-1"
    assert violation.gates == {
        Pair.REFERENCE: (Gate.GROWTH, Gate.TIME),
        Pair.PULL_REQUEST: (Gate.GROWTH,),
    }


def _entry(entries: Entries, pattern_id: str) -> dict[str, object]:
    """The entry with this ID, for in-place mutation."""
    return next(entry for entry in entries if entry["id"] == pattern_id)


def _set(pattern_id: str, **fields: object) -> Callable[[Entries], None]:
    """A mutation that sets fields on one entry."""

    def mutate(entries: Entries) -> None:
        _entry(entries, pattern_id).update(fields)

    return mutate


def _drop(pattern_id: str, field: str) -> Callable[[Entries], None]:
    """A mutation that removes one field from one entry."""

    def mutate(entries: Entries) -> None:
        del _entry(entries, pattern_id)[field]

    return mutate


def _duplicate(entries: Entries) -> None:
    """Repeat the first entry."""
    entries.append(dict(entries[0]))


_SQL = "example.documents_list"
_SQL_PAGE = "example.documents_list:page2"
_OPERATION = "operation.facts_context:at"
_HTTP = "api.list_documents:default"
_HTTP_PAGE = "api.list_documents:default:page2"
_SAVED = "example.claims_about"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_set(_SQL, extra=1), "unknown field"),
        (_set(_SAVED, method="GET"), "unknown field"),
        (_set(_SQL, kind="graphql"), "unknown kind"),
        (_drop(_SQL, "parameters"), "missing field"),
        (_drop(_HTTP, "expect"), "missing field"),
        (_set(_SQL, expect="some"), "unknown expect"),
        (_set(_SQL, id="example.Documents-List"), "malformed pattern ID"),
        (_set(_OPERATION, id="operation.unknown_op:at"), "malformed pattern ID"),
        (_set(_HTTP, id="api.list_documents"), "malformed pattern ID"),
        (_duplicate, "duplicate pattern ID"),
        (_set(_SAVED, parameters=[{"role": "hub"}]), "role 'hub'"),
        (_set(_SAVED, parameters=[[{"role": "relation"}, {"role": "x"}]]), "'x'"),
        (
            _set(_OPERATION, body={"time": {"mode": "at", "at": {"role": "nope"}}}),
            "'nope'",
        ),
        (_set(_SAVED, parameters=[{"role": "after_id"}]), "'after_id'"),
        (_set(_HTTP, query={"cursor": {"role": "next_cursor"}}), "'next_cursor'"),
        (
            _set(_SQL_PAGE, parameters=[{"role": "next_cursor"}, {"role": "after_id"}]),
            "'next_cursor'",
        ),
        (_set(_SAVED, parameters=[{"role": "hub_entity", "x": 1}]), "a role is"),
        (_set(_SAVED, parameters=[{"role": 3}]), "a role is"),
        (
            _set(_SQL_PAGE, id="example.other:page2", next_page_of="example.other"),
            "not in the catalog",
        ),
        (_set(_SQL_PAGE, next_page_of=_SAVED), "first page's ID"),
        (_set(_SQL_PAGE, id="example.page_two"), "end in :page2"),
        (_drop(_SQL_PAGE, "page_size"), "needs next_page_of, page_by and page_size"),
        (_set(_SQL_PAGE, page_size=0), "positive integer"),
        (_set(_SQL_PAGE, page_by="cursor"), "pages by cursor"),
        (_set(_HTTP_PAGE, page_by="doc_id"), "pages by cursor"),
        (_drop(_HTTP_PAGE, "oracle"), "carry an oracle"),
        (_set(_HTTP, oracle={"sql": _ORACLE_SQL, "parameters": []}), "oracle"),
        (_set(_SQL, sql="DELETE FROM documents_live"), "sandbox gate refuses"),
        (_set(_SQL, sql="SELECT * FROM pg_catalog.pg_class"), "sandbox gate refuses"),
        (_set(_SQL, parameters=["unused"]), "binds 0 parameter"),
        (
            _set(
                _HTTP_PAGE,
                oracle={"sql": "DROP TABLE documents_live", "parameters": []},
            ),
            "sandbox gate refuses",
        ),
        (
            _set(_HTTP_PAGE, oracle={"sql": _ORACLE_SQL, "parameters": [1]}),
            "binds 0 parameter",
        ),
        (
            _set(
                _HTTP_PAGE,
                oracle={
                    "sql": _ORACLE_SQL.replace("LIMIT 101", "LIMIT $1"),
                    "parameters": [{"role": "next_cursor"}],
                },
            ),
            "fixture roles only",
        ),
        (_set(_HTTP_PAGE, oracle={"sql": _ORACLE_SQL}), "exactly sql and parameters"),
        (_set(_HTTP, method="DELETE"), "unsupported method"),
        (_set(_HTTP, route="documents"), "starts with /"),
        (_set(_HTTP, path={"doc_id": "x"}), "do not fill"),
        (_set(_OPERATION, path={}), "do not fill"),
        (_set(_OPERATION, path={"name": "combined_context"}), "an operation entry"),
        (_set(_OPERATION, method="GET"), "an operation entry"),
        (_set(_SAVED, options={"statement_timeout_ms": 10}), "unknown option"),
        (_set(_SAVED, saved_query="claims_about"), "<namespace>.<name>"),
        (_set(_SQL, boundaries="row_cap"), "expected an array"),
        (_set(_SQL, source=[""]), "non-empty string"),
    ],
)
def test_malformed_entries_are_refused(
    tmp_path: Path, mutate: Callable[[Entries], None], message: str
) -> None:
    """Each validation failure names what is wrong instead of loading."""
    entries = _valid_engine()
    mutate(entries)
    _write(directory=tmp_path, engine=entries)

    with pytest.raises(WorkloadCatalogError, match=message):
        load_catalog(directory=tmp_path)


def test_console_entries_are_validated_like_engine_entries(tmp_path: Path) -> None:
    """The console's copy gets no lighter checks, and shares one ID space."""
    console = [dict(_valid_engine()[0])]
    _write(directory=tmp_path, engine=_valid_engine(), console=console)

    with pytest.raises(WorkloadCatalogError, match="duplicate pattern ID"):
        load_catalog(directory=tmp_path)

    _write(directory=tmp_path, engine=_valid_engine(), console={"entries": []})
    with pytest.raises(WorkloadCatalogError, match="umc_console.json: expected"):
        load_catalog(directory=tmp_path)


def test_invalid_json_is_refused(tmp_path: Path) -> None:
    """A file that does not parse names itself."""
    _write(directory=tmp_path, engine=_valid_engine())
    (tmp_path / "known_violations.json").write_text("{", encoding="utf-8")

    with pytest.raises(WorkloadCatalogError, match="known_violations.json: invalid"):
        load_catalog(directory=tmp_path)


@pytest.mark.parametrize(
    ("violations", "message"),
    [
        ([], "expected an object"),
        (
            {"example.missing": {"ticket": "RS-1", "pairs": {"reference": ["growth"]}}},
            "not a catalog pattern ID",
        ),
        ({_SQL: {"ticket": "RS-1"}}, "exactly ticket and pairs"),
        (
            {_SQL: {"ticket": "RS-1", "pairs": {"reference": ["growth"]}, "x": 1}},
            "exactly ticket and pairs",
        ),
        ({_SQL: {"ticket": "", "pairs": {"reference": ["growth"]}}}, "non-empty"),
        ({_SQL: {"ticket": "RS-1", "pairs": {}}}, "lists no pair"),
        ({_SQL: {"ticket": "RS-1", "pairs": {"nightly": ["growth"]}}}, "unknown pair"),
        ({_SQL: {"ticket": "RS-1", "pairs": {"reference": []}}}, "distinct gates"),
        (
            {_SQL: {"ticket": "RS-1", "pairs": {"reference": ["growth", "growth"]}}},
            "distinct gates",
        ),
        (
            {_SQL: {"ticket": "RS-1", "pairs": {"reference": ["speed"]}}},
            "runs only growth, time",
        ),
        (
            {_SQL: {"ticket": "RS-1", "pairs": {"pull_request": ["time"]}}},
            "runs only growth",
        ),
    ],
)
def test_malformed_known_violations_are_refused(
    tmp_path: Path, violations: object, message: str
) -> None:
    """Known violations name catalog patterns, a ticket and real pair gates."""
    _write(directory=tmp_path, engine=_valid_engine(), violations=violations)

    with pytest.raises(WorkloadCatalogError, match=message):
        load_catalog(directory=tmp_path)


def test_source_mode_console_patterns_pair_every_document_read() -> None:
    """Every documentSearch pattern and document detail has a source-safe twin."""
    catalog = load_catalog()
    by_id = {entry.pattern_id: entry for entry in catalog.entries}

    full_doc_variants = {
        entry.pattern_id.removeprefix("console.documentSearch:")
        for entry in catalog.entries
        if entry.pattern_id.startswith("console.documentSearch:")
        and not entry.pattern_id.startswith("console.documentSearch:sources:")
    }
    source_doc_variants = {
        entry.pattern_id.removeprefix("console.documentSearch:sources:")
        for entry in catalog.entries
        if entry.pattern_id.startswith("console.documentSearch:sources:")
    }
    assert full_doc_variants
    assert source_doc_variants == full_doc_variants
    assert "console.itemDetail:document:sources" in by_id
    detail = by_id["console.itemDetail:document:sources"]
    assert detail.expect is Expectation.ITEM
    assert detail.sql is not None
    assert "claims_live" not in detail.sql
    assert "evidence_lineage" not in detail.sql
    assert "entity_document_mentions" not in detail.sql
    assert "facts_visible_history" not in detail.sql
