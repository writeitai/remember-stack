"""D180: let a fact or document key reach each claim arm of the evidence views.

Three views joined an evidence row to a ``UNION ALL`` of live and carried
claims. PostgreSQL plans a union arm that is itself a join as a separate
subquery, and a join key cannot enter it, so every read of one fact's evidence
first built the claim set of the whole deployment. ``v_memory_fact_claim_live``
and the evidence ``EXISTS`` of ``v_memory_fact_source_qualified`` now reach the
claim arms through ``JOIN LATERAL``, with the evidence row's keys inside each
arm. The rows are the same: a join to a union equals a lateral union of the
same joins.

``memory_v1.evidence_lineage`` checks fact visibility through a lateral
subquery keyed by the lineage row. Its ``OFFSET 0`` keeps the planner from
flattening it back into a join that builds every visible fact first.
``v_memory_fact_claim_live`` publishes the evidence row's ``doc_id`` (equal to
the claim's by the join), so a document filter reaches the evidence scan, and
both evidence tables gain a ``doc_id`` index for it.

The three views are rewritten from D182's authored definitions (p9_80_0101),
which carry no ``deployment_id``; the downgrade restores those definitions.

The evidence tables are hash-partitioned, and PostgreSQL cannot build a
partitioned parent's index concurrently. Like ``p9_64_0085``, each parent index
is created ``ON ONLY`` (invalid, holding no data), each partition's index is
built with ``CREATE INDEX CONCURRENTLY`` in an autocommit block, and attaching
every leaf makes the parent valid. An interrupted run resumes: finished leaves
are reused and an invalid leaf of a failed concurrent build is dropped and
rebuilt. An empty table, as in a new deployment, gets its index in one plain
``CREATE INDEX`` on the parent instead: there is nothing to build, so the
lock is momentary, and 128 concurrent leaf builds would only slow the upgrade.
Offline ``--sql`` mode is refused because none of this can run inside one
transaction.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text
from sqlalchemy.engine import RowMapping

from rememberstack.spine.migrations._helpers import _split_sql
from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
    D182_VIEW_DDL,
)

revision: str = "p9_81_0102"
down_revision: str | None = "p9_80_0101"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace(*, sql: str, old: str, new: str, count: int) -> str:
    """Replace an exact authored fragment, refusing any other shape."""
    if sql.count(old) != count:
        raise RuntimeError("D180 evidence view source has an unexpected shape")
    return sql.replace(old, new)


def _d182_view(name: str) -> str:
    """D182's definition and comment of one view, as ``CREATE OR REPLACE``."""
    create = f"CREATE VIEW {name} ("
    statements = [
        statement
        for statement in _split_sql(sql=D182_VIEW_DDL)
        if statement.startswith((create, f"COMMENT ON VIEW {name} IS"))
    ]
    if len(statements) != 2 or not statements[0].startswith(create):
        raise RuntimeError(f"D182 does not author {name} as expected")
    return (
        "CREATE OR REPLACE VIEW"
        + statements[0].removeprefix("CREATE VIEW")
        + "\n"
        + statements[1]
        + "\n\n"
    )


_PREVIOUS_CLAIM_LIVE = _d182_view("v_memory_fact_claim_live")
_PREVIOUS_SOURCE_QUALIFIED = _d182_view("v_memory_fact_source_qualified")
_PREVIOUS_LINEAGE = _d182_view("memory_v1.evidence_lineage")

_CLAIM_COLUMNS = (
    "source_kind",
    "source_handle",
    "asserted_at",
    "claim_valid_from",
    "claim_valid_until",
    "claim_valid_precision",
    "claim_valid_kind",
)


def _union_join(*, sources: Sequence[str], columns: Sequence[str]) -> str:
    """D182's join of an evidence row to the union of two claim sources."""
    first, second = sources
    first_name = first.rsplit(".", 1)[-1]

    def arm(source: str, name: str) -> str:
        selected = ",\n".join(f"            {name}.{column}" for column in columns)
        return f"{selected.removeprefix('            ')}\n           FROM {source}"

    return (
        f"JOIN ( SELECT {arm(first, first_name)}\n"
        "        UNION ALL\n"
        f"         SELECT {arm(second, second)}) claim"
        " ON claim.claim_id = evidence.claim_id AND claim.doc_id = evidence.doc_id"
    )


