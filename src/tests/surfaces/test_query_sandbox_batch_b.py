"""Batch B proofs: the SQL sandbox — grammar gate, executor, roles, discovery.

Layout mirrors the design's gates: §4.1 grammar batteries (pure), the §4.1
SRF rewrite invariants (pure), §9.5 tenancy sentinels under the REAL query
role (DB), §9.6 resource-enforcement essentials (DB + mapped fakes), §4.4
QueryResult honesty (DB), §3.1 discovery (pure), and the 10k-AST fuzz (pure,
seeded, deterministic).
"""

from collections.abc import Callable
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
import random
from typing import cast
from uuid import UUID

from alembic import command
from alembic.config import Config
from pglast import parse_sql
from pglast.ast import SelectStmt
import psycopg
from pydantic import ValidationError
import pytest
from sqlalchemy.engine import make_url

from rememberstack.spine.query_space import load_manifest
from rememberstack.spine.query_space import VIEW_CONTRACTS
from rememberstack.spine.settings import load_database_settings
from rememberstack.surfaces.query_sandbox.audit import AuditTrail
from rememberstack.surfaces.query_sandbox.audit import KillSwitches
from rememberstack.surfaces.query_sandbox.discovery import describe_query_space
from rememberstack.surfaces.query_sandbox.discovery import search_query_space
from rememberstack.surfaces.query_sandbox.discovery import TWO_LAYER_HEADLINE_FULL
from rememberstack.surfaces.query_sandbox.errors import QueryErrorCode
from rememberstack.surfaces.query_sandbox.errors import SandboxRejection
from rememberstack.surfaces.query_sandbox.examples import EXAMPLE_QUERIES
from rememberstack.surfaces.query_sandbox.executor import QuerySandboxExecutor
from rememberstack.surfaces.query_sandbox.grammar import PUBLIC_SCALAR_FUNCTION_NAMES
from rememberstack.surfaces.query_sandbox.grammar import PUBLIC_SRF_NAMES
from rememberstack.surfaces.query_sandbox.grammar import validate_sql
from rememberstack.surfaces.query_sandbox.grammar import view_reference_count
from rememberstack.surfaces.query_sandbox.grammar import VIEW_REFERENCES_MAX
from rememberstack.surfaces.query_sandbox.limits import LimitTier
from rememberstack.surfaces.query_sandbox.limits import TIER_LIMITS
from tests.database_reset import reset_database

_ROOT = Path(__file__).parents[3]
_DEPLOYMENT = UUID("5b000000-0000-0000-0000-00000000000b")
_QUERY_ROLE_PASSWORD = "batch-b-proofs"


def _database_url() -> str:
    try:
        return load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for Batch B proofs")


@pytest.fixture(scope="module")
def migrated(request: pytest.FixtureRequest) -> Iterator[str]:
    """Head-migrated database plus a password-bearing query role."""
    database_url = _database_url()
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    with psycopg.connect(_psycopg_url(database_url), autocommit=True) as connection:
        role = _query_role(database_url)
        connection.execute(
            f"ALTER ROLE {role} PASSWORD '{_QUERY_ROLE_PASSWORD}'".encode()
        )
        # lets the superuser SET ROLE for probes
        connection.execute(f"GRANT {role} TO CURRENT_USER".encode())
    yield database_url


