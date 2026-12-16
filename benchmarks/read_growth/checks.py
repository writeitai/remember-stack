"""Row counts, checksums and engine parity for a generated fixture (§8.2 Checks)."""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from benchmarks.read_growth.plan import CLAIM_LENGTH
from benchmarks.read_growth.roles import FixtureCheckError
from rememberstack.core.embedding_input_policy import EmbedHeaderMode
from rememberstack.core.embedding_input_policy import location_facts_json
from rememberstack.core.embedding_input_policy import LocationFacts
from rememberstack.core.embedding_input_policy import render_embedding_input
from rememberstack.core.fact_label import deterministic_fact_label
from rememberstack.spine.lifecycle import LifecycleCatalog

EXPECTED_DIR = Path(__file__).parent / "expected"

CHECKED_TABLES = (
    "content_objects",
    "documents",
    "document_versions",
    "document_representations",
    "document_structure_generations",
    "document_sections",
    "document_version_scope",
    "document_metadata",
    "document_people",
    "document_reference_generations",
    "document_crossrefs",
    "chunks",
    "chunk_search",
    "claims",
    "chunk_claims",
    "tags",
    "document_tags",
    "entities",
    "aliases",
    "mentions",
    "resolution_decisions",
    "merge_events",
    "predicates",
    "relations",
    "relation_evidence",
    "observations",
    "observation_evidence",
    "testimony_currency_events",
    "relation_adjudications",
    "observation_adjudications",
    "forgets",
    "knowledge_artifacts",
    "knowledge_artifact_evidence",
)
"""Every base table the generator writes or derives."""

_CLOCK_COLUMNS = {"predicates": ("created_at",)}
"""Columns deployment bootstrap stamps with the real clock (core predicates)."""

# The D180 corpus models legacy uploads. Check D185 columns separately so
# adding nullable metadata preserves hashes of the existing benchmark data.
_LEGACY_NULL_COLUMNS = {
    "documents": ("corpus_pinned_path",),
    "document_versions": ("processing", "storage_registration_id"),
}

_PARITY_SAMPLE = 64
_RECONCILED_SAMPLE = 2
"""Archived and forgotten documents re-checked with the reconciler's own query,
the ones with fewest claims each: its live-carriage test compares every claim
with every live chunk, so it grows with the corpus."""


def table_checksums(*, connection: Connection) -> dict[str, dict[str, Any]]:
    """Row count and an order-independent content checksum for each table.

    Each row's text is hashed and the hashes summed, so the check streams at
    any size; the session's zone and formats are pinned so the text is stable.
    """
    connection.exec_driver_sql("SET TIME ZONE 'UTC'")
    connection.exec_driver_sql("SET datestyle = 'ISO, YMD'")
    connection.exec_driver_sql("SET extra_float_digits = 1")
    result: dict[str, dict[str, Any]] = {}
    for table in CHECKED_TABLES:
        columns = connection.execute(
            text(
                "SELECT attname FROM pg_attribute "
                "WHERE attrelid = CAST(:table AS regclass) AND attnum > 0 "
                "AND NOT attisdropped ORDER BY attnum"
            ),
            {"table": f"public.{table}"},
        ).scalars()
        legacy = _LEGACY_NULL_COLUMNS.get(table, ())
        if legacy:
            populated = " OR ".join(f'"{name}" IS NOT NULL' for name in legacy)
            if connection.exec_driver_sql(
                f"SELECT 1 FROM public.{table} WHERE {populated} LIMIT 1"
            ).first():
                raise FixtureCheckError(
                    f"unexpected processing metadata in legacy {table}"
                )
        kept = [
            f'"{column}"'
            for column in columns
            if column not in _CLOCK_COLUMNS.get(table, ()) and column not in legacy
        ]
        rows, checksum = connection.exec_driver_sql(
            f"""
            SELECT count(*),
                   md5(coalesce(sum(('x' || substr(md5(ROW({", ".join(kept)})::text),
                                                   1, 16))::bit(64)::bigint), 0)::text)
            FROM public.{table}
            """
        ).one()
        result[table] = {"rows": int(rows), "checksum": str(checksum)}
    return result


def compare_expected(*, expected_path: Path, actual: dict[str, Any]) -> None:
    """Fail when a run differs from the checked-in expected values."""
    if not expected_path.exists():
        raise FixtureCheckError(
            f"no expected values at {expected_path}; review the run and "
            "rerun with --rewrite-expected"
        )
    expected = json.loads(expected_path.read_text())
    if expected == actual:
        return
    differences = [
        f"{key}: expected {expected.get(key)!r}, got {actual.get(key)!r}"
        for key in sorted(set(expected) | set(actual))
        if key != "tables" and expected.get(key) != actual.get(key)
    ]
    expected_tables = expected.get("tables", {})
    actual_tables = actual.get("tables", {})
    differences.extend(
        f"table {table}: expected {expected_tables.get(table)}, "
        f"got {actual_tables.get(table)}"
        for table in sorted(set(expected_tables) | set(actual_tables))
        if expected_tables.get(table) != actual_tables.get(table)
    )
    raise FixtureCheckError(
        "the fixture differs from "
        + str(expected_path)
        + ":\n"
        + "\n".join(differences)
    )


def write_expected(*, expected_path: Path, actual: dict[str, Any]) -> None:
    """Record a reviewed run's values as the expected ones."""
    expected_path.parent.mkdir(parents=True, exist_ok=True)
    expected_path.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n")


