"""Run the read-growth test for one size pair (D180 §8).

Every supported read pattern in the workload catalog runs at both sizes of
the pair through its production path; its work at the large size must be at
most twice its work at the small size, and in the reference pair its p95 at
the large size at most one second. ``known_violations.json`` excuses listed
failures and fails listed gates that now pass.

Against two generated databases and their roles files:

    uv run python -m benchmarks.read_growth.harness --pair pull_request \\
        --small-url postgresql+psycopg://.../read_growth_1000 \\
        --small-roles roles_1000.json \\
        --large-url postgresql+psycopg://.../read_growth_10000 \\
        --large-roles roles_10000.json --out read-growth-report

Or generating both first, as databases ``read_growth_<size>`` beside the
server URL's database (an existing one is dropped and rebuilt):

    uv run python -m benchmarks.read_growth.harness --pair reference \\
        --generate postgresql+psycopg://user:password@host:5432/postgres \\
        --out read-growth-report

The server must preload ``pg_stat_statements`` and ``auto_explain``, and the
URL's user must be a superuser (it sets the benchmark database's statistics
and plan-logging settings and resets the statistics). The run writes
``report.json`` and ``summary.md`` to ``--out`` and exits non-zero unless
every pattern passed or failed only as a listed known violation.
"""

import argparse
from collections.abc import Mapping
from collections.abc import Sequence
import fnmatch
import json
from pathlib import Path
import sys
import time
from typing import Any
from typing import Final

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import make_url

from benchmarks.read_growth.generate import generate
from benchmarks.read_growth.plan import DEFAULT_VECTORS_PER_TARGET
from benchmarks.read_growth.report import build_report
from benchmarks.read_growth.report import PatternResult
from benchmarks.read_growth.report import write_reports
from benchmarks.read_growth.run import Fixture
from benchmarks.read_growth.run import latency_runs
from benchmarks.read_growth.run import MeasurementServer
from benchmarks.read_growth.run import work_runs
from rememberstack.spine.query_space.workload.loader import load_catalog
from rememberstack.spine.query_space.workload.loader import Pair
from rememberstack.spine.query_space.workload.loader import WorkloadEntry

#: Documents at the small and the large size of each pair (design §8.1).
PAIR_SIZES: Final = {
    Pair.PULL_REQUEST: (1_000, 10_000),
    Pair.REFERENCE: (10_000, 100_000),
}

_REPOSITORY: Final = Path(__file__).resolve().parents[2]