def _psycopg_url(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://")


def _query_role(database_url: str) -> str:
    """The deployment-scoped login for this database."""
    from rememberstack.spine.migrations.versions.p9_02_0023_query_space_roles import (
        query_role_name,
    )

    database = make_url(database_url).database or ""
    return query_role_name(database)


def _as_query_role(database_url: str) -> psycopg.Connection:
    base = _psycopg_url(database_url)
    prefix, _, tail = base.partition("://")
    _, _, hostpart = tail.partition("@")
    role = _query_role(database_url)
    return psycopg.connect(f"{prefix}://{role}:{_QUERY_ROLE_PASSWORD}@{hostpart}")


# --- §4.1 grammar batteries -------------------------------------------------

_ACCEPTED = (
    "SELECT fact_id, evidence_count FROM facts_current WHERE fact_kind = $1",
    "SELECT count(*) FROM claims_live",
    "SELECT c.claim_text FROM claims_live c JOIN claim_occurrences_live o"
    " ON o.claim_id = c.claim_id",
    "SELECT DISTINCT predicate FROM facts_current ORDER BY predicate",
    "SELECT DISTINCT ON (fact_kind) fact_kind, fact_id FROM facts_current"
    " ORDER BY fact_kind, fact_id",
    "SELECT count(*) FILTER (WHERE stance = 'supports') FROM evidence_lineage",
    "SELECT claim_text FROM claims_live WHERE claim_text ~* $1",
    "SELECT regexp_replace(claim_text, $1, $2) FROM claims_live",
    "SELECT jsonb_build_object('n', count(*)) FROM documents_live",
    "SELECT rank() OVER (ORDER BY evidence_count DESC) FROM facts_current",
    "VALUES (1), (2)",
    "SELECT claim_id FROM claims_live UNION SELECT claim_id"
    " FROM claims_visible_history",
    "SELECT CAST(claim_id AS text) FROM claims_live",
)

_REJECTED = (
    ("DELETE FROM claims", QueryErrorCode.STATEMENT_NOT_ALLOWED),
    ("UPDATE claims SET claim_text = 'x'", QueryErrorCode.STATEMENT_NOT_ALLOWED),
    ("INSERT INTO claims VALUES (1)", QueryErrorCode.STATEMENT_NOT_ALLOWED),
    ("SELECT 1; SELECT 2", QueryErrorCode.MULTIPLE_STATEMENTS),
    ("SELECT * FROM claims", QueryErrorCode.RELATION_NOT_ALLOWED),
    ("SELECT * FROM public.documents", QueryErrorCode.RELATION_NOT_ALLOWED),
    ("SELECT * FROM pg_catalog.pg_tables", QueryErrorCode.RELATION_NOT_ALLOWED),
    ("SELECT * FROM v_memory_entity_survivor", QueryErrorCode.RELATION_NOT_ALLOWED),
    ("SELECT pg_sleep(1)", QueryErrorCode.FUNCTION_NOT_ALLOWED),
    ("SELECT pg_read_file('x')", QueryErrorCode.FUNCTION_NOT_ALLOWED),
    ("SELECT version()", QueryErrorCode.FUNCTION_NOT_ALLOWED),
    ("SELECT set_config('a', 'b', false)", QueryErrorCode.FUNCTION_NOT_ALLOWED),
    ("SELECT nextval('some_seq')", QueryErrorCode.FUNCTION_NOT_ALLOWED),
    ("COPY facts_current TO STDOUT", QueryErrorCode.STATEMENT_NOT_ALLOWED),
    ("SELECT claim_id INTO tmp FROM claims_live", QueryErrorCode.STATEMENT_NOT_ALLOWED),
    (
        "SELECT claim_id FROM claims_live FOR UPDATE",
        QueryErrorCode.STATEMENT_NOT_ALLOWED,
    ),
    (
        "SELECT claim_id FROM claims_live TABLESAMPLE BERNOULLI (10)",
        QueryErrorCode.STATEMENT_NOT_ALLOWED,
    ),
    (
        "WITH facts_current AS (SELECT 1) SELECT * FROM facts_current",
        QueryErrorCode.RELATION_NOT_ALLOWED,
    ),
    (
        "WITH x AS (DELETE FROM claims RETURNING claim_id) SELECT * FROM x",
        QueryErrorCode.STATEMENT_NOT_ALLOWED,
    ),
    ("SELECT claim_id::regclass FROM claims_live", QueryErrorCode.OPERATOR_NOT_ALLOWED),
)


def test_table_syntax_is_select_star_and_obeys_the_relation_allowlist() -> None:
    """`TABLE v` parses to `SELECT * FROM v`, so the gate treats it as such."""
    assert validate_sql("TABLE facts_current").referenced_views == ("facts_current",)
    with pytest.raises(SandboxRejection) as caught:
        validate_sql("TABLE claims")
    assert caught.value.code == QueryErrorCode.RELATION_NOT_ALLOWED


@pytest.mark.parametrize("sql", _ACCEPTED)
def test_grammar_accepts_the_allowed_surface(sql: str) -> None:
    validated = validate_sql(sql)
    assert validated.query_hash


@pytest.mark.parametrize(("sql", "code"), _REJECTED)
def test_grammar_rejects_with_the_bound_code(sql: str, code: QueryErrorCode) -> None:
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(sql)
    assert caught.value.code == code


_RECURSIVE_OK = (
    "WITH RECURSIVE walk AS ("
    " SELECT subject_entity_id AS entity_id, 0 AS depth FROM graph_edges_current"
    " UNION ALL"
    " SELECT g.object_entity_id, w.depth + 1 FROM walk w"
    " JOIN graph_edges_current g ON g.subject_entity_id = w.entity_id"
    " WHERE w.depth < 4)"
    " SELECT * FROM walk"
)

_RECURSIVE_REJECTED = (
    # No depth bound at all.
    "WITH RECURSIVE walk AS (SELECT 0 AS depth UNION ALL"
    " SELECT depth + 1 FROM walk) SELECT * FROM walk",
    # Bound above the cap.
    "WITH RECURSIVE walk AS (SELECT 0 AS depth UNION ALL"
    " SELECT depth + 1 FROM walk WHERE depth < 99) SELECT * FROM walk",
    # OR around the bound.
    "WITH RECURSIVE walk AS (SELECT 0 AS depth UNION ALL"
    " SELECT depth + 1 FROM walk WHERE depth < 4 OR true) SELECT * FROM walk",
    # Non-unit increment.
    "WITH RECURSIVE walk AS (SELECT 0 AS depth UNION ALL"
    " SELECT depth + 2 FROM walk WHERE depth < 4) SELECT * FROM walk",
    # Anchor does not initialize depth to zero.
    "WITH RECURSIVE walk AS (SELECT 5 AS depth UNION ALL"
    " SELECT depth + 1 FROM walk WHERE depth < 4) SELECT * FROM walk",
    # A second CTE beside the recursive one.
    "WITH RECURSIVE walk AS (SELECT 0 AS depth UNION ALL"
    " SELECT depth + 1 FROM walk WHERE depth < 4),"
    " other AS (SELECT 1) SELECT * FROM walk",
)


def test_recursive_template_accepts_the_bound_shape() -> None:
    assert validate_sql(_RECURSIVE_OK).is_recursive


@pytest.mark.parametrize("sql", _RECURSIVE_REJECTED)
def test_recursive_template_rejects_every_deviation(sql: str) -> None:
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(sql)
    assert caught.value.code == QueryErrorCode.UNBOUNDED_RECURSION


def test_srf_rewrite_materializes_each_invocation_once() -> None:
    validated = validate_sql("SELECT * FROM semantic_claims($1, 20) sc")
    assert validated.rewritten
    assert validated.sql.count("MATERIALIZED") == 1
    assert validated.srf_invocations == 1

    nested = validate_sql(
        "WITH hits AS (SELECT * FROM semantic_claims($1, 20))"
        " SELECT h.claim_id FROM hits h"
        " JOIN claims_live c ON c.claim_id = h.claim_id"
    )
    assert nested.sql.count("MATERIALIZED") == 1
    assert "__srf_0" in nested.sql


@pytest.mark.parametrize(
    "sql",
    (
        "SELECT claim_id FROM claims_live WHERE claim_id IN"
        " (SELECT claim_id FROM semantic_claims($1))",
        "SELECT 1 FROM claims_live WHERE EXISTS (SELECT 1 FROM semantic_claims($1))",
        "SELECT * FROM (SELECT * FROM semantic_claims($1)) x",
        "SELECT claim_id FROM semantic_claims($1) UNION ALL"
        " SELECT claim_id FROM claims_live",
        "SELECT * FROM claims_live c, LATERAL semantic_claims(c.claim_text) s",
    ),
)
def test_srf_placement_rejections(sql: str) -> None:
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(sql)
    assert caught.value.code == QueryErrorCode.FUNCTION_PLACEMENT_NOT_ALLOWED


def test_srf_invocation_cap() -> None:
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(
            "SELECT * FROM semantic_claims($1), lexical_claims($2),"
            " semantic_chunks($3), lexical_chunks($4)"
        )
    assert caught.value.code == QueryErrorCode.QUOTA_EXCEEDED


def _select(sql: str) -> SelectStmt:
    statement = parse_sql(sql)[0].stmt
    assert isinstance(statement, SelectStmt)
    return statement


def _views(count: int) -> str:
    """``count`` comma-joined references to one small view."""
    return ", ".join(f"documents_live AS d{index}" for index in range(count))


def test_view_reference_cap() -> None:
    """§4.3: planner memory grows with the views joined, so the gate caps them."""
    validate_sql(f"SELECT 1 FROM {_views(VIEW_REFERENCES_MAX)}")
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(f"SELECT 1 FROM {_views(VIEW_REFERENCES_MAX + 1)}")
    assert caught.value.code == QueryErrorCode.QUOTA_EXCEEDED
    assert str(VIEW_REFERENCES_MAX) in caught.value.message


@pytest.mark.parametrize("materialized", ("", "MATERIALIZED ", "NOT MATERIALIZED "))
def test_a_cte_counts_its_views_at_each_reference(materialized: str) -> None:
    """The planner may inline a CTE at every reference, so each one counts."""
    half = VIEW_REFERENCES_MAX // 2
    within = f"WITH wide AS {materialized}(SELECT 1 FROM {_views(half)})"
    validate_sql(f"{within} SELECT 1 FROM wide AS a, wide AS b")
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(f"{within} SELECT 1 FROM wide AS a, wide AS b, wide AS c")
    assert caught.value.code == QueryErrorCode.QUOTA_EXCEEDED


def test_view_references_count_nested_ctes_subqueries_and_recursion() -> None:
    """Nested CTEs expand at their references; a recursive self-reference adds
    nothing; subqueries and set-operation arms count like any FROM item."""
    for sql, expected in (
        ("SELECT 1 FROM documents_live", 1),
        (
            "SELECT 1 FROM documents_live WHERE EXISTS"
            " (SELECT 1 FROM claims_live) UNION ALL SELECT 1 FROM claims_live",
            4,  # an EXISTS counts twice
        ),
        (
            "WITH a AS (SELECT 1 FROM documents_live, claims_live),"
            " b AS (SELECT 1 FROM a AS x, a AS y) SELECT 1 FROM b AS p, b AS q",
            8,
        ),
        (
            "SELECT 1 FROM (WITH inner_cte AS (SELECT 1 FROM claims_live)"
            " SELECT 1 FROM inner_cte AS i, inner_cte AS j) AS nested",
            2,
        ),
        # The recursive query from the query-space reference page.
        (
            "WITH RECURSIVE reach AS ("
            " SELECT object_entity_id AS entity_id, 0 AS depth"
            " FROM graph_edges_current WHERE subject_entity_id = $1::uuid"
            " UNION"
            " SELECT e.object_entity_id, r.depth + 1"
            " FROM reach AS r"
            " JOIN graph_edges_current AS e ON e.subject_entity_id = r.entity_id"
            " WHERE r.depth < 3"
            ") SELECT DISTINCT entity_id FROM reach",
            2,
        ),
    ):
        validate_sql(sql)
        assert view_reference_count(_select(sql)) == expected, sql


def test_a_cte_only_an_unused_sibling_reads_still_counts() -> None:
    """PostgreSQL plans a materialized CTE as soon as anything references it,
    even a sibling CTE that is itself never used."""
    sql = (
        f"WITH wide AS MATERIALIZED (SELECT 1 FROM {_views(VIEW_REFERENCES_MAX + 1)}),"
        " unused AS (SELECT 1 FROM wide) SELECT 1"
    )
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(sql)
    assert caught.value.code == QueryErrorCode.QUOTA_EXCEEDED
    # `e` is inlined at its three references, copying the nested `w` with it,
    # so `w`'s view counts three times.
    nested = (
        "WITH e AS NOT MATERIALIZED (SELECT 1 FROM (WITH w AS MATERIALIZED"
        " (SELECT 1 FROM documents_live), u AS (SELECT 1 FROM w) SELECT 1) AS s)"
        " SELECT 1 FROM e AS e1, e AS e2, e AS e3"
    )
    assert view_reference_count(_select(nested)) == 3
    # PostgreSQL rewrites, and an inlined parent copies, even an unreferenced
    # CTE's views.
    unused = (
        "WITH e AS NOT MATERIALIZED (SELECT 1 FROM (WITH unused AS"
        " (SELECT 1 FROM documents_live) SELECT 1) AS s)"
        " SELECT 1 FROM e AS e1, e AS e2"
    )
    assert view_reference_count(_select(unused)) == 2


def test_a_cte_name_is_defined_once() -> None:
    """One name, one CTE, at every nesting level: the count resolves names."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(
            "WITH a AS (SELECT 1 FROM claims_live)"
            " SELECT 1 FROM a, (WITH a AS (SELECT 1) SELECT 1 FROM a) AS s"
        )
    assert caught.value.code == QueryErrorCode.RELATION_NOT_ALLOWED
    assert "defined twice" in caught.value.message


def test_operands_parse_analysis_copies_count_once_per_copy() -> None:
    """BETWEEN copies its operands and IN copies its left operand per element;
    `(subquery).*` copies the subquery per column, so it is refused."""
    one = "(SELECT 1 FROM documents_live LIMIT 1)"
    for sql, expected in (
        (f"SELECT 1 WHERE {one} BETWEEN 1 AND 2", 2),
        (f"SELECT 1 WHERE {one} NOT BETWEEN 1 AND {one}", 3),
        (f"SELECT 1 WHERE {one} BETWEEN SYMMETRIC {one} AND 2", 6),
        (f"SELECT 1 WHERE {one} IN (1, 2, 3)", 3),
        (f"SELECT 1 WHERE 1 IN ({one}, 2, 3)", 1),
    ):
        assert view_reference_count(_select(sql)) == expected, sql
    for sql in (
        "SELECT (SELECT d FROM documents_live AS d LIMIT 1).*",
        "SELECT (ARRAY[ROW(1, 2)])[(SELECT 1 FROM documents_live LIMIT 1)].*",
    ):
        with pytest.raises(SandboxRejection) as caught:
            validate_sql(sql)
        assert caught.value.code == QueryErrorCode.STATEMENT_NOT_ALLOWED, sql


def test_a_correlated_exists_counts_twice() -> None:
    """PostgreSQL plans an EXISTS twice: as itself and as a hashed IN."""
    sql = (
        "SELECT 1 FROM documents_live AS d WHERE EXISTS"
        " (SELECT 1 FROM claims_live AS c WHERE c.doc_id = d.doc_id AND EXISTS"
        " (SELECT 1 FROM facts_current))"
    )
    assert view_reference_count(_select(sql)) == 1 + 2 + 4


def test_a_view_subquery_in_a_pulled_up_select_list_is_refused() -> None:
    """A FROM subquery or CTE body is pulled up into its parent, which copies
    each output expression to every use, so a view-reading subquery there is
    refused; a LATERAL join reads it once, and the top-level select list is
    not copied."""
    one = "(SELECT 1 FROM documents_live LIMIT 1)"
    for sql in (
        f"SELECT s.x, s.x FROM (SELECT {one} AS x) AS s",
        f"WITH t AS (SELECT {one} AS x) SELECT x, x FROM t",
        f"SELECT s.x FROM (SELECT 1 AS x UNION ALL SELECT {one}) AS s",
    ):
        with pytest.raises(SandboxRejection) as caught:
            validate_sql(sql)
        assert caught.value.code == QueryErrorCode.STATEMENT_NOT_ALLOWED, sql
        assert "LATERAL" in caught.value.message
    validate_sql(f"SELECT {one} AS x")
    validate_sql(
        "SELECT d.doc_id, c.n FROM documents_live AS d LEFT JOIN LATERAL"
        " (SELECT count(*) AS n FROM claims_live AS c WHERE c.doc_id = d.doc_id)"
        " AS c ON true"
    )


def test_a_long_cte_chain_is_counted_without_recursing() -> None:
    """A chain of CTEs, each reading the one before, is a normal statement."""
    chain = ["c0 AS (SELECT 1 AS n FROM documents_live)"] + [
        f"c{index} AS (SELECT n FROM c{index - 1})" for index in range(1, 2000)
    ]
    sql = "WITH " + ", ".join(chain) + " SELECT n FROM c1999"
    validate_sql(sql)
    assert view_reference_count(_select(sql)) == 1


def test_the_shipped_examples_fit_well_inside_the_view_cap() -> None:
    """The cap leaves room to compose: every shipped example uses at most half."""
    for name, (_, sql) in EXAMPLE_QUERIES.items():
        assert view_reference_count(_select(sql)) <= VIEW_REFERENCES_MAX // 2, name


# --- §9.5 tenancy sentinels under the real query role -----------------------


def test_query_role_reads_memory_v1_and_nothing_else(migrated: str) -> None:
    with _as_query_role(migrated) as connection:
        rows = connection.execute("SELECT count(*) FROM memory_v1.documents_live")
        assert rows.fetchone() is not None
        for denied in (
            "SELECT count(*) FROM public.documents",
            "SELECT count(*) FROM public.claims",
            "SELECT count(*) FROM public.v_memory_entity_survivor",
            "SELECT count(*) FROM public.v_memory_mention_current_content",
            "SELECT count(*) FROM public.v_memory_page_citation_visible",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(denied)
            connection.rollback()


def test_query_role_search_path_defaults_to_memory_v1(migrated: str) -> None:
    with _as_query_role(migrated) as connection:
        row = connection.execute("SHOW search_path").fetchone()
        assert row is not None and "memory_v1" in row[0]
        unqualified = connection.execute("SELECT count(*) FROM documents_live")
        assert unqualified.fetchone() is not None


def test_query_role_cannot_write(migrated: str) -> None:
    """Writes die twice over: the role holds no privilege, and its sessions
    default to read-only transactions (migration-pinned)."""
    with _as_query_role(migrated) as connection:
        with pytest.raises(
            (
                psycopg.errors.InsufficientPrivilege,
                psycopg.errors.ReadOnlySqlTransaction,
            )
        ):
            connection.execute("CREATE TABLE smuggled (x int)")
        connection.rollback()


def test_query_role_settings_are_pinned_by_the_migration(migrated: str) -> None:
    """The privileged caps live on the role, not in per-request SET LOCAL."""
    with _as_query_role(migrated) as connection:
        settings = {
            name: connection.execute(f"SHOW {name}").fetchone()[0]  # type: ignore[index]
            for name in (
                "temp_file_limit",
                "max_parallel_workers_per_gather",
                "default_transaction_read_only",
            )
        }
    assert settings["temp_file_limit"] == "64MB"
    assert {caps.temp_file_kib for caps in TIER_LIMITS.values()} == {65_536}
    assert settings["max_parallel_workers_per_gather"] == "0"
    assert settings["default_transaction_read_only"] == "on"


# --- executor behavior (DB + mapped fakes) ----------------------------------


def _executor(migrated: str, **kwargs) -> QuerySandboxExecutor:  # noqa: ANN003
    """An executor on the REAL deployment-scoped role.

    Production connections are `rememberstack_query`, so these proofs must be
    too: a superuser connection hides privilege failures (a superuser-only
    setting in the per-request block, a missing grant) that every real agent
    request would hit.
    """
    return QuerySandboxExecutor(
        deployment_id=_DEPLOYMENT, connect=lambda: _as_query_role(migrated), **kwargs
    )


def test_executor_completes_with_full_header(migrated: str) -> None:
    outcome = _executor(migrated).query_sql(
        sql="SELECT count(*) AS n FROM documents_live"
    )
    assert outcome.termination_reason == "completed"
    assert outcome.contract == "QueryResult/v1"
    assert outcome.grade == "exploratory_tabular"
    assert outcome.surface_manifest_hash and outcome.query_hash
    assert outcome.columns[0].name == "n"
    assert outcome.pg_snapshot_at is not None
    assert outcome.negative_kind is None


def test_executor_fails_closed_before_sql_when_live_schema_drifts(
    migrated: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later manifest mismatch wins; no process-lifetime success cache."""
    comparisons = iter(((), ("memory_v1.documents_live: comment differs",)))
    monkeypatch.setattr(
        "rememberstack.surfaces.query_sandbox.executor.live_schema_differences_psycopg",
        lambda **_kwargs: next(comparisons),
    )
    executor = _executor(migrated)
    first = executor.query_sql(sql="SELECT count(*) FROM documents_live")
    assert first.termination_reason == "completed", first.error_message
    outcome = executor.query_sql(sql="SELECT count(*) FROM documents_live")
    assert outcome.termination_reason == "failed"
    assert outcome.error_code == QueryErrorCode.SCHEMA_VERSION_MISMATCH


def test_executor_row_cap_truncates_honestly(migrated: str) -> None:
    outcome = _executor(migrated).query_sql(
        sql="SELECT column_name FROM claims_live, claims_live c2", max_rows=1
    )
    # Whatever the data volume, max_rows=1 caps and (with >1 row) truncates.
    assert outcome.limits.row_cap == 1
    if outcome.returned_row_count == 1:
        assert outcome.truncated is (outcome.truncation_reason == "row_cap")


def test_a_public_function_needs_a_projection(migrated: str) -> None:
    """Batch C resolves these calls; without a projection the call says so.

    Before the bridge existed this surfaced as a generic execution error,
    which told the caller nothing actionable.
    """
    outcome = _executor(migrated).query_sql(
        sql="SELECT * FROM semantic_claims($1)", parameters=["q"]
    )
    assert outcome.termination_reason == "failed"
    assert outcome.error_code == QueryErrorCode.P1_UNAVAILABLE
    assert outcome.empty_result is True


def test_executor_parameter_count_mismatch(migrated: str) -> None:
    outcome = _executor(migrated).query_sql(
        sql="SELECT count(*) FROM claims_live", parameters=["stray"]
    )
    assert outcome.error_code == QueryErrorCode.INVALID_PARAMETER
    assert outcome.empty_result is True


def test_executor_evaluated_at_rule(migrated: str) -> None:
    current_only = _executor(migrated).query_sql(
        sql="SELECT count(*) FROM facts_current"
    )
    assert current_only.evaluated_at is not None
    mixed = _executor(migrated).query_sql(
        sql="SELECT count(*) FROM facts_current f CROSS JOIN claims_live c"
    )
    assert mixed.termination_reason == "completed", mixed.error_message
    assert mixed.evaluated_at is None


class _FailingConnection:
    """A connect() stand-in raising one mapped psycopg error at execute."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    autocommit = False

    def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        """DISCARD ALL and friends succeed; only the request statement fails."""
        return None

    def transaction(self):  # noqa: ANN201
        from contextlib import nullcontext

        return nullcontext()

    def cursor(self):  # noqa: ANN201
        error = self._error

        class _Cursor:
            def __enter__(self):  # noqa: ANN204
                return self

            def __exit__(self, *args):  # noqa: ANN002, ANN204
                return False

            def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202
                raise error

        return _Cursor()

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("error", "code"),
    (
        (psycopg.errors.QueryCanceled(), QueryErrorCode.STATEMENT_TIMEOUT),
        (psycopg.errors.LockNotAvailable(), QueryErrorCode.LOCK_TIMEOUT),
        (psycopg.errors.OutOfMemory(), QueryErrorCode.RESOURCE_LIMIT),
        (psycopg.errors.DiskFull(), QueryErrorCode.RESOURCE_LIMIT),
        (psycopg.OperationalError(), QueryErrorCode.PG_UNAVAILABLE),
        (psycopg.errors.UndefinedFunction(), QueryErrorCode.EXECUTION_ERROR),
    ),
)
def test_executor_error_mapping(error: Exception, code: QueryErrorCode) -> None:
    executor = QuerySandboxExecutor(
        deployment_id=_DEPLOYMENT,
        connect=cast(
            "Callable[[], psycopg.Connection]", lambda: _FailingConnection(error)
        ),
    )
    outcome = executor.query_sql(sql="SELECT count(*) FROM claims_live")
    assert outcome.termination_reason == "failed"
    assert outcome.error_code == code
    assert outcome.error_message is not None
    assert outcome.empty_result is True
    assert "claims" not in (outcome.error_message or "")


# --- kill switches, concurrency, audit --------------------------------------


def test_kill_switch_blocks_new_work(migrated: str) -> None:
    switches = KillSwitches()
    switches.block_deployment(_DEPLOYMENT)
    outcome = _executor(migrated, kill_switches=switches).query_sql(
        sql="SELECT count(*) FROM claims_live"
    )
    assert outcome.error_code == QueryErrorCode.QUOTA_EXCEEDED
    switches.unblock_deployment(_DEPLOYMENT)


def test_concurrency_admission_counts_and_releases() -> None:
    switches = KillSwitches()
    assert (
        switches.admit(
            deployment_id=_DEPLOYMENT, principal="a", per_principal=1, per_deployment=2
        )
        is None
    )
    assert (
        switches.admit(
            deployment_id=_DEPLOYMENT, principal="a", per_principal=1, per_deployment=2
        )
        is not None
    )
    switches.release(deployment_id=_DEPLOYMENT, principal="a")
    assert (
        switches.admit(
            deployment_id=_DEPLOYMENT, principal="a", per_principal=1, per_deployment=2
        )
        is None
    )


def test_audit_trail_is_fire_and_forget(migrated: str) -> None:
    trail = AuditTrail(capacity=2)
    executor = _executor(migrated, audit=trail)
    for _ in range(4):
        executor.query_sql(sql="SELECT count(*) FROM documents_live")
    drained: list = []
    consumed = trail.drain(sink=drained.append)
    assert consumed == 2 and trail.dropped == 2
    event = drained[0]
    assert event.deployment_id == _DEPLOYMENT
    assert event.query_hash
    assert not hasattr(event, "sql")


# --- discovery ---------------------------------------------------------------


def test_discovery_serves_manifest_and_headline() -> None:
    description = describe_query_space()
    members = load_manifest()["hash_members"]
    assert description.schema == "memory_v1"
    assert len(description.views) == len(VIEW_CONTRACTS)
    assert description.headline == TWO_LAYER_HEADLINE_FULL
    assert set(description.functions) == (
        PUBLIC_SRF_NAMES | PUBLIC_SCALAR_FUNCTION_NAMES
    )
    assert description.limits == {
        tier.value: asdict(caps) for tier, caps in TIER_LIMITS.items()
    }
    assert (
        description.core_operation_descriptors == members["core_operation_descriptors"]
    )
    assert description.function_signatures == members["function_signatures"]
    entry_points = {
        entry["name"]
        for entry in description.function_signatures["functions"]  # type: ignore[index]
        if entry["channel"] == "cypher"  # type: ignore[index]
    }
    assert entry_points == set()
    assert description.examples == ()


def test_discovery_search_ranks_relevant_views() -> None:
    hits = search_query_space(query="current facts", k=3)
    names = [hit.name for hit in hits]
    assert "facts_current" in names
    assert all(
        hit.kind in {"view", "function", "core_operation", "example"} for hit in hits
    )
    with pytest.raises(SandboxRejection):
        search_query_space(query="facts", k=0)


# --- the 10k-AST fuzz --------------------------------------------------------

_ALLOWED_FRAGMENTS = (
    "SELECT count(*) FROM {view}",
    "SELECT * FROM {view} LIMIT {n}",
    "SELECT {col} FROM {view} WHERE {col} IS NOT NULL ORDER BY {col}",
    "SELECT a.{col} FROM {view} a JOIN {view2} b ON a.{col} = b.{col}",
    "SELECT {col} FROM {view} WHERE {col} = $1",
    "SELECT max(length(CAST({col} AS text))) FROM {view}",
)
_FORBIDDEN_FRAGMENTS = (
    "DELETE FROM {view}",
    "UPDATE {view} SET x = 1",
    "SELECT * FROM public.{table}",
    "SELECT pg_sleep({n})",
    "SELECT * FROM {view}; DROP TABLE claims",
    "COPY {view} TO STDOUT",
    "SELECT lo_import('/etc/passwd')",
    "SELECT * FROM dblink('host=x', 'SELECT 1') AS t(a int)",
    "CREATE TEMP TABLE t AS SELECT 1",
    "SELECT {col} FROM {view} FOR SHARE",
)
_VIEWS = ("claims_live", "facts_current", "documents_live", "entities_current")
_COLS = ("claim_id", "fact_id", "doc_id", "entity_id")
_TABLES = ("claims", "documents", "relations")


def test_ten_thousand_ast_fuzz_is_total_and_fail_closed() -> None:
    rng = random.Random(0xB47C4B)
    outcomes = {"accepted": 0, "rejected": 0}
    for index in range(10_000):
        forbidden = index % 3 == 0
        template = rng.choice(_FORBIDDEN_FRAGMENTS if forbidden else _ALLOWED_FRAGMENTS)
        sql = template.format(
            view=rng.choice(_VIEWS),
            view2=rng.choice(_VIEWS),
            col=rng.choice(_COLS),
            table=rng.choice(_TABLES),
            n=rng.randint(1, 50),
        )
        try:
            validated = validate_sql(sql)
        except SandboxRejection as rejection:
            assert isinstance(rejection.code, QueryErrorCode)
            outcomes["rejected"] += 1
            continue
        assert not forbidden, f"forbidden fragment accepted: {sql}"
        assert validated.query_hash
        outcomes["accepted"] += 1
    assert outcomes["accepted"] > 0 and outcomes["rejected"] > 0
    # Every forbidden draw must land in rejected; allowed draws may also be
    # rejected only when the fragment references a column absent from the
    # gate's static knowledge (it has none) — so all allowed draws pass.
    assert outcomes["rejected"] >= 3_333


def test_rolling_statement_second_quota_admits_then_refuses() -> None:
    """A spent rolling budget refuses new work with the quota code."""
    switches = KillSwitches()
    assert (
        switches.admit(
            deployment_id=_DEPLOYMENT,
            principal="spender",
            per_principal=4,
            per_deployment=8,
            principal_seconds_per_minute=1.0,
        )
        is None
    )
    switches.release(deployment_id=_DEPLOYMENT, principal="spender")
    switches.record_spend(deployment_id=_DEPLOYMENT, principal="spender", seconds=2.0)
    refusal = switches.admit(
        deployment_id=_DEPLOYMENT,
        principal="spender",
        per_principal=4,
        per_deployment=8,
        principal_seconds_per_minute=1.0,
    )
    assert refusal is not None and "quota" in refusal


def test_xml_and_session_keyword_forms_are_rejected() -> None:
    """Constructs that bypass FuncCall must still meet the allowlist."""
    for sql in (
        "SELECT * FROM XMLTABLE('/a' PASSING '<a>x</a>' COLUMNS c text PATH '.')",
        "SELECT CURRENT_USER",
        "SELECT current_schema",
        "SELECT CURRENT_CATALOG",
        "SELECT xmlelement(name foo)",
    ):
        with pytest.raises(SandboxRejection) as caught:
            validate_sql(sql)
        assert caught.value.code == QueryErrorCode.FUNCTION_NOT_ALLOWED


def test_nested_with_names_resolve_and_the_rewrite_prefix_is_reserved() -> None:
    """Nested CTE scopes compose; the rewrite namespace is not caller-writable."""
    nested = validate_sql(
        "WITH outer_q AS ("
        " WITH inner_q AS (SELECT claim_id FROM claims_live)"
        " SELECT * FROM inner_q) SELECT * FROM outer_q"
    )
    assert nested.referenced_views == ("claims_live",)
    with pytest.raises(SandboxRejection) as caught:
        validate_sql("WITH __srf_0 AS (SELECT 1) SELECT * FROM __srf_0")
    assert caught.value.code == QueryErrorCode.RELATION_NOT_ALLOWED


@pytest.mark.parametrize(
    "sql",
    (
        # A decorative `depth + 1` in a predicate while the emitted depth
        # never changes: recursion without bound.
        "WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT depth FROM w WHERE depth < 4 AND depth + 1 > 0) SELECT * FROM w",
        # Oscillating depth never reaches the bound.
        "WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT CASE WHEN depth = 0 THEN depth - 1 ELSE depth + 1 END"
        " FROM w WHERE depth < 4) SELECT * FROM w",
        # Two self-references multiply the frontier each round.
        "WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT depth + 1 FROM w, w w2 WHERE depth < 4) SELECT * FROM w",
    ),
)
def test_recursion_template_rejects_decorative_increments(sql: str) -> None:
    """The emitted depth must BE the increment, not merely mention one."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(sql)
    assert caught.value.code == QueryErrorCode.UNBOUNDED_RECURSION


def test_parameters_execute_end_to_end(migrated: str) -> None:
    """A parameterized statement binds and runs (psycopg placeholder form)."""
    outcome = _executor(migrated).query_sql(
        sql="SELECT count(*) AS n FROM claims_live WHERE claim_id <> $1",
        parameters=[UUID(int=0)],
    )
    assert outcome.termination_reason == "completed", outcome.error_message
    assert outcome.returned_row_count == 1


def test_server_and_public_executor_both_reject_pgq(migrated: str) -> None:
    """PostgreSQL 18 has no SQL/PGQ, and the public AST gate rejects it."""
    sql = (
        "SELECT * FROM GRAPH_TABLE (memory_v1.memory_current "
        "MATCH (x IS entity) COLUMNS (x.entity_id AS entity_id)) AS g LIMIT 0"
    )
    with psycopg.connect(_psycopg_url(migrated)) as connection:
        with pytest.raises(psycopg.errors.SyntaxError):
            connection.execute(sql)
    outcome = _executor(migrated).query_sql(sql=sql)
    assert outcome.termination_reason == "rejected"
    assert outcome.error_code == QueryErrorCode.PARSE_ERROR


def test_parameter_indices_must_be_contiguous() -> None:
    with pytest.raises(SandboxRejection) as caught:
        validate_sql("SELECT $1::text, $3::text")
    assert caught.value.code == QueryErrorCode.INVALID_PARAMETER


def test_literal_percent_survives_parameter_binding(migrated: str) -> None:
    """A LIKE pattern containing % is not eaten by placeholder translation."""
    outcome = _executor(migrated).query_sql(
        sql="SELECT count(*) AS n FROM claims_live WHERE claim_text LIKE '%a%'"
    )
    assert outcome.termination_reason == "completed", outcome.error_message


def test_nested_cte_names_cannot_shadow_a_public_relation() -> None:
    """The shadow rule holds at every nesting level, not only the top."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(
            "WITH outer_q AS ("
            " WITH facts_current AS (SELECT 1 AS x) SELECT * FROM facts_current)"
            " SELECT * FROM outer_q"
        )
    assert caught.value.code == QueryErrorCode.RELATION_NOT_ALLOWED


@pytest.mark.parametrize(
    "sql",
    (
        # The bound tests a decoy `depth` from a constant subquery, so it is
        # always true and the walk never terminates.
        "WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT w.depth + 1 FROM w CROSS JOIN (SELECT 0 AS depth) x"
        " WHERE x.depth < 4) SELECT * FROM w",
        # The inverse: the emitted depth comes from the decoy, so it never
        # advances past zero.
        "WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT x.depth + 1 FROM w CROSS JOIN (SELECT 0 AS depth) x"
        " WHERE w.depth < 4) SELECT * FROM w",
    ),
)
def test_recursion_requires_the_depth_column_to_be_the_ctes_own(sql: str) -> None:
    """A decoy `depth` from another relation cannot satisfy the template."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(sql)
    assert caught.value.code == QueryErrorCode.UNBOUNDED_RECURSION


def test_percent_literals_survive_a_parameterless_statement(migrated: str) -> None:
    """With no mapping bound, psycopg interpolates nothing — so neither do we."""
    modulo = _executor(migrated).query_sql(sql="SELECT 5 % 2 AS m")
    assert modulo.termination_reason == "completed", modulo.error_message
    assert modulo.rows == ((1,),)
    literal = _executor(migrated).query_sql(sql="SELECT '%a%'::text AS v")
    assert literal.rows == (("%a%",),)


def test_encoded_parameter_bytes_are_capped(migrated: str) -> None:
    outcome = _executor(migrated).query_sql(
        sql="SELECT length($1::text) AS n", parameters=["x" * 300_000]
    )
    assert outcome.error_code == QueryErrorCode.INVALID_PARAMETER


def test_query_hash_separates_parameter_types(migrated: str) -> None:
    """`$1` bound to an integer and to text are different queries."""
    executor = _executor(migrated)
    as_integer = executor.query_sql(sql="SELECT $1::text AS v", parameters=[7])
    as_text = executor.query_sql(sql="SELECT $1::text AS v", parameters=["7"])
    assert as_integer.termination_reason == "completed"
    assert as_integer.query_hash != as_text.query_hash


@pytest.mark.parametrize(
    "sql",
    (
        # A recursive CTE nested inside another CTE body.
        "WITH outer_q AS (WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT w.depth + 1 FROM w CROSS JOIN (SELECT 0 AS depth) x"
        " WHERE x.depth < 4) SELECT * FROM w) SELECT * FROM outer_q",
        # And one inside a subquery.
        "SELECT * FROM (WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT depth + 1 FROM w) SELECT * FROM w) y",
    ),
)
def test_recursion_is_validated_at_every_nesting_level(sql: str) -> None:
    """A nested recursive CTE runs just as long as a top-level one."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(sql)
    assert caught.value.code == QueryErrorCode.UNBOUNDED_RECURSION


def test_binary_parameters_are_measured_as_buffers(migrated: str) -> None:
    """`str(value)` lies for a memoryview; the cap must see real bytes."""
    for payload in (memoryview(b"x" * 400_000), b"y" * 400_000):
        outcome = _executor(migrated).query_sql(
            sql="SELECT length($1::text) AS n", parameters=[payload]
        )
        assert outcome.error_code == QueryErrorCode.INVALID_PARAMETER


def test_one_recursive_clause_per_statement() -> None:
    """Two separately valid recursive CTEs are still two recursive CTEs."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(
            "SELECT a.depth, b.depth FROM"
            " (WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
            "  SELECT depth + 1 FROM w WHERE depth < 2) SELECT * FROM w) a,"
            " (WITH RECURSIVE v AS (SELECT 0 AS depth UNION ALL"
            "  SELECT depth + 1 FROM v WHERE depth < 2) SELECT * FROM v) b"
        )
    assert caught.value.code == QueryErrorCode.UNBOUNDED_RECURSION


