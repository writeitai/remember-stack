"""Run catalog entries through their production paths and measure them (D180 §8.3).

One :class:`Reader` composes one fixture's engine as self-host composes it,
with the deterministic test embedder and a shared bearer secret, and runs an
entry exactly as a client would:

- ``sql`` through the open-query facade's ``query_sql``, which hands the
  statement unchanged to ``QuerySandboxExecutor`` on the deployment-bound
  query role, with the entry's options;
- ``saved_query`` through the facade's ``run_saved_query``, so registry
  resolution and stored limits are part of the read;
- ``http`` through the engine's HTTP API, called in process with the entry's
  method, route, query and body, as the SDKs and the CLI call it.

The work run sums ``shared_blks_hit + shared_blks_read`` from
``pg_stat_statements`` over every statement of the benchmark database. The
harness reads and resets the statistics from the server's maintenance
database, so its own statements never count. ``auto_explain`` logs the plan
of every statement the work run executes; the latency run turns it off.
"""

from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import replace
import logging
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time
from typing import cast
from typing import Final
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from benchmarks.read_growth.limits import benchmark_limits
from benchmarks.read_growth.limits import BENCHMARK_TIMEOUT_S
from benchmarks.read_growth.limits import exempt_from_rate_quota
from benchmarks.read_growth.outcome import bound_ids
from benchmarks.read_growth.outcome import CursorPage
from benchmarks.read_growth.outcome import fault_outcome
from benchmarks.read_growth.outcome import follow_cursor
from benchmarks.read_growth.outcome import http_outcome
from benchmarks.read_growth.outcome import nearest_rank_percentile
from benchmarks.read_growth.outcome import not_measured
from benchmarks.read_growth.outcome import OK
from benchmarks.read_growth.outcome import Outcome
from benchmarks.read_growth.outcome import page_items
from benchmarks.read_growth.outcome import result_rows
from benchmarks.read_growth.outcome import sql_outcome
from benchmarks.read_growth.outcome import substitute
from benchmarks.read_growth.report import LatencyRun
from benchmarks.read_growth.report import WorkRun
from rememberstack.adapters.openrouter import OpenRouterSettings
from rememberstack.adapters.selfhost.hashed_bearer_auth import digest_bearer_secret
from rememberstack.adapters.selfhost.hashed_bearer_auth import HashedBearerAuth
from rememberstack.adapters.selfhost.minio import MinIOObjectStore
from rememberstack.adapters.selfhost.object_store import LocalFSObjectStore
from rememberstack.adapters.testing.model_provider import FakeModelProvider
from rememberstack.model.client import ProcessingLayer
from rememberstack.profiles.selfhost import SelfHostProfile
from rememberstack.profiles.selfhost import SelfHostSettings
from rememberstack.spine.query_space.workload.loader import CURSOR
from rememberstack.spine.query_space.workload.loader import EntryKind
from rememberstack.spine.query_space.workload.loader import Expectation
from rememberstack.spine.query_space.workload.loader import WorkloadEntry
from rememberstack.surfaces import build_api
from rememberstack.surfaces.query_sandbox.errors import SandboxRejection
from rememberstack.surfaces.query_sandbox.limits import INTERACTIVE_LIMITS
from rememberstack.surfaces.query_sandbox.open_query import OpenQueryFacade

#: The principal a shared bearer secret authenticates as; every read runs as it.
HARNESS_PRINCIPAL: Final = "bearer"
#: Timed executions of the latency run and the percentile it reports (§8.3).
LATENCY_SAMPLES: Final = 20
LATENCY_PERCENTILE: Final = 95
#: The server's maintenance database, where the harness reads the statistics.
MAINTENANCE_DATABASE: Final = "postgres"
#: The query engine's log code for an operation out of its database budget.
BUDGET_EXCEEDED: Final = "query_budget_exceeded"
#: Libraries the measurement server must preload (§8.3).
REQUIRED_LIBRARIES: Final = ("pg_stat_statements", "auto_explain")

#: Benchmark-database settings of the work run: statement statistics, and the
#: plan of every statement executed, nested ones included, as JSON.
WORK_RUN_SETTINGS: Final = {
    "pg_stat_statements.track": "top",
    "pg_stat_statements.track_utility": "on",
    "pg_stat_statements.track_planning": "on",
    "auto_explain.log_min_duration": "0",
    "auto_explain.log_analyze": "on",
    "auto_explain.log_buffers": "on",
    "auto_explain.log_nested_statements": "on",
    "auto_explain.log_format": "json",
}
#: The latency run logs no plans.
LATENCY_RUN_SETTINGS: Final = {"auto_explain.log_min_duration": "-1"}


