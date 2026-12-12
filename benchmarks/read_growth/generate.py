"""Generate the deterministic read-growth fixture for one size (D180 §8.2).

Builds one deployment in an already-migrated, empty database: deployment
setup as self-host setup runs it, then synthetic source rows written with
set-based SQL, then every value the write paths derive, then the checks.
The same seed and size always produce the same rows; the run fails if its
row counts or checksums differ from ``expected/<size>.json``.

Usage:

    uv run python -m benchmarks.read_growth.generate --size 10000 \\
        --database-url postgresql+psycopg://... --roles-out roles.json

Synthetic text only: no model calls, never real or customer data.
"""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import time
from typing import Any
from typing import cast

import psycopg
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from benchmarks.read_growth.checks import compare_expected
from benchmarks.read_growth.checks import EXPECTED_DIR
from benchmarks.read_growth.checks import table_checksums
from benchmarks.read_growth.checks import validate_parity
from benchmarks.read_growth.checks import write_expected
from benchmarks.read_growth.derive import derive_counts_and_labels
from benchmarks.read_growth.derive import derive_embeddings
from benchmarks.read_growth.derive import derive_lifecycle
from benchmarks.read_growth.derive import derive_search_projections
from benchmarks.read_growth.indexes import build_indexes
from benchmarks.read_growth.indexes import deferrable_indexes
from benchmarks.read_growth.indexes import drop_indexes
from benchmarks.read_growth.indexes import verify_indexes
from benchmarks.read_growth.plan import DEFAULT_VECTORS_PER_TARGET
from benchmarks.read_growth.plan import minimum_size
from benchmarks.read_growth.plan import plan_counts
from benchmarks.read_growth.plan import predicate_names
from benchmarks.read_growth.plan import SEED
from benchmarks.read_growth.plan import synthetic_id
from benchmarks.read_growth.roles import FixtureCheckError
from benchmarks.read_growth.roles import resolve_roles
from benchmarks.read_growth.roles import RoleValue
from benchmarks.read_growth.roles import validate_floors
from benchmarks.read_growth.roles import validate_roles
from benchmarks.read_growth.roles import validate_views
from benchmarks.read_growth.source import create_partitions
from benchmarks.read_growth.source import prepare_session
from benchmarks.read_growth.source import write_citations
from benchmarks.read_growth.source import write_entities
from benchmarks.read_growth.source import write_facts
from benchmarks.read_growth.source import write_lineages
from benchmarks.read_growth.source import write_plan
from benchmarks.read_growth.source import write_tags
from rememberstack.adapters.postgres_p1 import PostgresP1Index
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.profiles.selfhost import _provision_query_role_password
from rememberstack.spine import AssuredOperationRegistry
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import seed_canonical_operations
from rememberstack.spine.query_space.canonical import surface_manifest_hash
from rememberstack.spine.query_space.manifest import build_hash_members
from rememberstack.surfaces.query_sandbox.saved_queries import publish_surface_hash
from rememberstack.surfaces.query_sandbox.saved_queries import seed_shipped_examples
from rememberstack.workers import P1Settings

DEPLOYMENT_ID = synthetic_id(kind="deployment", key="1")


@dataclass(frozen=True)
class GenerationResult:
    """What one run produced: its roles, recorded values and cost."""

    roles: dict[str, RoleValue]
    recorded: dict[str, Any]
    phases: dict[str, float]
    database_bytes: int