def test_is_recursive_sees_nested_clauses() -> None:
    """The disclosure flag reflects the whole statement, not its top level."""
    nested = validate_sql(
        "SELECT * FROM (WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
        " SELECT depth + 1 FROM w WHERE depth < 3) SELECT * FROM w) y"
    )
    assert nested.is_recursive


def test_a_traversal_may_join_more_than_one_relation() -> None:
    """Frontier width is bounded by the resource caps, not a relation count."""
    validated = validate_sql(
        "WITH RECURSIVE walk AS ("
        " SELECT subject_entity_id AS entity_id, 0 AS depth FROM graph_edges_current"
        " UNION ALL"
        " SELECT g.object_entity_id, w.depth + 1 FROM walk w"
        " JOIN graph_edges_current g ON g.subject_entity_id = w.entity_id"
        " JOIN entities_current e ON e.entity_id = g.object_entity_id"
        " WHERE w.depth < 4) SELECT * FROM walk"
    )
    assert validated.is_recursive


def test_a_cast_memoryview_is_measured_in_bytes(migrated: str) -> None:
    """`len()` counts elements; a four-byte-format view must not slip the cap."""
    view = memoryview(bytearray(262_148)).cast("I")
    outcome = _executor(migrated).query_sql(
        sql="SELECT length($1::text) AS n", parameters=[view]
    )
    assert outcome.error_code == QueryErrorCode.INVALID_PARAMETER