class HarnessError(RuntimeError):
    """The measurement server or a fixture cannot run the harness."""


@dataclass(frozen=True)
class Fixture:
    """One generated database and the values of its roles."""

    size: int
    database_url: str
    roles: Mapping[str, object]


@dataclass(frozen=True)
class Response:
    """One execution: what came back, and the faults that explain a failure."""

    status_code: int | None
    """For ``http``: the HTTP status; None when the read raised."""

    body: object
    """The JSON response, or the ``QueryResult/v1`` as JSON."""

    sqlstates: frozenset[str]
    timed_out: bool
    raised: str | None
    """The exception, when the read raised instead of answering."""

    seconds: float


@dataclass(frozen=True)
class Binding:
    """An entry bound to its roles, with what its outcome check needs."""

    roles: Mapping[str, object]
    ids: frozenset[str]
    page_size: int | None
    first_row_id: str | None


class MeasurementServer:
    """The benchmark database's settings and statement statistics.

    Every statement runs from the maintenance database, so the statistics of
    the benchmark database contain only the reads the harness measures.
    """

    def __init__(self, *, database_url: str) -> None:
        url = make_url(database_url)
        if url.database is None:
            raise HarnessError("the fixture URL names no database")
        self.database = url.database
        self._engine = create_engine(
            url.set(database=MAINTENANCE_DATABASE),
            isolation_level="AUTOCOMMIT",
            poolclass=NullPool,
        )
        with self._engine.connect() as connection:
            preloaded = str(
                connection.execute(text("SHOW shared_preload_libraries")).scalar_one()
            )
            missing = [
                name
                for name in REQUIRED_LIBRARIES
                if name not in {item.strip() for item in preloaded.split(",")}
            ]
            if missing:
                raise HarnessError(
                    f"the server must preload {', '.join(missing)}"
                    f" (shared_preload_libraries is {preloaded!r})"
                )
            connection.execute(
                text("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
            )
            self._dbid = int(
                connection.execute(
                    text("SELECT oid FROM pg_database WHERE datname = :name"),
                    {"name": self.database},
                ).scalar_one()
            )
            self.server_version = str(
                connection.execute(text("SHOW server_version")).scalar_one()
            )

    def close(self) -> None:
        """Release the maintenance connection pool."""
        self._engine.dispose()

    def configure(self, *, settings: Mapping[str, str]) -> None:
        """Set the benchmark database's session defaults for new connections."""
        with self._engine.connect() as connection:
            database = self._quoted(connection=connection)
            for name, value in settings.items():
                connection.exec_driver_sql(
                    f"ALTER DATABASE {database} SET {name} = '{value}'"
                )

    def restore(self) -> None:
        """Remove every setting the harness made on the benchmark database."""
        with self._engine.connect() as connection:
            database = self._quoted(connection=connection)
            for name in WORK_RUN_SETTINGS:
                connection.exec_driver_sql(f"ALTER DATABASE {database} RESET {name}")

    def reset_statistics(self) -> None:
        """Forget the benchmark database's statement statistics."""
        with self._engine.connect() as connection:
            connection.execute(
                text("SELECT pg_stat_statements_reset(0, CAST(:dbid AS oid), 0)"),
                {"dbid": self._dbid},
            )

    def work(self) -> int | None:
        """Shared buffers hit plus read by every statement since the reset.

        None when no statement but the harness's own was recorded: the read
        was not measured, which is not the same as doing no work.
        """
        with self._engine.connect() as connection:
            recorded, blocks = connection.execute(
                text(
                    "SELECT count(*), coalesce(sum(shared_blks_hit + shared_blks_read), 0)"
                    " FROM pg_stat_statements WHERE dbid = CAST(:dbid AS oid)"
                    " AND query NOT LIKE '%pg_stat_statements%'"
                ),
                {"dbid": self._dbid},
            ).one()
        return int(blocks) if recorded else None

    def database_bytes(self) -> int:
        """The benchmark database's size on disk."""
        with self._engine.connect() as connection:
            return int(
                connection.execute(
                    text("SELECT pg_database_size(CAST(:dbid AS oid))"),
                    {"dbid": self._dbid},
                ).scalar_one()
            )

    def _quoted(self, *, connection: Connection) -> str:
        """The benchmark database's name as an SQL identifier."""
        return connection.dialect.identifier_preparer.quote(self.database)


class Reader:
    """One fixture's engine, composed as self-host composes it."""

    def __init__(
        self,
        *,
        fixture: Fixture,
        catalog: Mapping[str, WorkloadEntry],
        open_query: OpenQueryFacade,
        client: TestClient,
    ) -> None:
        self.fixture = fixture
        self._catalog = catalog
        self._open_query = open_query
        self._client = client
        self._page_sizes = {
            entry.next_page_of: entry.page_size
            for entry in catalog.values()
            if entry.next_page_of is not None
        }

    def execute(self, *, entry: WorkloadEntry, roles: Mapping[str, object]) -> Response:
        """Run one entry once through its production path."""
        faults = _Faults()
        logger = logging.getLogger("rememberstack")
        logger.addHandler(faults)
        started = time.perf_counter()
        status_code: int | None = None
        body: object = None
        raised: str | None = None
        try:
            if entry.kind is EntryKind.HTTP:
                status_code, body = self._http(entry=entry, roles=roles)
            else:
                body = self._query(entry=entry, roles=roles)
        except SandboxRejection as rejection:
            body = {
                "error_code": rejection.code.value,
                "error_message": rejection.message,
            }
        except Exception as error:  # error-contract: any failed read is classified and reported, never fatal
            raised = f"{type(error).__name__}: {error}"[:200]
            faults.add_chain(error=error)
        finally:
            logger.removeHandler(faults)
        return Response(
            status_code=status_code,
            body=body,
            sqlstates=frozenset(faults.sqlstates),
            timed_out=faults.timed_out,
            raised=raised,
            seconds=time.perf_counter() - started,
        )

    def _query(self, *, entry: WorkloadEntry, roles: Mapping[str, object]) -> object:
        """A statement or a saved query, as ``QueryResult/v1`` JSON."""
        parameters = substitute(value=list(entry.parameters), roles=roles)
        assert isinstance(parameters, list)
        max_rows = entry.options.get("max_rows")
        layers = entry.options.get("layers")
        row_cap = max_rows if isinstance(max_rows, int) else None
        served = (
            frozenset(ProcessingLayer(str(layer)) for layer in layers)
            if isinstance(layers, list)
            else None
        )
        if entry.kind is EntryKind.SQL:
            assert entry.sql is not None
            result = self._open_query.query_sql(
                sql=entry.sql,
                parameters=parameters,
                max_rows=row_cap,
                principal=HARNESS_PRINCIPAL,
                layers=served,
            )
        else:
            assert entry.saved_query is not None
            namespace, name = entry.saved_query.split(".", 1)
            result = self._open_query.run_saved_query(
                namespace=namespace,
                name=name,
                parameters=parameters,
                max_rows=row_cap,
                principal=HARNESS_PRINCIPAL,
                layers=served,
            )
        return result.model_dump(mode="json")

    def _http(
        self, *, entry: WorkloadEntry, roles: Mapping[str, object]
    ) -> tuple[int, object]:
        """One HTTP request, as the SDKs send it."""
        assert entry.method is not None and entry.route is not None
        path = entry.route
        for name, value in entry.path.items():
            # A route parameter may carry a converter, such as {section_key:path}.
            bound = str(substitute(value=value, roles=roles))
            path = re.sub(
                rf"\{{{re.escape(name)}(?::[^}}]*)?\}}",
                lambda _, bound=bound: bound,
                path,
            )
        query = substitute(value=dict(entry.query), roles=roles)
        body = None if entry.body is None else substitute(value=entry.body, roles=roles)
        response = self._client.request(
            entry.method,
            path,
            params=query or None,  # type: ignore[arg-type]
            json=body,
        )
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, response.text[:200]

    def oracle_ids(
        self, *, entry: WorkloadEntry, roles: Mapping[str, object]
    ) -> list[str] | Outcome:
        """The fixture's expected item IDs of a cursor-paged read, in order."""
        assert entry.oracle is not None
        parameters = substitute(value=list(entry.oracle.parameters), roles=roles)
        assert isinstance(parameters, list)
        result = self._open_query.query_sql(
            sql=entry.oracle.sql,
            parameters=parameters,
            max_rows=INTERACTIVE_LIMITS.returned_rows_hard,
            principal=HARNESS_PRINCIPAL,
        ).model_dump(mode="json")
        if result.get("error_code") is not None:
            return not_measured(
                category="oracle", detail=str(result.get("error_message"))
            )
        return [str(row[0]).lower() for row in result["rows"]]

    def bind(self, *, entry: WorkloadEntry) -> Binding | Outcome:
        """Fill the entry's roles; a next page reads its first page first."""
        roles = dict(self.fixture.roles)
        try:
            ids = bound_ids(entry=entry, roles=roles)
        except KeyError as missing:
            return not_measured(category="role", detail=str(missing))
        if entry.next_page_of is None:
            page_size = (
                self._page_sizes.get(entry.pattern_id)
                if entry.expect is Expectation.MORE
                else None
            )
            return Binding(roles=roles, ids=ids, page_size=page_size, first_row_id=None)
        first = self._catalog[entry.next_page_of]
        if entry.page_by == CURSOR:
            return self._bind_cursor(entry=entry, first=first, roles=roles, ids=ids)
        return self._bind_keyset(entry=entry, first=first, roles=roles, ids=ids)

    def _bind_keyset(
        self,
        *,
        entry: WorkloadEntry,
        first: WorkloadEntry,
        roles: dict[str, object],
        ids: frozenset[str],
    ) -> Binding | Outcome:
        """``after_sort`` and ``after_id`` from the first page's last shown row."""
        assert entry.page_size is not None and entry.page_by is not None
        response = self.execute(entry=first, roles=roles)
        outcome = self.check(
            entry=first,
            binding=Binding(
                roles=roles, ids=ids, page_size=entry.page_size, first_row_id=None
            ),
            response=response,
        )
        if not outcome.ok:
            return replace(outcome, category=f"first_page_{outcome.category}")
        assert isinstance(response.body, dict)
        rows = result_rows(result=response.body)
        if len(rows) <= entry.page_size:
            return not_measured(category="keyset", detail="the first page is not full")
        last, lookahead = rows[entry.page_size - 1], rows[entry.page_size]
        return Binding(
            roles={
                **roles,
                "after_sort": last.get("sort_key"),
                "after_id": last.get(entry.page_by),
            },
            ids=ids,
            page_size=entry.page_size,
            first_row_id=str(lookahead.get(entry.page_by)),
        )

    def _bind_cursor(
        self,
        *,
        entry: WorkloadEntry,
        first: WorkloadEntry,
        roles: dict[str, object],
        ids: frozenset[str],
    ) -> Binding | Outcome:
        """Check the pages against the oracle; bind the first page's cursor."""
        assert entry.page_size is not None
        oracle = self.oracle_ids(entry=entry, roles=roles)
        if isinstance(oracle, Outcome):
            return oracle

        def fetch(cursor: str | None) -> CursorPage:
            read = first if cursor is None else entry
            response = self.execute(entry=read, roles={**roles, "next_cursor": cursor})
            outcome = self.check(
                entry=read,
                binding=Binding(
                    roles=roles, ids=ids, page_size=None, first_row_id=None
                ),
                response=response,
                cursor_page=True,
            )
            body = response.body if isinstance(response.body, dict) else {}
            next_cursor = body.get("next_cursor")
            return CursorPage(
                outcome=outcome,
                ids=page_items(body=body),
                next_cursor=str(next_cursor) if next_cursor else None,
            )

        outcome, first_cursor = follow_cursor(
            fetch=fetch, oracle=oracle, page_size=entry.page_size
        )
        if not outcome.ok:
            return outcome
        if first_cursor is None:
            return not_measured(
                category="cursor", detail="the first page returned no cursor"
            )
        return Binding(
            roles={**roles, "next_cursor": first_cursor},
            ids=ids,
            page_size=entry.page_size,
            first_row_id=None,
        )

    def check(
        self,
        *,
        entry: WorkloadEntry,
        binding: Binding,
        response: Response,
        cursor_page: bool = False,
    ) -> Outcome:
        """The outcome rules of §8.3 for one response."""
        if response.raised is not None:
            return fault_outcome(
                sqlstates=response.sqlstates,
                timed_out=response.timed_out,
                category="exception",
                detail=response.raised,
            )
        if entry.kind is EntryKind.HTTP:
            assert response.status_code is not None
            return http_outcome(
                entry=entry,
                status_code=response.status_code,
                body=response.body,
                sqlstates=response.sqlstates,
                timed_out=response.timed_out,
                ids=binding.ids,
                cursor_page=cursor_page or entry.page_by == CURSOR,
            )
        assert isinstance(response.body, dict)
        return sql_outcome(
            entry=entry,
            result=response.body,
            sqlstates=response.sqlstates,
            ids=binding.ids,
            page_size=binding.page_size,
            first_row_id=binding.first_row_id,
        )


@contextmanager
def reader(
    *,
    fixture: Fixture,
    catalog: Mapping[str, WorkloadEntry],
    database_budget_s: float | None,
) -> Iterator[Reader]:
    """Compose the fixture's engine; ``database_budget_s`` None keeps the default.

    The engine is self-host's API composition with local object stores (no
    supported read touches them), the deterministic test embedder and a
    shared bearer secret generated for this run.
    """
    deployment_id = UUID(str(fixture.roles["deployment"]))
    engine = create_engine(fixture.database_url, pool_pre_ping=True)
    settings = SelfHostSettings(deployment_id=deployment_id)
    if database_budget_s is not None:
        settings = settings.model_copy(
            update={"retrieval_database_budget_s": database_budget_s}
        )
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix="read-growth-") as scratch:
        root = Path(scratch)
        profile = SelfHostProfile(
            settings=settings,
            engine=engine,
            raw_store=_local_store(root=root / "raw"),
            artifact_store=_local_store(root=root / "artifacts"),
            corpusfs_store=_local_store(root=root / "corpusfs"),
            model_provider=FakeModelProvider(),
            model_provider_settings=OpenRouterSettings(api_key="unused"),
        )
        deployment = replace(
            profile.api_deployment(),
            auth=HashedBearerAuth(
                issued_deployment_id=deployment_id,
                digest=digest_bearer_secret(secret=token),
            ),
        )
        assert deployment.open_query is not None
        try:
            with TestClient(
                build_api(**vars(deployment)),
                headers={"Authorization": f"Bearer {token}"},
            ) as client:
                yield Reader(
                    fixture=fixture,
                    catalog=catalog,
                    open_query=deployment.open_query,
                    client=client,
                )
        finally:
            profile.close()


