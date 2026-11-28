"""Build the D164 profile salience v2 indexes online and drop the stale v1 indexes.

Downgrade drops the three v2 salience indexes concurrently and intentionally does
not recreate the dropped legacy p9_16_0037 indexes, which carried a stale
``valid_until IS NULL`` predicate unused by any query.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text
from sqlalchemy.engine import RowMapping

revision: str = "p9_61_0082"
down_revision: str | None = "p9_60_0081"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PREDICATE = "invalidated_at IS NULL AND evidence_count > 0"
_LEGACY_INDEXES: tuple[str, ...] = (
    "ix_observations_profile_salience",
    "ix_relations_profile_subject_salience",
    "ix_relations_profile_object_salience",
)


@dataclass(frozen=True)
class _IndexSpec:
    """Exact native specification for one plain-table salience partial index."""

    name: str
    table: str
    columns: str
    expected_definition: str


_INDEX_SPECS: tuple[_IndexSpec, ...] = (
    _IndexSpec(
        name="ix_observations_profile_salience_v2",
        table="observations",
        columns=(
            "(deployment_id, subject_entity_id, evidence_count DESC,"
            " updated_at DESC, observation_id)"
        ),
        expected_definition=(
            "CREATE INDEX ix_observations_profile_salience_v2 ON public.observations"
            " USING btree (deployment_id, subject_entity_id, evidence_count DESC,"
            " updated_at DESC, observation_id)"
            " WHERE ((invalidated_at IS NULL) AND (evidence_count > 0))"
        ),
    ),
    _IndexSpec(
        name="ix_relations_profile_subject_salience_v2",
        table="relations",
        columns=(
            "(deployment_id, subject_entity_id, evidence_count DESC,"
            " updated_at DESC, relation_id)"
        ),
        expected_definition=(
            "CREATE INDEX ix_relations_profile_subject_salience_v2 ON public.relations"
            " USING btree (deployment_id, subject_entity_id, evidence_count DESC,"
            " updated_at DESC, relation_id)"
            " WHERE ((invalidated_at IS NULL) AND (evidence_count > 0))"
        ),
    ),
    _IndexSpec(
        name="ix_relations_profile_object_salience_v2",
        table="relations",
        columns=(
            "(deployment_id, object_entity_id, evidence_count DESC,"
            " updated_at DESC, relation_id)"
        ),
        expected_definition=(
            "CREATE INDEX ix_relations_profile_object_salience_v2 ON public.relations"
            " USING btree (deployment_id, object_entity_id, evidence_count DESC,"
            " updated_at DESC, relation_id)"
            " WHERE ((invalidated_at IS NULL) AND (evidence_count > 0))"
        ),
    ),
)


def _plain_table_oid(*, connection: Connection, table: str) -> int:
    """Assert the target relation in public is a plain heap table (relkind='r')."""
    row = (
        connection.execute(
            text(
                """
                SELECT c.oid, c.relkind
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = :table
                """
            ),
            {"table": table},
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["relkind"] != "r":
        raise RuntimeError(
            f"D164 requires public.{table} to be a plain heap table (relkind='r')"
        )
    return int(row["oid"])


def _index(*, connection: Connection, name: str) -> RowMapping | None:
    """Read an exact public catalog object with its index readiness and DDL."""
    return (
        connection.execute(
            text(
                """
                SELECT c.oid, c.relkind, i.indrelid, i.indisvalid, i.indisready,
                       i.indislive, pg_get_indexdef(c.oid) AS definition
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


def _ready(*, row: RowMapping) -> bool:
    """Require a complete native index before reusing or dropping legacy indexes."""
    return bool(row["indisvalid"] and row["indisready"] and row["indislive"])


def _verify_shape(*, row: RowMapping, spec: _IndexSpec, table_oid: int) -> None:
    """Refuse any foreign or misshapen object sharing our index name."""
    if (
        row["relkind"] != "i"
        or row["indrelid"] != table_oid
        or row["definition"] != spec.expected_definition
    ):
        raise RuntimeError(
            f"D164 salience index name {spec.name} collides with a different object"
        )


def _ensure_index(*, connection: Connection, spec: _IndexSpec, table_oid: int) -> None:
    """Build or resume one exact native plain-table index concurrently."""
    existing = _index(connection=connection, name=spec.name)
    if existing is not None:
        _verify_shape(row=existing, spec=spec, table_oid=table_oid)
        if _ready(row=existing):
            return
        connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY public.{spec.name}")
    connection.exec_driver_sql(
        f"CREATE INDEX CONCURRENTLY {spec.name} ON public.{spec.table}"
        f" {spec.columns} WHERE {_PREDICATE}"
    )
    built = _index(connection=connection, name=spec.name)
    if built is None:
        raise RuntimeError(f"D164 salience index {spec.name} missing after build")
    _verify_shape(row=built, spec=spec, table_oid=table_oid)
    if not _ready(row=built):
        raise RuntimeError(f"D164 salience index {spec.name} is not valid after build")


def upgrade() -> None:
    """Build all three v2 salience indexes online, then drop the reader-less v1 set."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError("D164 salience indexes require an online migration")
    connection = op.get_bind()
    with context.autocommit_block():
        table_oids = {
            table: _plain_table_oid(connection=connection, table=table)
            for table in ("observations", "relations")
        }
        for spec in _INDEX_SPECS:
            _ensure_index(
                connection=connection, spec=spec, table_oid=table_oids[spec.table]
            )
        # Re-verify all three v2 indexes are valid before dropping legacy p9_16_0037 indexes.
        for spec in _INDEX_SPECS:
            verified = _index(connection=connection, name=spec.name)
            if verified is None:
                raise RuntimeError(
                    f"D164 salience index {spec.name} vanished before legacy cleanup"
                )
            _verify_shape(row=verified, spec=spec, table_oid=table_oids[spec.table])
            if not _ready(row=verified):
                raise RuntimeError(
                    f"D164 salience index {spec.name} is not ready before legacy cleanup"
                )
        for legacy_name in _LEGACY_INDEXES:
            connection.exec_driver_sql(
                f"DROP INDEX CONCURRENTLY IF EXISTS public.{legacy_name}"
            )


def downgrade() -> None:
    """Drop the three v2 salience indexes concurrently without ACCESS EXCLUSIVE locks.

    Does not recreate the legacy p9_16_0037 indexes dropped by ``upgrade()``.
    """
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError("D164 salience indexes require an online migration")
    connection = op.get_bind()
    with context.autocommit_block():
        for spec in reversed(_INDEX_SPECS):
            connection.exec_driver_sql(
                f"DROP INDEX CONCURRENTLY IF EXISTS public.{spec.name}"
            )
