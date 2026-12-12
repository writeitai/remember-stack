"""D159 upgrade: the archive revision's frozen id and its downgrade shape.

Design §5 test 13 also proved the D135-to-archive upgrade on a store the real
chain built at head and then took back to the previous release's schema.
D182's head migration cannot be downgraded, so that store can no longer be
built; what remains is the frozen reconciliation id the upgrade relabels with
and the archive revision's own downgrade and re-upgrade on a fresh schema.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.spine.lifecycle import archive_reconciliation_id
from rememberstack.spine.migrations.versions import p9_55_0076_archive as migration
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_PREVIOUS = "p9_54_0075"
_ARCHIVE = "p9_55_0076"


@pytest.fixture(scope="module")
def migration_config() -> Iterator[tuple[Config, Engine]]:
    """The integration store, reset to head after the module."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for the upgrade proof")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    engine = create_engine(database_url)
    try:
        yield config, engine
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_archive_reconciliation_id_matches_the_frozen_upgrade_copy() -> None:
    """The upgrade relabels with the same id the runtime derives."""
    doc_id = uuid4()
    at = datetime.fromisoformat("2026-11-20T10:11:12.123456+01:00")
    assert migration.archive_reconciliation_id(
        doc_id=doc_id, archived_at=at
    ) == archive_reconciliation_id(doc_id=doc_id, archived_at=at)


def _scalar(engine: Engine, sql: str, **params: object) -> object:
    with engine.connect() as connection:
        return connection.execute(text(sql), params).scalar()


def test_the_upgrade_leaves_documents_live_inert_below_it(
    migration_config: tuple[Config, Engine],
) -> None:
    """Downgrading keeps the appended view column as a NULL, and re-upgrading
    restores the live column.

    D182 cannot be downgraded, so the archive revision is taken back on a
    fresh schema built up to it.
    """
    config, engine = migration_config
    reset_database(config=config)
    command.upgrade(config=config, revision=_ARCHIVE)
    command.downgrade(config=config, revision=_PREVIOUS)
    column = (
        "SELECT data_type FROM information_schema.columns"
        " WHERE table_schema = 'memory_v1' AND table_name = 'documents_live'"
        " AND column_name = 'archived_at'"
    )
    assert _scalar(engine, column) == "timestamp with time zone"
    assert (
        _scalar(
            engine,
            "SELECT count(*) FROM information_schema.columns"
            " WHERE table_name = 'documents' AND column_name = 'archived_at'",
        )
        == 0
    )
    command.upgrade(config=config, revision="head")
    assert _scalar(engine, column) == "timestamp with time zone"
    assert _scalar(
        engine,
        "SELECT to_regprocedure("
        "'rememberstack_graph_internal.fact_believed_at(text, uuid, timestamptz)') IS NOT NULL",
    )
