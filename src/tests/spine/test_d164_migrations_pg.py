"""PostgreSQL 18 acceptance proofs for the D164 online salience index migration."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic
from time import sleep
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("d164a000-0000-0000-0000-000000000001")
_V2_INDEXES = (
    "ix_observations_profile_salience_v2",
    "ix_relations_profile_subject_salience_v2",
    "ix_relations_profile_object_salience_v2",
)
_LEGACY_INDEXES = (
    "ix_observations_profile_salience",
    "ix_relations_profile_subject_salience",
    "ix_relations_profile_object_salience",
)


def _database_url() -> str:
    try:
        return load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D164 migration proofs")


def _alembic_config(*, database_url: str) -> Config:
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


@pytest.fixture(scope="module")
def migration_engine() -> Iterator[tuple[Engine, Config]]:
    """Provide a PostgreSQL 18 engine and Alembic config, leaving head intact at exit."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine, config
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def _seed_plain_rows(*, engine: Engine) -> tuple[UUID, UUID, UUID]:
    """Seed one deployment with two entities, one observation, and one relation.

    The rows are written in the pre-D182 shape of ``p9_60_0081``, which the
    current bootstrapper no longer writes, so the deployment and the one
    predicate the relation needs are inserted directly.
    """
    e1, e2 = uuid4(), uuid4()
    obs_id, rel_id = uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                " artifacts_bucket, corpusfs_bucket) VALUES (:d,"
                " 'd164-migration-test', 'D164 migration proofs', 'mem://raw',"
                " 'mem://artifacts', 'mem://corpusfs')"
            ),
            {"d": _DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                "INSERT INTO predicates (deployment_id, predicate, description, tier)"
                " VALUES (:d, 'works_for', 'Employment.', 'core')"
            ),
            {"d": _DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES (:e1, :d, 'Alpha', 'alpha'),"
                " (:e2, :d, 'Beta', 'beta')"
            ),
            {"e1": e1, "e2": e2, "d": _DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:obs, :d, :e1, 'Alpha exists', 1, 'd164-test')"
            ),
            {"obs": obs_id, "d": _DEPLOYMENT_ID, "e1": e1},
        )
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:rel, :d, :e1, 'works_for', :e2, 1,"
                " 'd164-test')"
            ),
            {"rel": rel_id, "d": _DEPLOYMENT_ID, "e1": e1, "e2": e2},
        )
    return e1, obs_id, rel_id


def test_d164_target_tables_are_plain_and_offline_sql_mode_is_refused(
    migration_engine: tuple[Engine, Config],
) -> None:
    """Both target tables must be plain heap tables (relkind='r') and --sql refused."""
    engine, config = migration_engine
    with engine.connect() as connection:
        relkinds = {
            str(relname): str(relkind)
            for relname, relkind in connection.execute(
                text(
                    "SELECT c.relname, c.relkind FROM pg_class c"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace"
                    " WHERE n.nspname = 'public'"
                    "   AND c.relname IN ('observations', 'relations')"
                )
            ).all()
        }
    assert relkinds == {"observations": "r", "relations": "r"}

    with pytest.raises(RuntimeError, match="online migration"):
        command.upgrade(config=config, revision="p9_60_0081:p9_61_0082", sql=True)
    with pytest.raises(RuntimeError, match="online migration"):
        command.downgrade(config=config, revision="p9_61_0082:p9_60_0081", sql=True)