def _local_store(*, root: Path) -> MinIOObjectStore:
    """A local directory in place of the S3 store, as the profile tests use."""
    return cast("MinIOObjectStore", LocalFSObjectStore(root=root))


def work_runs(
    *,
    fixture: Fixture,
    entries: Sequence[WorkloadEntry],
    catalog: Mapping[str, WorkloadEntry],
) -> dict[str, WorkRun]:
    """Every entry's work at one size, under the benchmark limits profile."""
    server = MeasurementServer(database_url=fixture.database_url)
    server.configure(settings=WORK_RUN_SETTINGS)
    runs: dict[str, WorkRun] = {}
    try:
        # Compose first: the saved-query registry binds the surface manifest
        # hash at composition, and that hash covers the production limits.
        with (
            reader(
                fixture=fixture, catalog=catalog, database_budget_s=BENCHMARK_TIMEOUT_S
            ) as read,
            benchmark_limits(principal=HARNESS_PRINCIPAL),
        ):
            for entry in entries:
                started = time.monotonic()
                failed_first = _failed_first_page(
                    entry=entry,
                    outcomes={key: run.outcome for key, run in runs.items()},
                )
                runs[entry.pattern_id] = (
                    WorkRun(outcome=failed_first)
                    if failed_first is not None
                    else _work_run(read=read, server=server, entry=entry)
                )
                _progress(
                    size=fixture.size,
                    entry=entry,
                    outcome=runs[entry.pattern_id].outcome,
                    value=runs[entry.pattern_id].work,
                    seconds=time.monotonic() - started,
                )
    finally:
        server.restore()
        server.close()
    return runs


