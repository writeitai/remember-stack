"""PostgreSQL proofs for the D165 online discard migration (p9_68_0089)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_RAW_URI_INDEX = "ix_content_objects_raw_uri"


@pytest.fixture(scope="module")
def migration_engine() -> Iterator[tuple[Engine, Config]]:
    """A PostgreSQL engine and Alembic config, leaving head intact at exit."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D165 migration proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    engine = create_engine(database_url)
    try:
        yield engine, config
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def _index_state(engine: Engine, name: str) -> tuple[int, bool] | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT indexrelid::bigint, indisvalid AND indisready AND indislive"
                " FROM pg_index WHERE indexrelid = to_regclass(:name)"
            ),
            {"name": f"public.{name}"},
        ).one_or_none()
    return None if row is None else (int(row[0]), bool(row[1]))


def test_the_discard_migration_refuses_collisions_and_rebuilds_invalid_indexes(
    migration_engine: tuple[Engine, Config],
) -> None:
    engine, config = migration_engine
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_67_0088")

    # A foreign object under the index's name stops the upgrade untouched.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(
            f"CREATE INDEX {_RAW_URI_INDEX} ON public.content_objects (deployment_id)"
        )
    with pytest.raises(RuntimeError, match="collides with another object"):
        command.upgrade(config=config, revision="p9_68_0089")
    foreign = _index_state(engine, _RAW_URI_INDEX)
    assert foreign is not None

    # So does a same-named index on processing_state without our predicate.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"DROP INDEX public.{_RAW_URI_INDEX}")
        # The failed run already built the real one (each step commits).
        conn.exec_driver_sql("DROP INDEX IF EXISTS public.ix_procstate_discard_pending")
        conn.exec_driver_sql(
            "CREATE INDEX ix_procstate_discard_pending"
            " ON public.processing_state (deployment_id, content_hash)"
        )
    with pytest.raises(RuntimeError, match="collides with another object"):
        command.upgrade(config=config, revision="p9_68_0089")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("DROP INDEX public.ix_procstate_discard_pending")
        conn.exec_driver_sql(
            f"CREATE INDEX {_RAW_URI_INDEX} ON public.content_objects (deployment_id)"
        )

    # An interrupted build of our own index (left invalid) is rebuilt.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"DROP INDEX public.{_RAW_URI_INDEX}")
        conn.exec_driver_sql(
            f"CREATE INDEX {_RAW_URI_INDEX}"
            " ON public.content_objects (deployment_id, raw_uri)"
        )
        conn.exec_driver_sql(
            "UPDATE pg_index SET indisvalid = false"
            f" WHERE indexrelid = 'public.{_RAW_URI_INDEX}'::regclass"
        )
    invalid = _index_state(engine, _RAW_URI_INDEX)
    assert invalid is not None and invalid[1] is False

    command.upgrade(config=config, revision="p9_68_0089")
    rebuilt = _index_state(engine, _RAW_URI_INDEX)
    assert rebuilt is not None and rebuilt[1] is True and rebuilt[0] != invalid[0]
    pending = _index_state(engine, "ix_procstate_discard_pending")
    assert pending is not None and pending[1] is True
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT 'discard_object'::pipeline_stage::text")
            ).scalar_one()
            == "discard_object"
        )

    # A valid index is reused as it is when the upgrade runs again.
    command.downgrade(config=config, revision="p9_67_0088")
    assert _index_state(engine, _RAW_URI_INDEX) is None
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(
            f"CREATE INDEX {_RAW_URI_INDEX}"
            " ON public.content_objects (deployment_id, raw_uri)"
        )
    kept = _index_state(engine, _RAW_URI_INDEX)
    command.upgrade(config=config, revision="p9_68_0089")
    assert _index_state(engine, _RAW_URI_INDEX) == kept
