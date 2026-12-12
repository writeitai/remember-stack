"""D181's migration path, run below D182 (§10).

These proofs upgrade and downgrade through p9_77_0098 to p9_79_0100 on a
populated database. Their rows carry ``deployment_id`` and two deployments
share the database, as they could before D182 (p9_80_0101), so they never
upgrade past p9_79_0100. The head's stored survivors are proved in
``test_entity_survivors_pg.py``.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import sleep
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from rememberstack.spine.migrations.versions.p9_56_0077_keyed_memory_survivor import (
    MEMORY_SURVIVOR_DDL,
)
from rememberstack.spine.migrations.versions.p9_78_0099_backfill_entity_survivors import (
    BACKFILL_BATCH_SIZE,
)
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_FIRST = UUID("d1810000-0000-0000-0000-000000000001")
_SECOND = UUID("d1810000-0000-0000-0000-000000000002")
_BEFORE_D182 = "p9_79_0100"
"""The last revision whose rows carry ``deployment_id``."""

_WALK = MEMORY_SURVIVOR_DDL.split(") AS\n", 1)[1].split(";\nCOMMENT", 1)[0]
"""The pre-D181 recursive walk: the oracle every check compares with."""


def _database_url() -> str:
    try:
        return load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D181 proofs")


def _config(*, database_url: str) -> Config:
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Two deployments at p9_79_0100; the database ends at head again."""
    database_url = _database_url()
    config = _config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision=_BEFORE_D182)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        for deployment_id, slug in ((_FIRST, "d181-first"), (_SECOND, "d181-second")):
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES (:d, :slug,"
                    " 'D181 migration proofs', 'mem://raw', 'mem://artifacts',"
                    " 'mem://corpusfs')"
                ),
                {"d": deployment_id, "slug": slug},
            )
    try:
        yield engine
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def _entities(
    *, engine: Engine, count: int, deployment_id: UUID = _FIRST
) -> list[UUID]:
    """Active entities without redirects, in ascending ID order."""
    ids = sorted(uuid4() for _ in range(count))
    with engine.begin() as connection:
        for index, entity_id in enumerate(ids):
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name) VALUES (:e, :d, :n, :n)"
                ),
                {"e": entity_id, "d": deployment_id, "n": f"entity {index}"},
            )
    return ids