def _keyed_join(
    *, sources: Sequence[tuple[str, str]], columns: Sequence[str], indent: str
) -> str:
    """The same union with the evidence row's keys inside each arm."""
    arms = [
        f"SELECT {', '.join(f'{alias}.{column}' for column in columns)}\n"
        f"{indent}  FROM {source} {alias}\n"
        f"{indent}  WHERE {alias}.claim_id = evidence.claim_id"
        f" AND {alias}.doc_id = evidence.doc_id"
        for source, alias in sources
    ]
    return f"JOIN LATERAL ( {arms[0]}\n{indent}UNION ALL\n{indent} {arms[1]}) claim ON true"


def _reindent(sql: str, *, spaces: int) -> str:
    return sql.replace("\n", "\n" + " " * spaces)


_CLAIM_LIVE_JOIN = _union_join(
    sources=("memory_v1.claims_live", "v_memory_claim_carried_periodised"),
    columns=("claim_id", "doc_id", *_CLAIM_COLUMNS),
)
_CLAIM_LIVE_LATERAL = _keyed_join(
    sources=(
        ("memory_v1.claims_live", "live"),
        ("v_memory_claim_carried_periodised", "carried"),
    ),
    columns=_CLAIM_COLUMNS,
    indent="        ",
)

FACT_CLAIM_LIVE_DDL = _replace(
    sql=_replace(
        sql=_PREVIOUS_CLAIM_LIVE, old=_CLAIM_LIVE_JOIN, new=_CLAIM_LIVE_LATERAL, count=2
    ),
    old="    claim.doc_id,\n",
    new="    evidence.doc_id,\n",
    count=2,
)
"""Each evidence row reads its own claim from the live and carried arms."""

_VISIBLE_CLAIM_JOIN = _reindent(
    _union_join(
        sources=(
            "memory_v1.claims_visible_history",
            "v_memory_claim_carried_periodised",
        ),
        columns=("claim_id", "doc_id"),
    ),
    spaces=16,
)
_VISIBLE_CLAIM_LATERAL = _keyed_join(
    sources=(
        ("memory_v1.claims_visible_history", "origin"),
        ("v_memory_claim_carried_periodised", "carried"),
    ),
    columns=("claim_id",),
    indent="                        ",
)

FACT_SOURCE_KEYED_DDL = _replace(
    sql=_PREVIOUS_SOURCE_QUALIFIED,
    old=_VISIBLE_CLAIM_JOIN,
    new=_VISIBLE_CLAIM_LATERAL,
    count=2,
)
"""A fact's evidence check reads only that fact's claims."""

# OFFSET 0 keeps the lateral a per-row check instead of a join that builds
# every visible fact first.
EVIDENCE_LINEAGE_KEYED_DDL = _replace(
    sql=_PREVIOUS_LINEAGE,
    old=(
        "     JOIN v_memory_fact_visible fact ON fact.fact_kind = lineage.fact_kind"
        " AND fact.fact_id = lineage.fact_id;"
    ),
    new=(
        "     CROSS JOIN LATERAL ( SELECT 1\n"
        "           FROM v_memory_fact_visible fact\n"
        "          WHERE fact.fact_kind = lineage.fact_kind"
        " AND fact.fact_id = lineage.fact_id\n"
        "         OFFSET 0) fact;"
    ),
    count=1,
)
"""Lineage rows check their own fact's visibility, one key at a time."""

KEYED_EVIDENCE_DDL = (
    FACT_CLAIM_LIVE_DDL + FACT_SOURCE_KEYED_DDL + EVIDENCE_LINEAGE_KEYED_DDL
)
"""The three view replacements, in dependency order."""

_INDEXES: tuple[tuple[str, str], ...] = (
    ("relation_evidence", "ix_relation_evidence_doc"),
    ("observation_evidence", "ix_observation_evidence_doc"),
)
_COLUMNS = "(doc_id)"


def _leaves(connection: Connection, *, table: str) -> Sequence[RowMapping]:
    return (
        connection.execute(
            text("""
        SELECT c.oid, c.relname, n.nspname, c.relkind
        FROM pg_inherits i
        JOIN pg_class c ON c.oid=i.inhrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE i.inhparent=CAST(:parent AS regclass)
        ORDER BY c.oid
    """),
            {"parent": f"public.{table}"},
        )
        .mappings()
        .all()
    )