def _failed_first_page(
    *, entry: WorkloadEntry, outcomes: Mapping[str, Outcome]
) -> Outcome | None:
    """A next page whose first page already failed in this run fails the same way.

    Binding the next page would read the first page again on the same static
    fixture; skipping that read saves up to a cap's worth of time per entry.
    """
    if entry.next_page_of is None:
        return None
    first = outcomes.get(entry.next_page_of)
    if first is None or first.ok:
        return None
    return replace(first, category=f"first_page_{first.category}")


def _work_run(
    *, read: Reader, server: MeasurementServer, entry: WorkloadEntry
) -> WorkRun:
    """Warm the entry and fill its roles, reset the statistics, run it again."""
    binding = read.bind(entry=entry)
    if isinstance(binding, Outcome):
        return WorkRun(outcome=binding)
    warm = read.check(
        entry=entry,
        binding=binding,
        response=read.execute(entry=entry, roles=binding.roles),
    )
    if not warm.ok:
        return WorkRun(outcome=warm)
    server.reset_statistics()
    response = read.execute(entry=entry, roles=binding.roles)
    work = server.work()
    outcome = read.check(entry=entry, binding=binding, response=response)
    if outcome.ok and work is None:
        outcome = not_measured(
            category="work", detail="pg_stat_statements recorded no statement"
        )
    return WorkRun(outcome=outcome, work=work if outcome.ok else None)