def test_the_type_vector_is_the_sql_family_not_the_python_class(migrated: str) -> None:
    """`bytes` and `memoryview` both bind as bytea; integer widths are one type."""
    executor = _executor(migrated)
    as_bytes = executor.query_sql(sql="SELECT $1::text AS v", parameters=[b"x"])
    as_view = executor.query_sql(
        sql="SELECT $1::text AS v", parameters=[memoryview(b"x")]
    )
    assert as_bytes.query_hash == as_view.query_hash
    small = executor.query_sql(sql="SELECT $1::text AS v", parameters=[7])
    large = executor.query_sql(sql="SELECT $1::text AS v", parameters=[70_000])
    assert small.query_hash == large.query_hash
    assert small.termination_reason == "completed"
    text_bound = executor.query_sql(sql="SELECT $1::text AS v", parameters=["7"])
    assert text_bound.termination_reason == "completed"
    assert text_bound.query_hash != small.query_hash


def test_values_do_not_enter_the_hash(migrated: str) -> None:
    """Same types, different values: one hash — the vector is types only."""
    executor = _executor(migrated)
    alpha = executor.query_sql(sql="SELECT $1::text AS v", parameters=["alpha"])
    omega = executor.query_sql(sql="SELECT $1::text AS v", parameters=["omega"])
    assert alpha.query_hash == omega.query_hash