def test_d164_migration_resumes_invalid_and_reuses_valid_and_refuses_collisions(
    migration_engine: tuple[Engine, Config],
) -> None:
    """Invalid own-named v2 index rebuilds, valid v2 index reuses, collisions raise."""
    engine, config = migration_engine
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_60_0081")
    _e1, obs_id, _rel_id = _seed_plain_rows(engine=engine)

    # 1. Pre-seed a valid matching ix_relations_profile_subject_salience_v2 (to test reuse).
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(
            "CREATE INDEX CONCURRENTLY ix_relations_profile_subject_salience_v2"
            " ON public.relations"
            " (deployment_id, subject_entity_id, evidence_count DESC,"
            "  updated_at DESC, relation_id)"
            " WHERE invalidated_at IS NULL AND evidence_count > 0"
        )
        valid_oid_before = int(
            conn.exec_driver_sql(
                "SELECT 'public.ix_relations_profile_subject_salience_v2'::regclass::oid"
            ).scalar_one()
        )

    # 2. Pre-seed a real cancelled/invalid own-named ix_observations_profile_salience_v2.
    ready = Event()
    backend: list[int] = []

    def _cancelled_create() -> str:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            backend.append(
                int(conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())
            )
            ready.set()
            try:
                conn.exec_driver_sql(
                    "CREATE INDEX CONCURRENTLY ix_observations_profile_salience_v2"
                    " ON public.observations"
                    " (deployment_id, subject_entity_id, evidence_count DESC,"
                    "  updated_at DESC, observation_id)"
                    " WHERE invalidated_at IS NULL AND evidence_count > 0"
                )
            except DBAPIError as exc:
                return str(getattr(exc.orig, "sqlstate", None))
        return "unexpected_success"

    with engine.connect() as blocker, ThreadPoolExecutor(max_workers=1) as executor:
        blocker.execute(
            text(
                "UPDATE observations SET statement = statement"
                " WHERE observation_id = :obs"
            ),
            {"obs": obs_id},
        )
        future = executor.submit(_cancelled_create)
        assert ready.wait(timeout=5)
        try:
            deadline = monotonic() + 10
            while monotonic() < deadline:
                with engine.connect() as inspector:
                    exists = inspector.execute(
                        text(
                            "SELECT indisvalid FROM pg_index"
                            " WHERE indexrelid = to_regclass('public.ix_observations_profile_salience_v2')"
                        )
                    ).scalar_one_or_none()
                if exists is False:
                    break
                sleep(0.05)
            else:
                pytest.fail(
                    "cancelled CREATE INDEX CONCURRENTLY did not leave invalid index"
                )
            with engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as killer:
                killer.execute(
                    text("SELECT pg_cancel_backend(:pid)"), {"pid": backend[0]}
                )
            sqlstate = future.result(timeout=10)
            assert sqlstate == "57014"
        finally:
            blocker.rollback()

    with engine.connect() as conn:
        invalid_state = conn.execute(
            text(
                "SELECT indisvalid FROM pg_index"
                " WHERE indexrelid = 'public.ix_observations_profile_salience_v2'::regclass"
            )
        ).scalar_one()
    assert invalid_state is False

    # 3. Pre-seed a colliding foreign object on ix_relations_profile_object_salience_v2.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(
            "CREATE INDEX ix_relations_profile_object_salience_v2"
            " ON public.relations (deployment_id, object_entity_id)"
        )
        foreign_def = conn.exec_driver_sql(
            "SELECT pg_get_indexdef('public.ix_relations_profile_object_salience_v2'::regclass)"
        ).scalar_one()

    with pytest.raises(RuntimeError, match="collides with a different object"):
        command.upgrade(config=config, revision="p9_61_0082")

    # Foreign object must remain untouched, and legacy indexes must NOT be dropped yet.
    with engine.connect() as conn:
        assert (
            conn.exec_driver_sql(
                "SELECT pg_get_indexdef('public.ix_relations_profile_object_salience_v2'::regclass)"
            ).scalar_one()
            == foreign_def
        )
        for legacy in _LEGACY_INDEXES:
            assert (
                conn.execute(
                    text("SELECT to_regclass(:name)"), {"name": f"public.{legacy}"}
                ).scalar_one()
                is not None
            )

    # 4. Remove the foreign collision and rerun upgrade: resumes cleanly!
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(
            "DROP INDEX public.ix_relations_profile_object_salience_v2"
        )

    command.upgrade(config=config, revision="p9_61_0082")

    with engine.connect() as conn:
        for name in _V2_INDEXES:
            ready_flag = conn.execute(
                text(
                    "SELECT indisvalid AND indisready AND indislive"
                    " FROM pg_index WHERE indexrelid = to_regclass(:name)"
                ),
                {"name": f"public.{name}"},
            ).scalar_one()
            assert ready_flag is True
        # The pre-existing valid subject index was reused without rebuilding.
        valid_oid_after = int(
            conn.exec_driver_sql(
                "SELECT 'public.ix_relations_profile_subject_salience_v2'::regclass::oid"
            ).scalar_one()
        )
        assert valid_oid_after == valid_oid_before
        # All three legacy p9_16_0037 indexes are gone.
        for legacy in _LEGACY_INDEXES:
            assert (
                conn.execute(
                    text("SELECT to_regclass(:name)"), {"name": f"public.{legacy}"}
                ).scalar_one()
                is None
            )


