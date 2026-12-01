"""D165: durable discard of unregistered raw objects through the work ledger.

Adds the ``discard_object`` stage and the ``raw_object`` target kind, then builds
the partial index a forget sweep uses to find unfinished discard items by
content hash. Expand-only (D160): the previous release's pipeline never claims the
new stage; its operator report, which lists every route, can fail on the new labels
until its processes are replaced (D165 §6.5).
The index is built online and resumes after an interrupted build.
"""

from collections.abc import Sequence
from typing import Final

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text
from sqlalchemy.engine import RowMapping

revision: str = "p9_62_0083"
down_revision: str | None = "p9_61_0082"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXES: Final = {
    # A forget sweep finds unfinished discard items by content hash.
    "ix_procstate_discard_pending": (
        "processing_state",
        "(deployment_id, content_hash)",
        "stage = 'discard_object' AND status <> 'succeeded'",
    ),
    # Recording a discard and its handler ask whether any content keeps a key.
    "ix_content_objects_raw_uri": ("content_objects", "(deployment_id, raw_uri)", None),
}


def _index(*, connection: Connection, name: str) -> RowMapping | None:
    """The index's catalog row with its readiness and definition, if present."""
    return (
        connection.execute(
            text(
                """
                SELECT c.relkind, i.indisvalid, i.indisready, i.indislive,
                       pg_get_indexdef(c.oid) AS definition
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                LEFT JOIN pg_index AS i ON i.indexrelid = c.oid
                WHERE n.nspname = 'public' AND c.relname = :name
                """
            ),
            {"name": name},
        )
        .mappings()
        .one_or_none()
    )


def _ready(*, row: RowMapping, name: str, table: str, columns: str) -> bool:
    """Whether our index is complete; refuse another object under its name."""
    if (
        row["relkind"] != "i"
        or f"ON public.{table} " not in row["definition"]
        or columns not in row["definition"]
        or (table == "processing_state")
        != (
            "discard_object" in row["definition"]
            and "<> 'succeeded'" in row["definition"]
        )
    ):
        raise RuntimeError(f"D165 index name {name} collides with another object")
    return bool(row["indisvalid"] and row["indisready"] and row["indislive"])


def upgrade() -> None:
    """Add the labels (each commits at once), then build the indexes concurrently."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError("the D165 discard indexes require an online migration")
    connection = op.get_bind()
    with context.autocommit_block():
        connection.exec_driver_sql(
            "ALTER TYPE pipeline_stage ADD VALUE IF NOT EXISTS 'discard_object'"
        )
        connection.exec_driver_sql(
            "ALTER TYPE processing_target ADD VALUE IF NOT EXISTS 'raw_object'"
        )
        for name, (table, columns, predicate) in _INDEXES.items():
            existing = _index(connection=connection, name=name)
            if existing is not None and _ready(
                row=existing, name=name, table=table, columns=columns
            ):
                continue
            if existing is not None:
                connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY public.{name}")
            connection.exec_driver_sql(
                f"CREATE INDEX CONCURRENTLY {name} ON public.{table} {columns}"
                + ("" if predicate is None else f" WHERE {predicate}")
            )
            built = _index(connection=connection, name=name)
            if built is None or not _ready(
                row=built, name=name, table=table, columns=columns
            ):
                raise RuntimeError(f"D165 index {name} is not valid after its build")


def downgrade() -> None:
    """Drop the indexes; PostgreSQL enum labels cannot be removed without a rebuild."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError("the D165 discard indexes require an online migration")
    with context.autocommit_block():
        for name in _INDEXES:
            op.get_bind().exec_driver_sql(
                f"DROP INDEX CONCURRENTLY IF EXISTS public.{name}"
            )
