"""D166 §8.3, §8.4: build the guard-refusal and reversal indexes online.

``ix_identity_pair_verdicts_guard_refused`` serves the current-guard-refusals
query; ``ix_merge_events_reversed_by`` answers whether a merge event is a
reversal (another row's ``reversed_by`` names it). Both are partial indexes on
plain tables, built with ``CREATE INDEX CONCURRENTLY`` in an autocommit block
so no writer is blocked. An interrupted run resumes: a finished index is
reused and an invalid leftover of a failed concurrent build is dropped and
rebuilt. Offline ``--sql`` mode is refused both ways, because none of this can
run inside one transaction; the downgrade drops both concurrently.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text
from sqlalchemy.engine import RowMapping

revision: str = "p9_71_0092"
down_revision: str | None = "p9_70_0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


@dataclass(frozen=True)
class _IndexSpec:
    """Exact native specification of one plain-table partial index."""

    name: str
    table: str
    body: str
    expected_definition: str


_INDEX_SPECS: tuple[_IndexSpec, ...] = (
    _IndexSpec(
        name="ix_identity_pair_verdicts_guard_refused",
        table="identity_pair_verdicts",
        body=(
            "(deployment_id, entity_id_low, entity_id_high)"
            " WHERE outcome = 'guard_refused'"
        ),
        expected_definition=(
            "CREATE INDEX ix_identity_pair_verdicts_guard_refused"
            " ON public.identity_pair_verdicts USING btree"
            " (deployment_id, entity_id_low, entity_id_high)"
            " WHERE (outcome = 'guard_refused'::text)"
        ),
    ),
    _IndexSpec(
        name="ix_merge_events_reversed_by",
        table="merge_events",
        body="(reversed_by) WHERE reversed_by IS NOT NULL",
        expected_definition=(
            "CREATE INDEX ix_merge_events_reversed_by ON public.merge_events"
            " USING btree (reversed_by) WHERE (reversed_by IS NOT NULL)"
        ),
    ),
)


def _plain_table_oid(*, connection: Connection, table: str) -> int:
    """The oid of a plain heap table in public; anything else is refused."""
    row = (
        connection.execute(
            text(
                "SELECT c.oid, c.relkind FROM pg_class AS c"
                " JOIN pg_namespace AS n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relname = :table"
            ),
            {"table": table},
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["relkind"] != "r":
        raise RuntimeError(f"D166 requires public.{table} to be a plain table")
    return int(row["oid"])


def _index(*, connection: Connection, name: str) -> RowMapping | None:
    """Read one public catalog object with its index readiness and DDL."""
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
            {"name": name},
        )
        .mappings()
        .one_or_none()
    )


def _ready(*, row: RowMapping) -> bool:
    return bool(row["indisvalid"] and row["indisready"] and row["indislive"])


def _verify_shape(*, row: RowMapping, spec: _IndexSpec, table_oid: int) -> None:
    """Refuse any foreign or misshapen object sharing the index name."""
    if (
        row["relkind"] != "i"
        or row["indrelid"] != table_oid
        or row["definition"] != spec.expected_definition
    ):
        raise RuntimeError(f"D166 index name {spec.name} belongs to a different object")


def _ensure_index(*, connection: Connection, spec: _IndexSpec) -> None:
    """Build or resume one index concurrently, replacing an invalid leftover."""
    table_oid = _plain_table_oid(connection=connection, table=spec.table)
    existing = _index(connection=connection, name=spec.name)
    if existing is not None:
        _verify_shape(row=existing, spec=spec, table_oid=table_oid)
        if _ready(row=existing):
            return
        connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY public.{spec.name}")
    connection.exec_driver_sql(
        f"CREATE INDEX CONCURRENTLY {spec.name} ON public.{spec.table} {spec.body}"
    )
    built = _index(connection=connection, name=spec.name)
    if built is None:
        raise RuntimeError(f"D166 index {spec.name} missing after its build")
    _verify_shape(row=built, spec=spec, table_oid=table_oid)
    if not _ready(row=built):
        raise RuntimeError(f"D166 index {spec.name} is not valid after its build")


_OFFLINE_REFUSAL = (
    "D166 identity indexes require an online migration: p9_71_0092 builds and"
    " drops ix_identity_pair_verdicts_guard_refused and"
    " ix_merge_events_reversed_by with CREATE/DROP INDEX CONCURRENTLY, which"
    " cannot run inside the single transaction of offline --sql mode; run"
    " `upgrade` (or `downgrade`) against the database instead"
)


def upgrade() -> None:
    """Build both indexes online, resuming an interrupted build."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    connection = op.get_bind()
    with context.autocommit_block():
        for spec in _INDEX_SPECS:
            _ensure_index(connection=connection, spec=spec)


def downgrade() -> None:
    """Drop both indexes concurrently."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError(_OFFLINE_REFUSAL)
    connection = op.get_bind()
    with context.autocommit_block():
        for spec in reversed(_INDEX_SPECS):
            connection.exec_driver_sql(
                f"DROP INDEX CONCURRENTLY IF EXISTS public.{spec.name}"
            )