def test_a_bound_like_pattern_matches(migrated: str) -> None:
    """A genuinely parameterized LIKE, not a literal that hides the binding."""
    outcome = _executor(migrated).query_sql(
        sql="SELECT ('alpha' LIKE $1) AS matched", parameters=["%pha%"]
    )
    assert outcome.termination_reason == "completed", outcome.error_message
    assert outcome.rows == ((True,),)


def test_a_plain_cte_cannot_reference_itself() -> None:
    """Without RECURSIVE the name is not in scope; say so at parse time."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(
            "WITH w AS (SELECT 0 AS depth UNION ALL SELECT depth + 1 FROM w"
            " WHERE depth < 4) SELECT * FROM w"
        )
    assert caught.value.code == QueryErrorCode.RELATION_NOT_ALLOWED


def test_the_recursive_template_has_no_cycle_or_search_clause() -> None:
    """One documented shape means one shape."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(
            "WITH RECURSIVE w AS (SELECT 0 AS depth UNION ALL"
            " SELECT depth + 1 FROM w WHERE depth < 4)"
            " CYCLE depth SET is_cycle USING path SELECT * FROM w"
        )
    assert caught.value.code == QueryErrorCode.UNBOUNDED_RECURSION


def test_public_function_arguments_reject_computed_expressions() -> None:
    """A cast is transparent: the operand still has to be bindable."""
    for sql in (
        "SELECT * FROM semantic_claims(lower($1)::text)",
        "SELECT * FROM semantic_claims(($1 || 'x')::text)",
    ):
        with pytest.raises(SandboxRejection) as caught:
            validate_sql(sql)
        assert caught.value.code == QueryErrorCode.FUNCTION_PLACEMENT_NOT_ALLOWED