def _redirect(
    *, engine: Engine, pairs: dict[UUID, UUID | None], deployment_id: UUID = _FIRST
) -> None:
    """Set several redirects in one statement, as a forget sweep does."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities AS entity SET merged_into = CAST(change.target AS uuid),"
                " status = CASE WHEN change.target IS NULL THEN 'active'"
                " ELSE 'merged' END::entity_status"
                " FROM unnest(CAST(:members AS uuid[]), CAST(:targets AS text[]))"
                "   AS change(member, target)"
                " WHERE entity.deployment_id = :d AND entity.entity_id = change.member"
            ),
            {
                "d": deployment_id,
                "members": list(pairs),
                "targets": [None if t is None else str(t) for t in pairs.values()],
            },
        )


def _differences(*, connection: Connection, deployment_id: UUID) -> list[str]:
    """Every way the view and the table differ from the walk, both directions."""
    checks = {
        "view rows the walk lacks": f"""
            SELECT deployment_id, entity_id, survivor_entity_id
            FROM v_memory_entity_survivor WHERE deployment_id = :d
            EXCEPT ALL
            SELECT * FROM ({_WALK})
            AS walk(deployment_id, entity_id, survivor_entity_id) WHERE walk.deployment_id = :d""",
        "walk rows the view lacks": f"""
            SELECT * FROM ({_WALK})
            AS walk(deployment_id, entity_id, survivor_entity_id) WHERE walk.deployment_id = :d
            EXCEPT ALL
            SELECT deployment_id, entity_id, survivor_entity_id
            FROM v_memory_entity_survivor WHERE deployment_id = :d""",
        "table rows the walk lacks": f"""
            SELECT deployment_id, member_entity_id, terminal_entity_id
            FROM entity_survivors WHERE deployment_id = :d
            EXCEPT ALL
            SELECT * FROM ({_WALK})
            AS walk(deployment_id, entity_id, survivor_entity_id)
            WHERE walk.deployment_id = :d""",
        "walk members the table lacks": f"""
            SELECT * FROM ({_WALK})
            AS walk(deployment_id, entity_id, survivor_entity_id)
            WHERE walk.deployment_id = :d
            EXCEPT ALL
            SELECT deployment_id, member_entity_id, terminal_entity_id
            FROM entity_survivors WHERE deployment_id = :d""",
    }
    return [
        f"{name}: {rows}"
        for name, sql in checks.items()
        if (rows := connection.execute(text(sql), {"d": deployment_id}).all())
    ]


def _assert_exact(*, engine: Engine) -> None:
    with engine.connect() as connection:
        for deployment_id in (_FIRST, _SECOND):
            assert (
                _differences(connection=connection, deployment_id=deployment_id) == []
            )


def _upgrade_with_timeout(*, seconds: str, revision: str = _BEFORE_D182) -> None:
    config = _config(database_url=_database_url())
    config.set_main_option("migration_lock_timeout_seconds", seconds)
    command.upgrade(config=config, revision=revision)


def _bulk_entities(*, engine: Engine, count: int) -> list[UUID]:
    """Many active entities of the first deployment, in ascending ID order."""
    with engine.begin() as connection:
        return sorted(
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                    " normalized_name)"
                    " SELECT md5(:d || ':' || n)::uuid, CAST(:d AS uuid), 'bulk ' || n,"
                    " 'bulk ' || n"
                    " FROM generate_series(1, :count) AS n RETURNING entity_id"
                ),
                {"d": str(_FIRST), "count": count},
            ).scalars()
        )


def _stored_rows(*, engine: Engine, deployment_id: UUID = _FIRST) -> int:
    with engine.connect() as connection:
        return int(
            connection.execute(
                text("SELECT count(*) FROM entity_survivors WHERE deployment_id = :d"),
                {"d": deployment_id},
            ).scalar_one()
        )


def test_upgrade_backfills_resumes_drains_and_downgrades(
    database_engine: Engine,
) -> None:
    """The migration path of §10 on a populated database, end to end."""
    config = _config(database_url=_database_url())
    command.downgrade(config=config, revision="p9_76_0097")
    with database_engine.connect() as connection:
        assert connection.execute(
            text("SELECT to_regclass('public.entity_survivors') IS NULL")
        ).scalar_one()
    bulk = _bulk_entities(engine=database_engine, count=2 * BACKFILL_BATCH_SIZE + 500)
    a, b, c = _entities(engine=database_engine, count=3)
    x, y = _entities(engine=database_engine, count=2, deployment_id=_SECOND)
    everything = sorted([*bulk, a, b, c])
    in_second_batch = everything[BACKFILL_BATCH_SIZE + BACKFILL_BATCH_SIZE // 2]
    # A merged member in the last batch, written after the reader's snapshot.
    late = everything[-1]
    _redirect(engine=database_engine, pairs={b: a, c: b, late: a})
    _redirect(engine=database_engine, pairs={y: x}, deployment_id=_SECOND)
    previous = _schema(engine=database_engine)

    def interrupt_the_second_batch() -> None:
        """The first batch commits; an uncommitted row stops the second."""
        command.upgrade(config=config, revision="p9_77_0098")
        with database_engine.connect() as blocker:
            blocker.execute(
                text("INSERT INTO entity_survivors VALUES (:d, :e, :e)"),
                {"d": _FIRST, "e": in_second_batch},
            )
            with pytest.raises(DBAPIError) as timed_out:
                _upgrade_with_timeout(seconds="0.1", revision="p9_78_0099")
            assert getattr(timed_out.value.orig, "sqlstate", None) == "55P03"
            blocker.rollback()
        assert _version(engine=database_engine) == "p9_77_0098"
        stored = _stored_rows(engine=database_engine)
        assert BACKFILL_BATCH_SIZE <= stored < len(everything)

    # A downgrade from a partial backfill restores the previous schema.
    interrupt_the_second_batch()
    command.downgrade(config=config, revision="p9_76_0097")
    assert _schema(engine=database_engine) == previous

    # A REPEATABLE READ snapshot taken before the last batch commits keeps the
    # walks in place until it ends; the resumed backfill completes meanwhile.
    interrupt_the_second_batch()
    views = (
        "v_memory_entity_survivor",
        "memory_v1.entities_current",
        "rememberstack_graph_internal.entities_live",
    )
    group = {"d": _FIRST, "a": a}
    reader = database_engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    )
    try:
        reader.exec_driver_sql("SELECT now()")
        with pytest.raises(DBAPIError) as drained:
            _upgrade_with_timeout(seconds="0.1")
        assert getattr(drained.value.orig, "sqlstate", None) == "55P03"
        assert _version(engine=database_engine) == "p9_78_0099"
        assert _stored_rows(engine=database_engine) == len(everything)
        assert not any(_reads_table(engine=database_engine, view=v) for v in views)
        # The reader's snapshot lacks the last batch's rows, so a switched
        # view would miss late; the walk still returns it.
        assert (
            reader.execute(
                text(
                    "SELECT count(*) FROM entity_survivors"
                    " WHERE deployment_id = :d AND member_entity_id = :late"
                ),
                {"d": _FIRST, "late": late},
            ).scalar_one()
            == 0
        )
        assert set(
            reader.execute(
                text(
                    "SELECT entity_id FROM v_memory_entity_survivor"
                    " WHERE deployment_id = :d AND survivor_entity_id = :a"
                ),
                group,
            ).scalars()
        ) == {a, b, c, late}
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(_upgrade_with_timeout, seconds="3")
            sleep(0.3)
            assert not pending.done(), "the drain did not wait for the open snapshot"
            reader.rollback()
            pending.result(timeout=30)
    finally:
        reader.close()
    assert all(_reads_table(engine=database_engine, view=v) for v in views)
    with database_engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as connection:
        assert set(
            connection.execute(
                text(
                    "SELECT entity_id FROM v_memory_entity_survivor"
                    " WHERE deployment_id = :d AND survivor_entity_id = :a"
                ),
                group,
            ).scalars()
        ) == {a, b, c, late}
    _assert_exact(engine=database_engine)

    with database_engine.begin() as connection:  # a seeded reconciliation run
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id, deployment_id,"
                " target_kind, target_id, stage, component_version, content_hash)"
                " VALUES (:p, :d, 'stored_values', :t, 'reconcile_stored_values',"
                " 'rememberstack.stored_values/v1', 'rememberstack.stored_values/v1')"
            ),
            {"p": uuid4(), "d": _FIRST, "t": uuid4()},
        )
    command.downgrade(config=config, revision="p9_76_0097")
    with database_engine.connect() as connection:
        assert connection.execute(
            text("SELECT to_regclass('public.entity_survivors') IS NULL")
        ).scalar_one()
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM processing_state"
                    " WHERE stage = 'reconcile_stored_values'"
                )
            ).scalar_one()
            == 0
        )
    command.upgrade(config=config, revision=_BEFORE_D182)
    _assert_exact(engine=database_engine)


def _schema(*, engine: Engine) -> dict[str, list[tuple[str, ...]]]:
    """The engine's schema objects, apart from enum labels, which cannot be dropped."""
    queries = {
        "relations": "SELECT n.nspname, c.relname, c.relkind::text FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')",
        "functions": "SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid)"
        " FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')",
        "triggers": "SELECT tgrelid::regclass::text, tgname FROM pg_trigger"
        " WHERE NOT tgisinternal",
        "views": "SELECT c.oid::regclass::text, pg_get_viewdef(c.oid) FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE c.relkind IN ('v', 'm')"
        " AND n.nspname NOT IN ('pg_catalog', 'information_schema')",
        "grants": "SELECT c.oid::regclass::text, coalesce(c.relacl::text, '')"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')",
    }
    with engine.connect() as connection:
        return {
            name: sorted(
                tuple(str(value) for value in row)
                for row in connection.exec_driver_sql(query)
            )
            for name, query in queries.items()
        }


