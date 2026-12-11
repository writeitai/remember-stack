"""D180: index the open support-withdrawn review probe.

Every fact read decides ``support_state`` by asking whether an open
``support_withdrawn`` review names the fact (``v_memory_fact_source_qualified``,
``retrieval_eligibility``, ``review._SELECT_OPEN_FLAG`` and the HTTP reads'
``_OPEN_SUPPORT_FLAGS``). The probe filters ``candidate ->> 'fact_id'`` and
``candidate ->> 'fact_kind'``; no index covered them, so each fact scanned the
open review backlog. ``ix_review_support_open`` is a partial expression index
matching the probe's predicate exactly. ``review_queue`` is a plain table, so the
index is built with ``CREATE INDEX CONCURRENTLY`` in an autocommit block and no
writer is blocked. An interrupted run resumes: a finished index is reused and an
invalid leftover of a failed concurrent build is dropped and rebuilt. Offline
``--sql`` mode is refused both ways, because none of this can run inside one
transaction; the downgrade drops the index concurrently.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text
from sqlalchemy.engine import RowMapping

revision: str = "p9_76_0097"
down_revision: str | None = "p9_75_0096"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ix_review_support_open"
_TABLE = "review_queue"
_BODY = (
    "((candidate ->> 'fact_id'), (candidate ->> 'fact_kind'))"
    " WHERE item_kind = 'support_withdrawn' AND status IN ('pending', 'deferred')"
)
_EXPECTED_DEFINITION = (
    "CREATE INDEX ix_review_support_open ON public.review_queue USING btree"
    " (((candidate ->> 'fact_id'::text)), ((candidate ->> 'fact_kind'::text)))"
    " WHERE ((item_kind = 'support_withdrawn'::review_item_kind)"
    " AND (status = ANY (ARRAY['pending'::review_status, 'deferred'::review_status])))"
)


def _plain_table_oid(*, connection: Connection) -> int:
    """The oid of ``public.review_queue`` as a plain table; anything else is refused."""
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
        raise RuntimeError(f"D180 requires public.{_TABLE} to be a plain table")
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
        raise RuntimeError(f"D180 index name {_NAME} belongs to a different object")


_OFFLINE_REFUSAL = (
    "D180 review support index requires an online migration: p9_76_0097 builds"
    " and drops ix_review_support_open with CREATE/DROP INDEX CONCURRENTLY, which"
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
            raise RuntimeError(f"D180 index {_NAME} missing after its build")
        _verify_shape(row=built, table_oid=table_oid)
        if not _ready(row=built):
            raise RuntimeError(f"D180 index {_NAME} is not valid after its build")


def downgrade() -> None:
    """Drop the index concurrently, refusing a foreign object with its name."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    connection = op.get_bind()
    with context.autocommit_block():
        existing = _index(connection=connection)
        if existing is None:
            return
        _verify_shape(row=existing, table_oid=_plain_table_oid(connection=connection))
        connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY public.{_NAME}")