def test_d164_migration_takes_no_access_exclusive_lock_under_concurrent_rw(
    migration_engine: tuple[Engine, Config],
) -> None:
    """Short committed reads/writes continue uninterrupted and pg_locks sees zero AccessExclusiveLock."""
    engine, config = migration_engine
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_60_0081")
    e1, obs_id, rel_id = _seed_plain_rows(engine=engine)
    # Add enough rows so concurrent index build does real work across both tables.
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " SELECT gen_random_uuid(), :d, :e1, 'obs ' || g, (g % 5) + 1, 'd164'"
                " FROM generate_series(1, 3000) AS g"
            ),
            {"d": _DEPLOYMENT_ID, "e1": e1},
        )
        conn.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version)"
                " SELECT gen_random_uuid(), :d, :e1, 'works_for', :e1, (g % 5) + 1, 'd164'"
                " FROM generate_series(1, 3000) AS g"
            ),
            {"d": _DEPLOYMENT_ID, "e1": e1},
        )

    stop = Event()
    observed_aex_locks: list[tuple[str, str, bool]] = []
    max_rw_latency_s = 0.0
    rw_iterations = 0
    lock_samples = 0

    def _concurrent_rw_loop() -> tuple[int, float]:
        nonlocal max_rw_latency_s, rw_iterations
        count = 0
        worst = 0.0
        while not stop.is_set():
            started = monotonic()
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "SELECT count(*) FROM observations WHERE observation_id = :obs"
                    ),
                    {"obs": obs_id},
                ).scalar_one()
                conn.execute(
                    text(
                        "UPDATE observations SET updated_at = now()"
                        " WHERE observation_id = :obs"
                    ),
                    {"obs": obs_id},
                )
                conn.execute(
                    text("SELECT count(*) FROM relations WHERE relation_id = :rel"),
                    {"rel": rel_id},
                ).scalar_one()
                conn.execute(
                    text(
                        "UPDATE relations SET updated_at = now()"
                        " WHERE relation_id = :rel"
                    ),
                    {"rel": rel_id},
                )
            elapsed = monotonic() - started
            worst = max(worst, elapsed)
            count += 1
            sleep(0.002)
        rw_iterations = count
        max_rw_latency_s = worst
        return count, worst

    def _lock_sampler() -> int:
        nonlocal lock_samples
        samples = 0
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            while not stop.is_set():
                rows = conn.execute(
                    text(
                        "SELECT c.relname, l.mode, l.granted"
                        " FROM pg_locks l"
                        " JOIN pg_class c ON c.oid = l.relation"
                        " JOIN pg_namespace n ON n.oid = c.relnamespace"
                        " WHERE n.nspname = 'public'"
                        "   AND c.relname IN ('observations', 'relations')"
                        "   AND l.mode = 'AccessExclusiveLock'"
                    )
                ).all()
                for relname, mode, granted in rows:
                    observed_aex_locks.append((str(relname), str(mode), bool(granted)))
                samples += 1
                sleep(0.001)
        lock_samples = samples
        return samples

    with ThreadPoolExecutor(max_workers=2) as executor:
        rw_future = executor.submit(_concurrent_rw_loop)
        lock_future = executor.submit(_lock_sampler)
        sleep(0.02)
        try:
            command.upgrade(config=config, revision="p9_61_0082")
        finally:
            stop.set()
        rw_count, rw_worst = rw_future.result(timeout=15)
        sample_count = lock_future.result(timeout=15)

    assert rw_count > 0
    assert sample_count > 0
    assert observed_aex_locks == []
    assert rw_worst < 2.0