def latency_runs(
    *,
    fixture: Fixture,
    entries: Sequence[WorkloadEntry],
    catalog: Mapping[str, WorkloadEntry],
) -> dict[str, LatencyRun]:
    """Every entry's p95 at the large size, under production per-read limits."""
    server = MeasurementServer(database_url=fixture.database_url)
    server.configure(settings=LATENCY_RUN_SETTINGS)
    runs: dict[str, LatencyRun] = {}
    try:
        with (
            exempt_from_rate_quota(principal=HARNESS_PRINCIPAL),
            reader(fixture=fixture, catalog=catalog, database_budget_s=None) as read,
        ):
            for entry in entries:
                started = time.monotonic()
                failed_first = _failed_first_page(
                    entry=entry,
                    outcomes={key: run.outcome for key, run in runs.items()},
                )
                runs[entry.pattern_id] = (
                    LatencyRun(outcome=failed_first)
                    if failed_first is not None
                    else _latency_run(read=read, entry=entry)
                )
                _progress(
                    size=fixture.size,
                    entry=entry,
                    outcome=runs[entry.pattern_id].outcome,
                    value=runs[entry.pattern_id].p95_ms,
                    seconds=time.monotonic() - started,
                )
    finally:
        server.restore()
        server.close()
    return runs


def _latency_run(*, read: Reader, entry: WorkloadEntry) -> LatencyRun:
    """One warming run, then 20 timed executions; the nearest-rank p95."""
    binding = read.bind(entry=entry)
    if isinstance(binding, Outcome):
        return LatencyRun(outcome=binding)
    samples: list[float] = []
    for attempt in range(LATENCY_SAMPLES + 1):
        response = read.execute(entry=entry, roles=binding.roles)
        outcome = read.check(entry=entry, binding=binding, response=response)
        if not outcome.ok:
            return LatencyRun(outcome=outcome)
        if attempt:
            samples.append(response.seconds * 1_000)
    return LatencyRun(
        outcome=OK,
        p95_ms=round(
            nearest_rank_percentile(samples=samples, percentile=LATENCY_PERCENTILE), 1
        ),
    )


