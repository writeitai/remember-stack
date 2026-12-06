"""D166 §10.1: build the newest-first merge list index online.

``ix_merge_events_recent`` on ``merge_events (deployment_id, decided_at DESC,
merge_id DESC)`` serves ``GET /identity/merges``, which pages a deployment's
merges newest first. ``merge_events`` is a plain table, so the index is built
with ``CREATE INDEX CONCURRENTLY`` in an autocommit block and no writer is
blocked. An interrupted run resumes: a finished index is reused and an
invalid leftover of a failed concurrent build is dropped and rebuilt. Offline
``--sql`` mode is refused both ways, because none of this can run inside one
transaction; the downgrade drops the index concurrently.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text
from sqlalchemy.engine import RowMapping

revision: str = "p9_72_0093"
down_revision: str | None = "p9_71_0092"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ix_merge_events_recent"
_TABLE = "merge_events"
_BODY = "(deployment_id, decided_at DESC, merge_id DESC)"
_EXPECTED_DEFINITION = (
    "CREATE INDEX ix_merge_events_recent ON public.merge_events USING btree"
    " (deployment_id, decided_at DESC, merge_id DESC)"
)


def _plain_table_oid(*, connection: Connection) -> int:
    """The oid of ``public.merge_events`` as a plain table; anything else is refused."""
    row = (
        connection.execute(
            text(
                "SELECT c.oid, c.relkind FROM pg_class AS c"
                " JOIN pg_namespace AS n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relname = :table"
            ),
            {"table": _TABLE},
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["relkind"] != "r":
        raise RuntimeError(f"D166 requires public.{_TABLE} to be a plain table")
    return int(row["oid"])


def _index(*, connection: Connection) -> RowMapping | None:
    """Read the catalog object named like the index, with its readiness and DDL."""
    return (
        connection.execute(
            text(
                "SELECT c.relkind, i.indrelid, i.indisvalid, i.indisready,"
                " i.indislive, pg_get_indexdef(c.oid) AS definition"
                " FROM pg_class AS c"
                " JOIN pg_namespace AS n ON n.oid = c.relnamespace"
                " LEFT JOIN pg_index AS i ON i.indexrelid = c.oid"
                " WHERE n.nspname = 'public' AND c.relname = :name"
            ),
            {"name": _NAME},
        )
        .mappings()
        .one_or_none()
    )


def _ready(*, row: RowMapping) -> bool:
    return bool(row["indisvalid"] and row["indisready"] and row["indislive"])


def _verify_shape(*, row: RowMapping, table_oid: int) -> None:
    """Refuse any foreign or misshapen object sharing the index name."""
    if (
        row["relkind"] != "i"
        or row["indrelid"] != table_oid
        or row["definition"] != _EXPECTED_DEFINITION
    ):
        raise RuntimeError(f"D166 index name {_NAME} belongs to a different object")


_OFFLINE_REFUSAL = (
    "D166 merge list index requires an online migration: p9_72_0093 builds and"
    " drops ix_merge_events_recent with CREATE/DROP INDEX CONCURRENTLY, which"
    " cannot run inside the single transaction of offline --sql mode; run"
    " `upgrade` (or `downgrade`) against the database instead"
)


def upgrade() -> None:
    """Build the index online, resuming an interrupted build."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    connection = op.get_bind()
    with context.autocommit_block():
        table_oid = _plain_table_oid(connection=connection)
        existing = _index(connection=connection)
        if existing is not None:
            _verify_shape(row=existing, table_oid=table_oid)
            if _ready(row=existing):
                return
            connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY public.{_NAME}")
        connection.exec_driver_sql(
            f"CREATE INDEX CONCURRENTLY {_NAME} ON public.{_TABLE} {_BODY}"
        )
        built = _index(connection=connection)
        if built is None:
            raise RuntimeError(f"D166 index {_NAME} missing after its build")
        _verify_shape(row=built, table_oid=table_oid)
        if not _ready(row=built):
            raise RuntimeError(f"D166 index {_NAME} is not valid after its build")


def downgrade() -> None:
    """Drop the index concurrently."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    with context.autocommit_block():
        op.get_bind().exec_driver_sql(
            f"DROP INDEX CONCURRENTLY IF EXISTS public.{_NAME}"
        )