def main() -> None:
    """Parse the command line, run the pair, write the reports, set the exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--pair", type=Pair, choices=list(Pair), required=True)
    parser.add_argument("--out", type=Path, required=True, help="report directory")
    parser.add_argument(
        "--generate",
        metavar="SERVER_URL",
        help="generate both sizes on this server instead of reading given ones",
    )
    parser.add_argument(
        "--vectors-per-target", type=int, default=DEFAULT_VECTORS_PER_TARGET
    )
    for size in ("small", "large"):
        parser.add_argument(f"--{size}-url", help=f"the {size} size's database")
        parser.add_argument(f"--{size}-roles", type=Path, help="its roles file")
    parser.add_argument(
        "--pattern",
        action="append",
        default=[],
        help="run only pattern IDs matching this glob (repeatable); for diagnosis",
    )
    args = parser.parse_args()
    started = time.monotonic()
    environment: dict[str, Any] = {"phases_seconds": {}}
    small_size, large_size = PAIR_SIZES[args.pair]
    if args.generate:
        small, large = (
            _generated(
                server_url=args.generate,
                size=size,
                vectors_per_target=args.vectors_per_target,
                out=args.out,
                environment=environment,
            )
            for size in (small_size, large_size)
        )
    else:
        given = (args.small_url, args.small_roles, args.large_url, args.large_roles)
        if not all(given):
            parser.error("give --generate, or all of --small/--large-url and -roles")
        small = _given(size=small_size, url=args.small_url, roles=args.small_roles)
        large = _given(size=large_size, url=args.large_url, roles=args.large_roles)
    catalog = load_catalog()
    results = run_pair(
        pair=args.pair,
        small=small,
        large=large,
        entries=_selected(entries=catalog.entries, patterns=args.pattern),
        catalog={entry.pattern_id: entry for entry in catalog.entries},
        environment=environment,
    )
    environment["wall_seconds"] = round(time.monotonic() - started, 1)
    report = build_report(
        pair=args.pair,
        sizes=(small_size, large_size),
        results=results,
        known={
            violation.pattern_id: violation for violation in catalog.known_violations
        },
        environment=environment,
    )
    write_reports(report=report, directory=args.out)
    print((args.out / "summary.md").read_text())
    sys.exit(0 if report["passed"] else 1)


def run_pair(
    *,
    pair: Pair,
    small: Fixture,
    large: Fixture,
    entries: Sequence[WorkloadEntry],
    catalog: Mapping[str, WorkloadEntry],
    environment: dict[str, Any],
) -> list[PatternResult]:
    """The work runs at both sizes and, for the reference pair, the latency run."""
    phases = environment["phases_seconds"]
    sizes: dict[str, Any] = {}
    for fixture in (small, large):
        server = MeasurementServer(database_url=fixture.database_url)
        try:
            sizes[str(fixture.size)] = server.database_bytes()
            environment["server_version"] = server.server_version
        finally:
            server.close()
    environment["database_bytes"] = sizes
    started = time.monotonic()
    small_runs = work_runs(fixture=small, entries=entries, catalog=catalog)
    phases["work_small"] = round(time.monotonic() - started, 1)
    started = time.monotonic()
    large_runs = work_runs(fixture=large, entries=entries, catalog=catalog)
    phases["work_large"] = round(time.monotonic() - started, 1)
    latency = {}
    if pair is Pair.REFERENCE:
        started = time.monotonic()
        latency = latency_runs(fixture=large, entries=entries, catalog=catalog)
        phases["latency_large"] = round(time.monotonic() - started, 1)
    return [
        PatternResult(
            pattern_id=entry.pattern_id,
            small=small_runs[entry.pattern_id],
            large=large_runs[entry.pattern_id],
            latency=latency.get(entry.pattern_id),
        )
        for entry in entries
    ]


def _given(*, size: int, url: str, roles: Path) -> Fixture:
    """A fixture generated earlier, with its roles file."""
    return Fixture(size=size, database_url=url, roles=json.loads(roles.read_text()))


def _generated(
    *,
    server_url: str,
    size: int,
    vectors_per_target: int,
    out: Path,
    environment: dict[str, Any],
) -> Fixture:
    """Build ``read_growth_<size>`` from scratch: create, migrate, generate."""
    started = time.monotonic()
    name = f"read_growth_{size}"
    url = make_url(server_url).set(database=name).render_as_string(hide_password=False)
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            connection.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()
    config = Config(str(_REPOSITORY / "alembic.ini"))
    config.set_main_option(
        "script_location", str(_REPOSITORY / "src/rememberstack/spine/migrations")
    )
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config=config, revision="head")
    engine = create_engine(url)
    try:
        result = generate(
            engine=engine,
            size=size,
            vectors_per_target=vectors_per_target,
            rewrite_expected=False,
        )
    finally:
        engine.dispose()
    out.mkdir(parents=True, exist_ok=True)
    (out / f"roles_{size}.json").write_text(json.dumps(result.roles, indent=2) + "\n")
    environment["phases_seconds"][f"generate_{size}"] = round(
        time.monotonic() - started, 1
    )
    environment.setdefault("generator_phases_seconds", {})[str(size)] = result.phases
    return Fixture(size=size, database_url=url, roles=result.roles)


def _selected(
    *, entries: Sequence[WorkloadEntry], patterns: Sequence[str]
) -> list[WorkloadEntry]:
    """The entries whose IDs match any of the globs; every entry without globs."""
    if not patterns:
        return list(entries)
    return [
        entry
        for entry in entries
        if any(fnmatch.fnmatchcase(entry.pattern_id, pattern) for pattern in patterns)
    ]


if __name__ == "__main__":
    main()