def _progress(
    *,
    size: int,
    entry: WorkloadEntry,
    outcome: Outcome,
    value: float | None,
    seconds: float,
) -> None:
    """One line per pattern on stderr, so a long CI run shows where it is."""
    shown = outcome.status.value if value is None else f"{value:,}"
    reason = f" {outcome.category} {outcome.detail}".rstrip() if not outcome.ok else ""
    print(
        f"[{size}] {entry.pattern_id}: {shown}{reason} ({seconds:.1f} s)",
        file=sys.stderr,
        flush=True,
    )


class _Faults(logging.Handler):
    """The SQLSTATEs and timeouts the engine logged or raised during one read.

    The query engine answers an operation that ran out of its database time
    budget with a boundary and logs ``query_budget_exceeded``; that is a
    timeout too.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.sqlstates: set[str] = set()
        self.timed_out = False

    def emit(self, record: logging.LogRecord) -> None:
        sqlstate = getattr(record, "sqlstate", None)
        if sqlstate:
            self.sqlstates.add(str(sqlstate))
        if (
            getattr(record, "exception_type", None) == TimeoutError.__name__
            or getattr(record, "error_code", None) == BUDGET_EXCEEDED
        ):
            self.timed_out = True

    def add_chain(self, *, error: BaseException) -> None:
        """The SQLSTATEs of an exception and everything that caused it."""
        seen: set[int] = set()
        current: BaseException | None = error
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, TimeoutError):
                self.timed_out = True
            sqlstate = getattr(current, "sqlstate", None)
            if sqlstate:
                self.sqlstates.add(str(sqlstate))
            original = getattr(current, "orig", None)
            current = (
                original
                if isinstance(original, BaseException)
                else current.__cause__ or current.__context__
            )
