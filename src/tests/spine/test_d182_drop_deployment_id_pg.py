"""PostgreSQL proofs for the D182 migration that drops ``deployment_id`` (p9_80_0101)."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
from threading import Event
from time import monotonic
from time import sleep
from uuid import UUID

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_BEFORE = "p9_79_0100"
_HEAD = "p9_80_0101"
_DEPLOYMENT_ID = UUID("d1820000-0000-0000-0000-000000000001")
_OTHER_DEPLOYMENT_ID = UUID("d1820000-0000-0000-0000-000000000002")
_DOC_ID = UUID("d1820000-0000-0000-0000-000000000003")
_VERSION_ID = UUID("d1820000-0000-0000-0000-000000000004")
_TAG_ID = UUID("d1820000-0000-0000-0000-000000000005")
_ENTITY_ID = UUID("d1820000-0000-0000-0000-000000000006")

_INSERT_DEPLOYMENT = (
    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
    " artifacts_bucket, corpusfs_bucket) VALUES (:d, :slug, 'D182 proofs',"
    " 'mem://raw', 'mem://artifacts', 'mem://corpusfs')"
)

# Grants on the objects the upgrade drops and recreates: every view and
# function of the query space, the private views and the graph schema, and the
# graph role's column grant on the survivor view. Functions are keyed by name
# because D182 changes their argument lists.
_GRANTS = """
SELECT format('%I.%I', n.nspname, c.relname), '', pg_get_userbyid(acl.grantee),
       acl.privilege_type, acl.is_grantable
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
CROSS JOIN LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) AS acl
WHERE c.relkind = 'v'
  AND n.nspname IN ('memory_v1', 'public', 'rememberstack_graph_internal')
UNION ALL
SELECT 'public.v_memory_entity_survivor', a.attname, pg_get_userbyid(acl.grantee),
       acl.privilege_type, acl.is_grantable
FROM pg_attribute AS a
CROSS JOIN LATERAL aclexplode(a.attacl) AS acl
WHERE a.attrelid = 'public.v_memory_entity_survivor'::regclass
  AND a.attname <> 'deployment_id' AND NOT a.attisdropped
UNION ALL
SELECT format('%I.%I', n.nspname, p.proname), '', pg_get_userbyid(acl.grantee),
       acl.privilege_type, acl.is_grantable
FROM pg_proc AS p
JOIN pg_namespace AS n ON n.oid = p.pronamespace
CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) AS acl
WHERE n.nspname IN ('memory_v1', 'rememberstack_graph_internal')
   OR p.proname IN ('document_periodised_at', 'document_effective_intervals_at',
                    'refresh_document_version_scope', 'upsert_document_entity_binding',
                    'entity_survivor_terminal', 'refresh_entity_survivors',
                    'entity_survivors_expected', 'reconcile_entity_survivors',
                    'maintain_entity_survivors')
"""

# Default privileges a deployment may hold for its migration role; the
# recreated objects must not pick them up.
_WIDE_DEFAULTS = (
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public, memory_v1"
    " {verb} SELECT ON TABLES {direction} PUBLIC",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public, memory_v1"
    " {verb} EXECUTE ON FUNCTIONS {direction} PUBLIC",
)

_DEPLOYMENT_ID_COLUMNS = """
SELECT format('%I.%I', n.nspname, c.relname)
FROM pg_attribute AS a
JOIN pg_class AS c ON c.oid = a.attrelid
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE a.attname = 'deployment_id' AND a.attnum > 0 AND NOT a.attisdropped
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'c')
  AND n.nspname IN ('public', 'memory_v1', 'rememberstack_graph_internal')
ORDER BY 1
"""


@pytest.fixture(scope="module")
def migration_engine() -> Iterator[tuple[Engine, Config]]:
    """A PostgreSQL engine and Alembic config, leaving head intact at exit."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D182 migration proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    engine = create_engine(database_url)
    try:
        yield engine, config
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def _revision(engine: Engine) -> str:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()