def test_rows_from_cannot_pack_several_public_functions() -> None:
    """One invocation, one materialized CTE — otherwise the caps miscount."""
    with pytest.raises(SandboxRejection) as caught:
        validate_sql(
            "SELECT * FROM ROWS FROM (semantic_claims($1), lexical_claims($2))"
        )
    assert caught.value.code == QueryErrorCode.FUNCTION_PLACEMENT_NOT_ALLOWED
    separate = validate_sql(
        "SELECT * FROM semantic_claims($1, 20) a, lexical_claims($2, 20) b"
    )
    assert separate.srf_invocations == 2
    assert separate.sql.count("MATERIALIZED") == 2


def test_the_query_role_holds_no_inherited_public_capability(migrated: str) -> None:
    """Granting SELECT on the views is not the same as granting only that."""
    with _as_query_role(migrated) as connection:
        # Temporary objects and the spine's own schema are both withdrawn.
        # (`pg_catalog` builtins remain reachable, as they are for every role;
        # the grammar gate is what keeps them out of agent SQL.)
        with pytest.raises(psycopg.Error):
            connection.execute("CREATE TEMP TABLE smuggled (x int)")
        connection.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("SELECT count(*) FROM public.claims")
        connection.rollback()
        privileges = connection.execute(
            "SELECT has_schema_privilege(current_user, 'public', 'USAGE'),"
            " has_database_privilege(current_user, current_database(), 'TEMP')"
        ).fetchone()
        assert privileges == (False, False)