def main() -> None:
    """Parse the command line, generate, check and write the roles file."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--size", type=int, required=True, help="documents")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--roles-out", type=Path, required=True)
    parser.add_argument(
        "--vectors-per-target",
        type=int,
        default=DEFAULT_VECTORS_PER_TARGET,
        help="embedded rows per target: the pair's small-size count, same at both sizes",
    )
    parser.add_argument(
        "--rewrite-expected",
        action="store_true",
        help="record this run's counts and checksums as the expected values",
    )
    args = parser.parse_args()
    engine = create_engine(args.database_url)
    try:
        result = generate(
            engine=engine,
            size=args.size,
            vectors_per_target=args.vectors_per_target,
            rewrite_expected=args.rewrite_expected,
        )
    finally:
        engine.dispose()
    args.roles_out.write_text(json.dumps(result.roles, indent=2) + "\n")
    print(
        json.dumps(
            {
                "size": args.size,
                "total_seconds": round(sum(result.phases.values()), 1),
                "phases_seconds": result.phases,
                "database_bytes": result.database_bytes,
                "embedded": result.recorded["embedded"],
                "rows": {
                    table: values["rows"]
                    for table, values in result.recorded["tables"].items()
                },
            },
            indent=2,
        )
    )


def generate(
    *, engine: Engine, size: int, vectors_per_target: int, rewrite_expected: bool
) -> GenerationResult:
    """Build, derive and check the fixture of ``size`` documents."""
    smallest = minimum_size()
    if size < smallest:
        raise FixtureCheckError(f"the floors need at least {smallest} documents")
    if vectors_per_target < 1:
        raise FixtureCheckError("--vectors-per-target must be positive")
    phases: dict[str, float] = {}
    embedding_model = P1Settings.model_validate({}).embedding_model
    with _timed(phases=phases, name="setup"):
        _set_up_deployment(engine=engine)
    with engine.connect() as connection:
        with _timed(phases=phases, name="partitions"), connection.begin():
            prepare_session(connection=connection)
            create_partitions(connection=connection)
            deferred = deferrable_indexes(connection=connection)
            drop_indexes(connection=connection, indexes=deferred)
        with _timed(phases=phases, name="lineages"), connection.begin():
            write_plan(connection=connection, counts=plan_counts(size=size))
            write_lineages(connection=connection, deployment_id=DEPLOYMENT_ID)
        with _timed(phases=phases, name="graph"), connection.begin():
            write_tags(connection=connection, deployment_id=DEPLOYMENT_ID)
            write_entities(connection=connection, deployment_id=DEPLOYMENT_ID)
            write_facts(
                connection=connection,
                deployment_id=DEPLOYMENT_ID,
                predicates=predicate_names(),
            )
            write_citations(connection=connection, deployment_id=DEPLOYMENT_ID)
        with _timed(phases=phases, name="counts_and_labels"), connection.begin():
            derive_counts_and_labels(connection=connection, deployment_id=DEPLOYMENT_ID)
        with _timed(phases=phases, name="lifecycle"), connection.begin():
            derive_lifecycle(connection=connection, deployment_id=DEPLOYMENT_ID)
        with _timed(phases=phases, name="search_projections"), connection.begin():
            derive_search_projections(
                connection=connection,
                deployment_id=DEPLOYMENT_ID,
                embedding_model=embedding_model,
            )
        with _timed(phases=phases, name="indexes"), connection.begin():
            build_indexes(
                connection=connection,
                indexes=tuple(index for index in deferred if not index.vector),
            )
        with _timed(phases=phases, name="embeddings"), connection.begin():
            embedded = derive_embeddings(
                connection=connection,
                deployment_id=DEPLOYMENT_ID,
                embedding_model=embedding_model,
                vectors_per_target=vectors_per_target,
            )
        with _timed(phases=phases, name="vector_indexes"), connection.begin():
            build_indexes(
                connection=connection,
                indexes=tuple(index for index in deferred if index.vector),
            )
            verify_indexes(connection=connection, expected=deferred)
        with _timed(phases=phases, name="channels_and_roles"):
            PostgresP1Index(
                engine=engine, embedding_model=embedding_model
            ).configure_channels(deployment_id=DEPLOYMENT_ID, include_entity=True)
            with connection.begin():
                roles = resolve_roles(
                    connection=connection, deployment_id=DEPLOYMENT_ID
                )
    with (
        _timed(phases=phases, name="vacuum_analyze"),
        engine.connect().execution_options(isolation_level="AUTOCOMMIT") as vacuum,
    ):
        vacuum.exec_driver_sql("VACUUM (ANALYZE)")
    with engine.connect() as connection, connection.begin():
        with _timed(phases=phases, name="validate"):
            validate_views(connection=connection, roles=roles)
            validate_roles(connection=connection, roles=roles, size=size)
            validate_floors(connection=connection, roles=roles)
            validate_parity(connection=connection, deployment_id=DEPLOYMENT_ID)
        with _timed(phases=phases, name="checksums"):
            tables = table_checksums(connection=connection)
        recorded = {
            "seed": SEED,
            "size": size,
            "vectors_per_target": vectors_per_target,
            "embedded": embedded,
            "roles": roles,
            "tables": tables,
        }
        database_bytes = int(
            connection.exec_driver_sql(
                "SELECT pg_database_size(current_database())"
            ).scalar_one()
        )
    expected_path = EXPECTED_DIR / f"{size}.json"
    if rewrite_expected:
        write_expected(expected_path=expected_path, actual=recorded)
    else:
        compare_expected(expected_path=expected_path, actual=recorded)
    return GenerationResult(
        roles=roles, recorded=recorded, phases=phases, database_bytes=database_bytes
    )


@contextmanager
def _timed(*, phases: dict[str, float], name: str) -> Iterator[None]:
    """Record one phase's wall time and report it on stderr as it ends."""
    started = time.monotonic()
    yield
    phases[name] = round(time.monotonic() - started, 1)
    print(f"{name}: {phases[name]} s", file=sys.stderr, flush=True)


def _set_up_deployment(*, engine: Engine) -> None:
    """Bootstrap the deployment as self-host setup does, into an empty database."""
    with engine.connect() as connection:
        if connection.execute(text("SELECT count(*) FROM deployments")).scalar_one():
            raise FixtureCheckError("the database already holds a deployment")
    DeploymentBootstrapper(engine=engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=DEPLOYMENT_ID,
            slug="read-growth",
            name="read-growth fixture",
            default_language="en",
            raw_bucket="s3://read-growth-raw",
            artifacts_bucket="s3://read-growth-artifacts",
            corpusfs_bucket="s3://read-growth-corpusfs",
        ),
        sole_deployment=True,
    )
    seed_canonical_operations(
        registry=AssuredOperationRegistry(engine=engine), deployment_id=DEPLOYMENT_ID
    )
    manifest_hash = surface_manifest_hash(build_hash_members())
    with engine.connect() as connection:
        raw = cast("psycopg.Connection", connection.connection.dbapi_connection)
        publish_surface_hash(
            connection=raw,
            deployment_id=DEPLOYMENT_ID,
            manifest_hash=manifest_hash,
            actor="selfhost-setup",
        )
        seed_shipped_examples(
            connection=raw, deployment_id=DEPLOYMENT_ID, manifest_hash=manifest_hash
        )
        _provision_query_role_password(connection=raw, engine=engine)
        raw.commit()


if __name__ == "__main__":
    main()