def _lookup(
    connection: Connection, *, name: str, table: str, partitioned: bool
) -> RowMapping | None:
    row = (
        connection.execute(
            text("""
        SELECT c.relkind, i.indisvalid, i.indisready, i.indislive,
               pg_get_indexdef(c.oid) AS definition
        FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_index i ON i.indexrelid=c.oid
        WHERE n.nspname='public' AND c.relname=:name
    """),
            {"name": name},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    only = "ONLY " if partitioned else ""
    exact = f"CREATE INDEX {name} ON {only}public.{table} USING btree (doc_id)"
    if row["relkind"] != ("I" if partitioned else "i") or row["definition"] != exact:
        raise RuntimeError(f"D180 index name {name} belongs to a different object")
    return row


def _attached(connection: Connection, *, parent: str, leaf_oid: int) -> str | None:
    return connection.execute(
        text("""
        SELECT c.relname
        FROM pg_inherits i
        JOIN pg_class c ON c.oid=i.inhrelid
        JOIN pg_index x ON x.indexrelid=c.oid
        WHERE i.inhparent=CAST(:parent AS regclass)
          AND x.indrelid=:leaf_oid
    """),
        {"parent": f"public.{parent}", "leaf_oid": leaf_oid},
    ).scalar_one_or_none()


def _ready(row: RowMapping) -> bool:
    return bool(row["indisvalid"] and row["indisready"] and row["indislive"])


def _build_leaves(connection: Connection, *, table: str, index: str) -> None:
    """Create the parent ON ONLY and every leaf concurrently, resuming."""
    quote = connection.dialect.identifier_preparer.quote
    if _lookup(connection, name=index, table=table, partitioned=True) is None:
        empty = connection.execute(
            text(f"SELECT NOT EXISTS (SELECT FROM public.{table})")
        ).scalar_one()
        if empty:
            connection.exec_driver_sql(
                f"CREATE INDEX {index} ON public.{table} {_COLUMNS}"
            )
            return
        connection.exec_driver_sql(
            f"CREATE INDEX {index} ON ONLY public.{table} {_COLUMNS}"
        )
    for leaf in _leaves(connection, table=table):
        if leaf["nspname"] != "public" or leaf["relkind"] != "r":
            raise RuntimeError(
                f"D180 requires native direct {table} partitions in public"
            )
        attached = _attached(connection, parent=index, leaf_oid=leaf["oid"])
        name = attached or f"{index}_{leaf['oid']}"
        row = _lookup(
            connection, name=name, table=quote(leaf["relname"]), partitioned=False
        )
        if row is not None:
            if _ready(row):
                continue
            if attached is not None:
                raise RuntimeError("D180 found an invalid attached leaf")
            connection.exec_driver_sql(f"DROP INDEX CONCURRENTLY public.{quote(name)}")
        connection.exec_driver_sql(
            f"CREATE INDEX CONCURRENTLY {quote(name)}"
            f" ON public.{quote(leaf['relname'])} {_COLUMNS}"
        )


def _attach_leaves(connection: Connection, *, table: str, index: str) -> None:
    """Attach every valid leaf, which makes the parent valid."""
    quote = connection.dialect.identifier_preparer.quote
    # Freeze partition metadata for the short attach phase. Ordinary writes continue.
    connection.exec_driver_sql(
        f"LOCK TABLE ONLY public.{table} IN SHARE UPDATE EXCLUSIVE MODE"
    )
    for leaf in _leaves(connection, table=table):
        attached = _attached(connection, parent=index, leaf_oid=leaf["oid"])
        name = attached or f"{index}_{leaf['oid']}"
        row = _lookup(
            connection, name=name, table=quote(leaf["relname"]), partitioned=False
        )
        if row is None or not _ready(row):
            raise RuntimeError(f"D180 {table} partition changed during index build")
        if attached is None:
            connection.exec_driver_sql(
                f"ALTER INDEX public.{index} ATTACH PARTITION public.{quote(name)}"
            )
    parent = _lookup(connection, name=index, table=table, partitioned=True)
    if parent is None or not parent["indisvalid"]:
        raise RuntimeError(f"D180 partitioned index {index} is incomplete")


def upgrade() -> None:
    """Build the document indexes online, then replace the three views."""
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError("D180 evidence document indexes require an online migration")
    connection = op.get_bind()
    with context.autocommit_block():
        for table, index in _INDEXES:
            _build_leaves(connection, table=table, index=index)
    for table, index in _INDEXES:
        _attach_leaves(connection, table=table, index=index)
    apply_view_ddl(sql=KEYED_EVIDENCE_DDL)


def downgrade() -> None:
    """Restore D182's view bodies and drop the document indexes."""
    apply_view_ddl(
        sql=_PREVIOUS_CLAIM_LIVE + _PREVIOUS_SOURCE_QUALIFIED + _PREVIOUS_LINEAGE
    )
    for _, index in _INDEXES:
        op.execute(f"DROP INDEX public.{index}")