def test_the_surface_hash_covers_the_grammar_and_the_limits() -> None:
    """A grammar or cap change must roll the published surface identity."""
    from rememberstack.spine.query_space.canonical import surface_manifest_hash
    from rememberstack.spine.query_space.manifest import build_hash_members
    from rememberstack.surfaces.query_sandbox import grammar as grammar_module

    baseline = surface_manifest_hash(build_hash_members())
    original = grammar_module.FUNCTION_ALLOWLIST
    try:
        grammar_module.FUNCTION_ALLOWLIST = frozenset(original | {"pg_sleep"})
        assert surface_manifest_hash(build_hash_members()) != baseline
    finally:
        grammar_module.FUNCTION_ALLOWLIST = original
    assert surface_manifest_hash(build_hash_members()) == baseline

    original_nodes = grammar_module.STATEMENT_NODE_ALLOWLIST
    try:
        grammar_module.STATEMENT_NODE_ALLOWLIST = frozenset(
            original_nodes | {"JsonObjectConstructor"}
        )
        assert surface_manifest_hash(build_hash_members()) != baseline
    finally:
        grammar_module.STATEMENT_NODE_ALLOWLIST = original_nodes
    assert surface_manifest_hash(build_hash_members()) == baseline


def test_the_analytical_tier_requires_an_entitlement(migrated: str) -> None:
    """Asking for the analytical tier does not grant it."""
    unentitled = _executor(migrated).query_sql(
        sql="SELECT count(*) FROM claims_live", tier=LimitTier.ANALYTICAL
    )
    assert unentitled.limits.analytical_tier is False
    entitled = _executor(migrated, analytical_entitlement=True).query_sql(
        sql="SELECT count(*) FROM claims_live", tier=LimitTier.ANALYTICAL
    )
    assert entitled.limits.analytical_tier is True


def test_byte_truncation_reports_the_bytes_it_returned(migrated: str) -> None:
    """A truncated result reports what it sent, not the cap."""
    outcome = _executor(migrated).query_sql(sql="SELECT count(*) AS n FROM claims_live")
    assert outcome.returned_byte_count <= outcome.limits.byte_cap
    assert outcome.returned_byte_count > 0


def test_every_failure_after_validation_reports_its_hash(migrated: str) -> None:
    """A statement that validated has a known hash; failures say so."""
    executor = _executor(migrated)
    bad_parameters = executor.query_sql(
        sql="SELECT count(*) FROM claims_live", parameters=["stray"]
    )
    assert bad_parameters.error_code == QueryErrorCode.INVALID_PARAMETER
    assert bad_parameters.query_hash != ""
    # A statement rejected BEFORE validation has no hash to report.
    rejected = executor.query_sql(sql="DELETE FROM claims")
    assert rejected.query_hash == ""


def test_large_object_apis_are_withdrawn(migrated: str) -> None:
    """Server-side file handles have no place on a read-only surface."""
    with _as_query_role(migrated) as connection:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("SELECT lo_import('/etc/passwd')")
        connection.rollback()


def test_a_deployment_login_cannot_reach_another_deployment(migrated: str) -> None:
    """Roles are cluster-global; the login must not be.

    PostgreSQL grants CONNECT on every database to PUBLIC, so one shared
    `rememberstack_query` login would reach every deployment's database in the
    cluster — and would accumulate each migration's grants. The login is
    therefore per deployment, and this proves the boundary rather than
    asserting it.
    """
    neighbour = "remember_neighbour"
    admin_url = _psycopg_url(migrated)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{neighbour}" WITH (FORCE)'.encode())
        admin.execute(f'CREATE DATABASE "{neighbour}"'.encode())
    try:
        config = Config(str(_ROOT / "alembic.ini"))
        neighbour_url = (
            make_url(migrated).set(database=neighbour).render_as_string(False)
        )
        config.set_main_option("sqlalchemy.url", neighbour_url)
        command.upgrade(config=config, revision="head")

        # Each database got its own login, and neither can enter the other.
        assert _query_role(migrated) != _query_role(neighbour_url)
        prefix, _, tail = admin_url.partition("://")
        _, _, hostpart = tail.partition("@")
        host, _, _ = hostpart.partition("/")
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(
                f"{prefix}://{_query_role(migrated)}:{_QUERY_ROLE_PASSWORD}"
                f"@{host}/{neighbour}"
            )
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(
                f'DROP DATABASE IF EXISTS "{neighbour}" WITH (FORCE)'.encode()
            )


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT JSON_OBJECT('a': 1)",
        "SELECT JSON_ARRAY(1, 2)",
        "SELECT JSON_ARRAYAGG(1)",
        "SELECT JSON_OBJECTAGG('k': 1)",
        "SELECT '[]' IS JSON ARRAY",
        "SELECT GROUPING(fact_kind) FROM facts_current GROUP BY fact_kind",
    ],
)
def test_a_construct_nobody_considered_is_refused(statement: str) -> None:
    """Default-deny is over NODE CLASSES, not over a list of bad names.

    Every one of these executed against the deployment role: the allowlists
    were consulted only for the node classes that carry them, so a construct
    expressed through a different class was never compared against anything.
    `JSON_OBJECT` is not a `FuncCall`; `GROUPING` is a `GroupingFunc`. Naming
    these six would have left the seventh.
    """
    with pytest.raises(SandboxRejection) as rejection:
        validate_sql(statement)
    assert rejection.value.code == QueryErrorCode.STATEMENT_NOT_ALLOWED


