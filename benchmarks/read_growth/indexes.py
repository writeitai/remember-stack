"""Build the large tables' secondary indexes after the bulk load, unchanged.

Inserting millions of rows into a table maintains every index row by row; a
BM25, HNSW or trigram index is far cheaper to build once over the loaded
rows. The generator drops the non-unique indexes of its largest
non-partitioned tables before loading and recreates each one afterwards from
its own recorded definition and comment, then proves the catalog matches
what the migrations made. Unique and constraint indexes stay: they enforce
the rows' keys during the load.
"""

from dataclasses import dataclass
from typing import cast

import psycopg
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.engine import Connection

from benchmarks.read_growth.roles import FixtureCheckError

DEFERRED_INDEX_TABLES = (
    "claims",
    "chunk_search",
    "entities",
    "aliases",
    "merge_events",
    "relations",
    "observations",
)
"""The largest non-partitioned tables the generator writes. Partitioned tables
(chunks, mentions, decisions, chunk claims, evidence) keep their indexes,
since each partition's index is attached to its parent's, and the lineage
tables keep theirs because the lineage-scope triggers read them."""


@dataclass(frozen=True)
class IndexDefinition:
    """One index as the migrations made it."""

    name: str
    definition: str
    comment: str | None
    vector: bool


def deferrable_indexes(*, connection: Connection) -> tuple[IndexDefinition, ...]:
    """The non-unique, non-constraint indexes of ``DEFERRED_INDEX_TABLES``."""
    rows = connection.execute(
        text(
            """
            SELECT index_class.relname, pg_get_indexdef(i.indexrelid),
                   obj_description(i.indexrelid, 'pg_class'), am.amname = 'hnsw'
            FROM pg_index i
            JOIN pg_class table_class ON table_class.oid = i.indrelid
            JOIN pg_class index_class ON index_class.oid = i.indexrelid
            JOIN pg_am am ON am.oid = index_class.relam
            WHERE table_class.relnamespace = 'public'::regnamespace
              AND table_class.relname = ANY(CAST(:tables AS text[]))
              AND table_class.relkind = 'r' AND NOT table_class.relispartition
              AND NOT i.indisunique AND NOT i.indisprimary
              AND NOT i.indisreplident AND NOT i.indisclustered
              AND NOT EXISTS (SELECT 1 FROM pg_constraint c
                              WHERE c.conindid = i.indexrelid)
            ORDER BY index_class.relname
            """
        ),
        {"tables": list(DEFERRED_INDEX_TABLES)},
    ).all()
    return tuple(
        IndexDefinition(
            name=str(name), definition=str(definition), comment=comment, vector=vector
        )
        for name, definition, comment, vector in rows
    )


def drop_indexes(
    *, connection: Connection, indexes: tuple[IndexDefinition, ...]
) -> None:
    """Drop the given indexes before the load."""
    raw = _driver(connection=connection)
    for index in indexes:
        raw.execute(
            sql.SQL("DROP INDEX {}").format(sql.Identifier("public", index.name))
        )


def build_indexes(
    *, connection: Connection, indexes: tuple[IndexDefinition, ...]
) -> None:
    """Recreate each index from its recorded definition and comment."""
    raw = _driver(connection=connection)
    for index in indexes:
        raw.execute(sql.SQL(index.definition))  # pyright: ignore[reportArgumentType]
        if index.comment is not None:
            raw.execute(
                sql.SQL("COMMENT ON INDEX {} IS {}").format(
                    sql.Identifier("public", index.name), sql.Literal(index.comment)
                )
            )


def verify_indexes(
    *, connection: Connection, expected: tuple[IndexDefinition, ...]
) -> None:
    """The rebuilt catalog matches the migrations' indexes exactly."""
    actual = deferrable_indexes(connection=connection)
    if actual != expected:
        raise FixtureCheckError("rebuilt indexes differ from the migrations' indexes")


def _driver(*, connection: Connection) -> psycopg.Connection:
    """The psycopg connection under ``connection``, in its open transaction.

    Index definitions and comments are catalog text, so they are sent
    as-is, without SQLAlchemy's or psycopg's placeholder parsing.
    """
    return cast("psycopg.Connection", connection.connection.driver_connection)