def _seed_before(*, engine: Engine, config: Config) -> None:
    """At ``p9_79_0100``, one deployment and rows that still carry its id."""
    reset_database(config=config)
    command.upgrade(config=config, revision=_BEFORE)
    values = {
        "d": _DEPLOYMENT_ID,
        "doc": _DOC_ID,
        "version": _VERSION_ID,
        "tag": _TAG_ID,
        "entity": _ENTITY_ID,
    }
    with engine.begin() as connection:
        connection.execute(text(_INSERT_DEPLOYMENT), {**values, "slug": "d182"})
        for statement in (
            "INSERT INTO content_objects (deployment_id, content_hash, mime, raw_uri)"
            " VALUES (:d, 'd182-hash', 'text/plain', 'mem://raw/d182')",
            "INSERT INTO documents (doc_id, deployment_id, source_kind, title)"
            " VALUES (:doc, :d, 'upload', 'Travel policy')",
            "INSERT INTO document_versions (version_id, deployment_id, doc_id,"
            " content_hash, version_no) VALUES (:version, :d, :doc, 'd182-hash', 1)",
            "UPDATE documents SET current_version_id = :version WHERE doc_id = :doc",
            "INSERT INTO tags (deployment_id, tag_id, name, description)"
            " VALUES (:d, :tag, 'policy', 'Company policy')",
            "INSERT INTO document_tags (deployment_id, doc_id, tag_id)"
            " VALUES (:d, :doc, :tag)",
            "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
            " normalized_name) VALUES (:entity, :d, 'Acme', 'acme')",
            "INSERT INTO perimeter_state (deployment_id, seq, document)"
            """ VALUES (:d, 7, '{"seq": 7}')""",
            "INSERT INTO saved_query_registry_state (deployment_id,"
            " surface_manifest_hash) VALUES (:d, 'manifest-hash')",
        ):
            connection.execute(text(statement), values)


def _grants(engine: Engine) -> set[tuple[str, str, str, str, bool]]:
    with engine.connect() as connection:
        return {tuple(row) for row in connection.execute(text(_GRANTS))}  # type: ignore[misc]


def test_the_upgrade_keeps_rows_and_grants_and_the_column_only_on_deployments(
    migration_engine: tuple[Engine, Config],
) -> None:
    engine, config = migration_engine
    _seed_before(engine=engine, config=config)
    grants_before = _grants(engine)

    with engine.begin() as connection:
        for statement in _WIDE_DEFAULTS:
            connection.execute(text(statement.format(verb="GRANT", direction="TO")))
    try:
        command.upgrade(config=config, revision="head")
    finally:
        with engine.begin() as connection:
            for statement in _WIDE_DEFAULTS:
                connection.execute(
                    text(statement.format(verb="REVOKE", direction="FROM"))
                )

    assert _revision(engine) == _HEAD
    with engine.connect() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar_one()
        rows = {
            name: connection.execute(text(query)).all()
            for name, query in {
                "deployments": "SELECT deployment_id FROM deployments",
                "documents": "SELECT doc_id, current_version_id, title FROM documents",
                "document_versions": "SELECT version_id, doc_id FROM document_versions",
                "tags": "SELECT tag_id, name FROM tags",
                "document_tags": "SELECT doc_id, tag_id FROM document_tags",
                "entities": "SELECT entity_id, canonical_name FROM entities",
                "entity_survivors": (
                    "SELECT member_entity_id, terminal_entity_id FROM entity_survivors"
                ),
                "perimeter_state": "SELECT singleton, seq FROM perimeter_state",
                "saved_query_registry_state": (
                    "SELECT singleton, surface_manifest_hash"
                    " FROM saved_query_registry_state"
                ),
            }.items()
        }
        columns = connection.execute(text(_DEPLOYMENT_ID_COLUMNS)).scalars().all()
    assert {name: [tuple(row) for row in found] for name, found in rows.items()} == {
        "deployments": [(_DEPLOYMENT_ID,)],
        "documents": [(_DOC_ID, _VERSION_ID, "Travel policy")],
        "document_versions": [(_VERSION_ID, _DOC_ID)],
        "tags": [(_TAG_ID, "policy")],
        "document_tags": [(_DOC_ID, _TAG_ID)],
        "entities": [(_ENTITY_ID, "Acme")],
        "entity_survivors": [(_ENTITY_ID, _ENTITY_ID)],
        "perimeter_state": [(True, 7)],
        "saved_query_registry_state": [(True, "manifest-hash")],
    }
    assert columns == ["public.deployments"]

    assert _grants(engine) == grants_before
    query_role = f"rememberstack_query_{database}"
    graph_role = f"rememberstack_graph_{database}"
    assert {
        ("public.v_memory_entity_survivor", "entity_id", graph_role, "SELECT", False),
        (
            "public.v_memory_entity_survivor",
            "survivor_entity_id",
            graph_role,
            "SELECT",
            False,
        ),
        ("memory_v1.entities_current", "", query_role, "SELECT", False),
        ("memory_v1.graph_neighborhood", "", query_role, "EXECUTE", False),
        ("memory_v1.versions_in_scope", "", query_role, "EXECUTE", False),
    } <= grants_before

    # D181's triggers and reconciliation run without the column: a merge
    # moves the stored survivor, and the reconciliation finds nothing to repair.
    merged = UUID("18200000-0000-0000-0000-0000000000e2")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, canonical_name, normalized_name)"
                " VALUES (:merged, 'Acme Corp', 'acme corp')"
            ),
            {"merged": merged},
        )
        connection.execute(
            text(
                "UPDATE entities SET merged_into = :entity, status = 'merged'"
                " WHERE entity_id = :merged"
            ),
            {"entity": _ENTITY_ID, "merged": merged},
        )
    with engine.connect() as connection:
        survivors = connection.execute(
            text(
                "SELECT entity_id, survivor_entity_id FROM v_memory_entity_survivor"
                " ORDER BY entity_id"
            )
        ).all()
        repaired = connection.execute(
            text("SELECT sum(repaired) FROM reconcile_entity_survivors(NULL, 1000)")
        ).scalar_one()
    assert sorted(tuple(row) for row in survivors) == sorted(
        [(_ENTITY_ID, _ENTITY_ID), (merged, _ENTITY_ID)]
    )
    assert repaired == 0