def _version(*, engine: Engine) -> str:
    with engine.connect() as connection:
        return str(
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        )


def _reads_table(*, engine: Engine, view: str) -> bool:
    with engine.connect() as connection:
        return bool(
            connection.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_rewrite AS rule"
                    " JOIN pg_depend AS dependency"
                    "   ON dependency.classid = 'pg_rewrite'::regclass"
                    "  AND dependency.objid = rule.oid"
                    " WHERE rule.ev_class = CAST(:view AS regclass)"
                    "   AND dependency.refobjid IN ("
                    "     to_regclass('public.entity_survivors'),"
                    "     to_regclass('public.v_memory_entity_survivor'))"
                    "   AND dependency.refobjid <> rule.ev_class)"
                ),
                {"view": view},
            ).scalar_one()
        )


def _downgrade_with_timeout(*, seconds: str, revision: str) -> None:
    config = _config(database_url=_database_url())
    config.set_main_option("migration_lock_timeout_seconds", seconds)
    command.downgrade(config=config, revision=revision)


def test_an_interrupted_downgrade_can_be_finished_in_either_direction(
    database_engine: Engine,
) -> None:
    """The head's stamp never marks a partly restored schema (§10.2).

    The third revision's downgrade moves only the stamp; the backfill's
    restores the walks one view at a time and may stop between them. That
    state is also the one an upgrade leaves when it stops between switches.
    """
    config = _config(database_url=_database_url())
    a, b = _entities(engine=database_engine, count=2)
    _redirect(engine=database_engine, pairs={b: a})
    views = (
        "v_memory_entity_survivor",
        "memory_v1.entities_current",
        "rememberstack_graph_internal.entities_live",
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO saved_query_registry_state"
                " (deployment_id, surface_manifest_hash, updated_at)"
                " VALUES (:d, 'previous-hash', now())"
                " ON CONFLICT (deployment_id) DO UPDATE"
                " SET surface_manifest_hash = 'previous-hash'"
            ),
            {"d": _FIRST},
        )
    for finish in ("rerun", "downgrade"):
        command.downgrade(config=config, revision="p9_78_0099")
        assert _version(engine=database_engine) == "p9_78_0099"
        assert all(_reads_table(engine=database_engine, view=v) for v in views)
        # A reader of the survivor view stops the restoration at its last view.
        with database_engine.connect() as reader:
            reader.execute(text("SELECT 1 FROM v_memory_entity_survivor LIMIT 1"))
            with pytest.raises(DBAPIError) as stopped:
                _downgrade_with_timeout(seconds="0.1", revision="p9_76_0097")
            assert getattr(stopped.value.orig, "sqlstate", None) == "55P03"
            reader.rollback()
        assert _version(engine=database_engine) == "p9_78_0099"
        assert [_reads_table(engine=database_engine, view=v) for v in views] == [
            True,
            False,
            False,
        ]
        _assert_exact(engine=database_engine)
        if finish == "rerun":
            _upgrade_with_timeout(seconds="3")
            assert _version(engine=database_engine) == "p9_79_0100"
            assert all(_reads_table(engine=database_engine, view=v) for v in views)
        else:
            command.downgrade(config=config, revision="p9_76_0097")
            assert not any(_reads_table(engine=database_engine, view=v) for v in views)
            command.upgrade(config=config, revision=_BEFORE_D182)
        _assert_exact(engine=database_engine)
    with database_engine.connect() as connection:  # only setup publishes a hash
        assert (
            connection.execute(
                text(
                    "SELECT surface_manifest_hash FROM saved_query_registry_state"
                    " WHERE deployment_id = :d"
                ),
                {"d": _FIRST},
            ).scalar_one()
            == "previous-hash"
        )