def validate_parity(*, connection: Connection) -> None:
    """Prove the SQL-derived values equal the engine's own functions' output.

    On a sample: each chunk's D80 stamp against ``render_embedding_input``
    and ``location_facts_json``; each relation label against
    ``deterministic_fact_label``. On every claim: its text sits at its
    offsets in its chunk's body. On the smallest archived, forgotten and
    superseded lineages: the reconciler's own stale queries return nothing.
    """
    chunks = connection.execute(
        text(
            """
            SELECT c.chunk_id, c.doc_id, c.version_id, d.title, d.source_kind,
                   s.title AS section_title, s.node_path, s.role::text AS role,
                   (SELECT count(*) FROM chunks other
                    WHERE other.representation_id = c.representation_id) AS chunk_count,
                   search.search_text, c.location_header, c.embedding_text_hash,
                   c.location_facts_json
            FROM chunks c
            JOIN documents d ON d.doc_id = c.doc_id
            JOIN document_sections s ON s.section_id = c.section_id
            JOIN chunk_search search ON search.chunk_id = c.chunk_id
            ORDER BY c.chunk_id LIMIT :limit
            """
        ),
        {"limit": _PARITY_SAMPLE},
    ).mappings()
    for chunk in chunks:
        facts = LocationFacts(
            chunk_id=chunk["chunk_id"],
            doc_id=chunk["doc_id"],
            version_id=chunk["version_id"],
            title=chunk["title"],
            source_kind=chunk["source_kind"],
            section_title=chunk["section_title"],
            section_path=chunk["node_path"],
            section_role=chunk["role"],
            chunk_count=chunk["chunk_count"],
        )
        rendered = render_embedding_input(facts=facts, body=chunk["search_text"])
        stored = (
            chunk["location_header"],
            chunk["embedding_text_hash"],
            chunk["location_facts_json"],
        )
        engine = (
            rendered.location_header,
            rendered.embedding_text_hash,
            json.loads(
                location_facts_json(facts=facts, elements=rendered.location_elements)
            ),
        )
        if rendered.mode is not EmbedHeaderMode.BODY_ONLY or stored != engine:
            raise FixtureCheckError(
                f"chunk {chunk['chunk_id']}: the D80 stamp differs from the engine's"
            )
        if rendered.body != chunk["search_text"]:
            raise FixtureCheckError(f"chunk {chunk['chunk_id']}: body not normalized")
    relations = connection.execute(
        text(
            """
            SELECT r.relation_id, s.canonical_name, r.predicate, o.canonical_name,
                   r.fact_label
            FROM relations r
            JOIN entities s ON s.entity_id = r.subject_entity_id
            JOIN entities o ON o.entity_id = r.object_entity_id
            ORDER BY r.relation_id LIMIT :limit
            """
        ),
        {"limit": _PARITY_SAMPLE},
    ).all()
    for relation_id, subject, predicate, object_name, label in relations:
        expected = deterministic_fact_label(
            subject=subject, predicate=predicate, object_name=object_name
        )
        if label != expected:
            raise FixtureCheckError(f"relation {relation_id}: label {label!r}")
    misplaced = connection.execute(
        text(
            """
            SELECT count(*)
            FROM claims cl
            JOIN chunks c ON c.chunk_id = cl.chunk_id
            JOIN chunk_search s ON s.chunk_id = cl.chunk_id
            WHERE substr(s.search_text, cl.char_start - c.char_start + 1, :length)
                  <> cl.claim_text
            """
        ),
        {"length": CLAIM_LENGTH},
    ).scalar_one()
    if misplaced:
        raise FixtureCheckError(f"{misplaced} claims are not at their offsets")
    _validate_reconciled(connection=connection)


def _validate_reconciled(*, connection: Connection) -> None:
    """The engine's own stale-testimony queries find nothing left to retire."""
    catalog = LifecycleCatalog.on_connection(connection=connection)
    removed = connection.execute(
        text(
            """
            SELECT doc_id FROM (
                SELECT d.doc_id,
                       row_number() OVER (
                           PARTITION BY d.deleted_at IS NULL
                           ORDER BY (SELECT count(*) FROM claims c
                                     WHERE c.doc_id = d.doc_id), d.doc_id) AS rank
                FROM documents d
                WHERE (d.archived_at IS NOT NULL OR d.deleted_at IS NOT NULL)
            ) ranked
            WHERE rank <= :limit ORDER BY doc_id
            """
        ),
        {"limit": _RECONCILED_SAMPLE},
    ).scalars()
    for doc_id in removed:
        if catalog.stale_for_lineage_removal(doc_id=doc_id):
            raise FixtureCheckError(f"document {doc_id} keeps uncarried testimony")
    superseded = connection.execute(
        text(
            """
            SELECT d.doc_id, d.current_version_id FROM documents d
            WHERE EXISTS (
                SELECT 1 FROM document_versions v
                WHERE v.doc_id = d.doc_id AND v.superseded_at IS NOT NULL)
            ORDER BY d.doc_id LIMIT :limit
            """
        ),
        {"limit": _PARITY_SAMPLE},
    ).all()
    for doc_id, current_version_id in superseded:
        if catalog.stale_for_supersession(
            doc_id=doc_id, current_version_id=current_version_id
        ):
            raise FixtureCheckError(f"document {doc_id} keeps superseded testimony")