def test_the_upgrade_refuses_a_second_deployment_and_foreign_rows(
    migration_engine: tuple[Engine, Config],
) -> None:
    engine, config = migration_engine
    _seed_before(engine=engine, config=config)
    other = {"d": _OTHER_DEPLOYMENT_ID, "slug": "d182-other"}

    with engine.begin() as connection:
        connection.execute(text(_INSERT_DEPLOYMENT), other)
    with pytest.raises(RuntimeError, match="serves one deployment; this one holds 2"):
        command.upgrade(config=config, revision="head")
    assert _revision(engine) == _BEFORE

    # tags has no foreign key to deployments, so only the upgrade's check sees it.
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM deployments WHERE deployment_id = :d"), other
        )
        connection.execute(
            text(
                "INSERT INTO tags (deployment_id, tag_id, name, description)"
                " VALUES (:d, gen_random_uuid(), 'stray', '')"
            ),
            other,
        )
    with pytest.raises(RuntimeError, match="rows in tags whose deployment_id is not"):
        command.upgrade(config=config, revision="head")
    assert _revision(engine) == _BEFORE

    with engine.begin() as connection:
        connection.execute(text("DELETE FROM tags WHERE deployment_id = :d"), other)
    command.upgrade(config=config, revision="head")
    assert _revision(engine) == _HEAD

    with pytest.raises(IntegrityError, match="deployments_one_row"):
        with engine.begin() as connection:
            connection.execute(text(_INSERT_DEPLOYMENT), other)
    with pytest.raises(RuntimeError, match="D182 is not reversible"):
        command.downgrade(config=config, revision=_BEFORE)
    assert _revision(engine) == _HEAD


def _wait_for_lock_waiter(*, engine: Engine, table: str) -> None:
    """Return once some session waits for a lock on ``table``."""
    deadline = monotonic() + 30
    with engine.connect() as observer:
        while monotonic() < deadline:
            waiting = observer.execute(
                text(
                    "SELECT count(*) FROM pg_locks"
                    " WHERE relation = to_regclass(:table) AND NOT granted"
                ),
                {"table": table},
            ).scalar_one()
            observer.rollback()
            if waiting:
                return
            sleep(0.01)
    raise AssertionError(f"the upgrade never waited for a lock on {table}")


def test_a_deadlock_with_a_previous_release_writer_only_delays_the_upgrade(
    migration_engine: tuple[Engine, Config],
) -> None:
    """A still-running writer that deadlocks with the upgrade makes it retry.

    The upgrade locks ``deployments`` first and ``testimony_currency_events``
    last. The writer holds the last table and then asks for ``deployments``.
    PostgreSQL aborts the upgrade (it checks for the deadlock after one
    second, the writer only after a minute); the upgrade runs again once the
    writer commits, with no step by hand.
    """
    engine, config = migration_engine
    _seed_before(engine=engine, config=config)
    retry_config = Config(str(_ROOT / "alembic.ini"))
    retry_config.set_main_option(
        "sqlalchemy.url", config.get_main_option("sqlalchemy.url") or ""
    )
    # Longer than the deadlock check, so the abort is a deadlock, not a timeout.
    retry_config.set_main_option("migration_lock_timeout_seconds", "30")
    retried = Event()

    class ObserveRetry(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "SQLSTATE 40P01" in record.getMessage():
                retried.set()

    handler = ObserveRetry()
    logger = logging.getLogger("alembic.runtime.migration")
    logger.addHandler(handler)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor, engine.connect() as writer:
            writer.exec_driver_sql("SET deadlock_timeout = '1min'")
            writer.exec_driver_sql(
                "LOCK TABLE testimony_currency_events IN ROW EXCLUSIVE MODE"
            )
            upgrade = executor.submit(
                command.upgrade, config=retry_config, revision="head"
            )
            _wait_for_lock_waiter(engine=engine, table="testimony_currency_events")
            writer.exec_driver_sql("LOCK TABLE deployments IN ROW EXCLUSIVE MODE")
            assert retried.wait(timeout=30), "the deadlocked upgrade was not retried"
            writer.commit()
            upgrade.result(timeout=300)
    finally:
        logger.removeHandler(handler)
    assert _revision(engine) == _HEAD