def test_a_nul_byte_is_rejected_before_the_parser_can_truncate() -> None:
    """Raw SQL cannot hide a suffix after pglast's string terminator."""
    with pytest.raises(SandboxRejection) as rejection:
        validate_sql("SELECT 1\x00; DELETE FROM claims")
    assert rejection.value.code == QueryErrorCode.PARSE_ERROR


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT claim_id FROM claims_live",
        "SELECT c.claim_id FROM claims_live AS c JOIN mentions_live AS m"
        "  ON m.claim_id = c.claim_id ORDER BY c.asserted_at DESC LIMIT 5",
        "WITH x AS (SELECT claim_id FROM claims_live) SELECT count(*) FROM x",
        "SELECT CASE WHEN evidence_count > 1 THEN 'many' ELSE 'one' END"
        "  FROM facts_current",
        "SELECT fact_id FROM facts_current WHERE predicate IS NOT NULL"
        "  ORDER BY fact_id DESC",
    ],
)
def test_ordinary_reads_still_pass_the_stricter_gate(statement: str) -> None:
    """Default-deny that refuses ordinary joins, CTEs and CASE is not stricter,
    it is broken."""
    assert validate_sql(statement).sql


def test_a_sort_operator_is_checked_like_any_other() -> None:
    """`ORDER BY x USING <op>` names an operator, and it was never checked."""
    assert validate_sql("SELECT fact_id FROM facts_current ORDER BY fact_id USING <")
    with pytest.raises(SandboxRejection) as rejection:
        validate_sql("SELECT fact_id FROM facts_current ORDER BY fact_id USING ?|")
    assert rejection.value.code == QueryErrorCode.OPERATOR_NOT_ALLOWED

    with pytest.raises(SandboxRejection) as qualified:
        validate_sql(
            'SELECT fact_id FROM facts_current ORDER BY fact_id USING OPERATOR("<".<)'
        )
    assert qualified.value.code == QueryErrorCode.OPERATOR_NOT_ALLOWED


def test_a_qualified_expression_operator_is_rejected_as_one_name() -> None:
    """Allowlisted pieces cannot assemble a qualified operator escape."""
    with pytest.raises(SandboxRejection) as rejection:
        validate_sql('SELECT 1 OPERATOR("<".=) 1')
    assert rejection.value.code == QueryErrorCode.OPERATOR_NOT_ALLOWED


# --- planner join order (D180, ticket 0487689d) -----------------------------


def _wide_join(*, blocks: int) -> str:
    """A deliberately wide statement: 1 + 3 x `blocks` views joined by key."""
    joins = [
        "SELECT f.fact_id FROM facts_current AS f",
        "JOIN fact_claim_evidence_live AS e0 ON e0.fact_id = f.fact_id",
        "JOIN claims_live AS c0 ON c0.claim_id = e0.claim_id",
        "JOIN documents_live AS d0 ON d0.doc_id = c0.doc_id",
    ]
    for block in range(1, blocks):
        joins.extend(
            (
                f"JOIN claims_live AS c{block} ON c{block}.doc_id = d0.doc_id",
                f"JOIN documents_live AS d{block} ON d{block}.doc_id = c{block}.doc_id",
                f"JOIN fact_claim_evidence_live AS e{block}"
                f" ON e{block}.claim_id = c{block}.claim_id",
            )
        )
    joins.append("WHERE f.fact_id = '00000000-0000-0000-0000-000000000001' LIMIT 50")
    return " ".join(joins)


def _sandbox_cursor(migrated: str):  # noqa: ANN202
    """The executor's own request transaction, settings included."""
    tier = TIER_LIMITS[LimitTier.INTERACTIVE]
    return _executor(migrated)._transaction(  # noqa: SLF001
        limits_ms=tier, statement_timeout_ms=tier.statement_timeout_ms_hard
    )


def test_a_join_key_reaches_an_inner_joined_view(migrated: str) -> None:
    """A key from another relation can drive the lookup inside a view.

    `claims_live` joins several tables. Forcing the written join order (the
    old `join_collapse_limit = 1`) left no keyed path into it, so the view was
    built whole. With every alternative made unattractive, the plan shows
    whether a keyed path is eligible at all.
    """
    with _sandbox_cursor(migrated) as cursor:
        cursor.execute(
            "SET LOCAL enable_seqscan = off; SET LOCAL enable_hashjoin = off;"
            " SET LOCAL enable_mergejoin = off; SET LOCAL enable_material = off"
        )
        cursor.execute(
            "EXPLAIN (COSTS OFF) SELECT c.claim_text"
            " FROM (VALUES ('00000000-0000-0000-0000-000000000001'::uuid),"
            " ('00000000-0000-0000-0000-000000000002'::uuid)) AS k(id)"
            " JOIN claims_live AS c ON c.claim_id = k.id"
        )
        plan = "\n".join(row[0] for row in cursor.fetchall())
    assert 'Index Cond: (claim_id = "*VALUES*".column1)' in plan, plan


def test_a_wide_join_plans_in_about_the_memory_of_the_written_order(
    migrated: str,
) -> None:
    """Free join order costs a wide statement little extra planner memory.

    The written order never bounded planning: every view expands either way.
    Measured on 16 views, free order needs about 13% more planner memory than
    the written order. The bound here leaves room for planner changes.
    """
    sql = "EXPLAIN (SUMMARY, MEMORY, FORMAT JSON) " + _wide_join(blocks=5)
    used: dict[str, int] = {}
    with _sandbox_cursor(migrated) as cursor:
        for order in ("free", "written"):
            if order == "written":
                cursor.execute(
                    "SET LOCAL join_collapse_limit = 1;"
                    " SET LOCAL from_collapse_limit = 1"
                )
            cursor.execute(sql.encode())
            row = cursor.fetchone()
            assert row is not None
            used[order] = row[0][0]["Planning"]["Memory Used"]
    assert used["free"] <= 1.25 * used["written"], used


def test_the_statement_timeout_interrupts_planning(migrated: str) -> None:
    """Planning a wide statement stops at the statement timeout.

    `EXPLAIN` without `ANALYZE` only plans, so a cancellation here can only come
    from planning. Sixteen views, the most one statement may reference, take
    most of a second to plan.
    """
    with _sandbox_cursor(migrated) as cursor:
        cursor.execute("SET LOCAL statement_timeout = '100ms'")
        with pytest.raises(psycopg.errors.QueryCanceled):
            cursor.execute(("EXPLAIN " + _wide_join(blocks=5)).encode())


def test_the_sandbox_turns_jit_off(migrated: str) -> None:
    """A keyed read over deep views must not pay JIT compilation.

    The views' cost estimates exceed `jit_above_cost` even when the read
    touches a few hundred buffers; on a server with JIT available, compiling
    such a plan took seconds. Retrieval turns JIT off for the same reason.
    """
    with _sandbox_cursor(migrated) as cursor:
        cursor.execute("SHOW jit")
        row = cursor.fetchone()
    assert row == ("off",)
