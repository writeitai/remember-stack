"""Batch document provenance reads for T4, convergence and fact adjudication."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy import text
from sqlalchemy.engine import Connection

from rememberstack.core.source_provenance import AUTHOR_LIMIT
from rememberstack.core.source_provenance import bounded_provenance
from rememberstack.core.source_provenance import clean_source_text
from rememberstack.core.source_provenance import Provenance
from rememberstack.core.source_provenance import source_date
from rememberstack.core.source_provenance import source_location
from rememberstack.core.source_provenance import SOURCES_PER_CANDIDATE
from rememberstack.core.source_provenance import TAG_LIMIT
from rememberstack.core.source_provenance import trim_provenance
from rememberstack.spine.profile_refresher import SalientFact

FACT_PROVENANCE_BUDGET: Final = 8_000


@dataclass(frozen=True)
class ClaimSource:
    """Provenance from one live lineage and, when resolved, a carrying version."""

    doc_id: UUID
    version_id: UUID | None
    lineage: Provenance
    version: Provenance
    asserted_at: datetime | None
    claim_text: str | None

    def dated_provenance(self) -> Provenance:
        """Return the document fields and the claim's assertion date."""
        date = source_date(self.asserted_at)
        return {**self.lineage, **self.version, **({"date": date} if date else {})}


def load_claim_sources(
    *,
    connection: Connection,
    deployment_id: UUID,
    claim_ids: list[UUID],
    for_identity: bool = False,
) -> dict[UUID, ClaimSource]:
    """Resolve claim sources in one read, preserving lineage-only fact evidence."""
    if not claim_ids:
        return {}
    return {
        row["claim_id"]: _claim_source(row)
        for row in connection.execute(
            _CLAIM_SOURCES,
            {
                "deployment_id": deployment_id,
                "claim_ids": claim_ids,
                "unarchived_only": for_identity,
                "include_claim_text": for_identity,
            },
        ).mappings()
    }


def recognition_sources(
    *,
    connection: Connection,
    deployment_id: UUID,
    mention_claim_id: UUID,
    salient: Mapping[UUID, tuple[SalientFact, ...]],
) -> tuple[Provenance | None, dict[UUID, tuple[Provenance, ...]]]:
    """Read the mention and each selectable candidate's ranked sources together."""
    facts = [
        (entity_id, rank, fact.kind, fact.fact_id)
        for entity_id, rows in salient.items()
        for rank, fact in enumerate(rows)
    ]
    incoming = None
    candidates: dict[UUID, list[Provenance]] = {}
    for row in connection.execute(
        _RECOGNITION_SOURCES,
        {
            "deployment_id": deployment_id,
            "mention_claim_id": mention_claim_id,
            "entity_ids": [entity_id for entity_id, _, _, _ in facts],
            "ranks": [rank for _, rank, _, _ in facts],
            "kinds": [kind for _, _, kind, _ in facts],
            "fact_ids": [fact_id for _, _, _, fact_id in facts],
            "unarchived_only": True,
            "include_claim_text": False,
            "sources_per_candidate": SOURCES_PER_CANDIDATE,
        },
    ).mappings():
        if row["version_id"] is None:
            continue
        fields = _claim_source(row).dated_provenance()
        if row["entity_id"] is None:
            incoming = fields
        else:
            candidates.setdefault(row["entity_id"], []).append(fields)
    return incoming, {entity_id: tuple(rows) for entity_id, rows in candidates.items()}


def fact_source_provenance(
    *, sources: Mapping[UUID, ClaimSource], incoming_claim_id: UUID
) -> dict[str, Provenance]:
    """Resolve document-grained consensus, then retain only the budgeted fields.

    The sources mapping is in snapshot claim order. Lineage fields are always
    eligible on a live document. A version field needs every claim's carrier
    to be resolved and agree on the field.
    """
    grouped: dict[UUID, list[ClaimSource]] = {}
    for source in sources.values():
        grouped.setdefault(source.doc_id, []).append(source)
    by_doc: dict[UUID, Provenance] = {}
    for doc_id, attached in grouped.items():
        first = attached[0]
        fields = dict(first.lineage)
        if all(source.version_id is not None for source in attached):
            fields.update(
                (key, value)
                for key, value in first.version.items()
                if all(source.version.get(key) == value for source in attached)
            )
        by_doc[doc_id] = bounded_provenance(fields)
    order = list(by_doc)
    if (incoming := sources.get(incoming_claim_id)) is not None:
        order.remove(incoming.doc_id)
        order.insert(0, incoming.doc_id)
    trim_provenance([by_doc[doc_id] for doc_id in order], budget=FACT_PROVENANCE_BUDGET)
    return {str(doc_id): fields for doc_id, fields in by_doc.items() if fields}


def _claim_source(row: RowMapping) -> ClaimSource:
    lineage: Provenance = {"source_kind": row["source_kind"]}
    if row["tags"]:
        lineage["tags"] = row["tags"]
    version: Provenance = {}
    if row["version_id"] is not None:
        title = clean_source_text(row["version_title"]) or clean_source_text(
            row["lineage_title"]
        )
        location = source_location(
            row["source_path"],
            row["source_ref"] if row["source_kind"] != "upload" else None,
            row["source_uri"],
            row["file_name"],
        )
        if title:
            version["title"] = title
        if location:
            version["location"] = location
        if row["authors"]:
            version["authors"] = row["authors"]
    return ClaimSource(
        doc_id=row["doc_id"],
        version_id=row["version_id"],
        lineage=lineage,
        version=version,
        asserted_at=row["asserted_at"],
        claim_text=row["claim_text"],
    )


# Both identity stages use the same D153 eligibility arms. Convergence limits
# this to the first claim per fact. T4 keeps the first claim per fact and doc.
ELIGIBLE_FACT_SUPPORT_SQL = """
      FROM (
        SELECT evidence.claim_id, evidence.doc_id
        FROM relation_evidence evidence
        WHERE fact.kind = 'relation'
          AND evidence.relation_id = fact.fact_id
          AND evidence.deployment_id = :deployment_id
          AND evidence.stance = 'supports'
        UNION ALL
        SELECT evidence.claim_id, evidence.doc_id
        FROM observation_evidence evidence
        WHERE fact.kind = 'observation'
          AND evidence.observation_id = fact.fact_id
          AND evidence.deployment_id = :deployment_id
          AND evidence.stance = 'supports'
      ) AS support
      JOIN claims claim
        ON claim.deployment_id = :deployment_id
       AND claim.claim_id = support.claim_id
       AND claim.doc_id = support.doc_id
       AND claim.is_current_testimony
      JOIN documents document
        ON document.deployment_id = :deployment_id
       AND document.doc_id = claim.doc_id
       AND document.archived_at IS NULL
       AND document.deleted_at IS NULL
      WHERE EXISTS (
              SELECT 1 FROM memory_v1.claims_live live
              WHERE live.deployment_id = claim.deployment_id
                AND live.claim_id = claim.claim_id
                AND live.doc_id = claim.doc_id
              OFFSET 0
            )
         OR EXISTS (
              SELECT 1 FROM v_memory_claim_carried_periodised carried
              WHERE carried.deployment_id = claim.deployment_id
                AND carried.claim_id = claim.claim_id
                AND carried.doc_id = claim.doc_id
              OFFSET 0
            )
"""

_CARRIERS = """
    carriers AS MATERIALIZED (
      SELECT claim.claim_id, claim.doc_id, claim.asserted_at,
             CASE WHEN :include_claim_text THEN claim.claim_text END AS claim_text,
             coalesce(origin.version_id, carried.version_id) AS version_id
      FROM (SELECT DISTINCT claim_id FROM requested) input
      JOIN claims claim ON claim.deployment_id = :deployment_id
                       AND claim.claim_id = input.claim_id
                       AND (NOT :include_claim_text OR claim.is_current_testimony)
      JOIN documents document ON document.deployment_id = claim.deployment_id
                             AND document.doc_id = claim.doc_id
                             AND document.deleted_at IS NULL
                             AND (NOT :unarchived_only OR document.archived_at IS NULL)
      LEFT JOIN LATERAL (
        SELECT version.version_id
        FROM chunks chunk
        JOIN document_versions version
          ON version.deployment_id = chunk.deployment_id
         AND version.version_id = chunk.version_id
         AND version.doc_id = claim.doc_id
         AND version.current_representation_id = chunk.representation_id
         AND version.deleted_at IS NULL
        JOIN document_representations reading
          ON reading.deployment_id = chunk.deployment_id
         AND reading.representation_id = chunk.representation_id
         AND reading.status = 'ready'
        WHERE chunk.deployment_id = claim.deployment_id
          AND chunk.chunk_id = claim.chunk_id
      ) origin ON true
      LEFT JOIN LATERAL (
        SELECT version.version_id
        FROM chunk_claims occurrence
        JOIN chunks chunk ON chunk.deployment_id = occurrence.deployment_id
                         AND chunk.chunk_id = occurrence.chunk_id
        JOIN document_versions version
          ON version.deployment_id = chunk.deployment_id
         AND version.version_id = chunk.version_id
         AND version.doc_id = claim.doc_id
         AND version.current_representation_id = chunk.representation_id
         AND version.deleted_at IS NULL
        JOIN document_representations reading
          ON reading.deployment_id = chunk.deployment_id
         AND reading.representation_id = chunk.representation_id
         AND reading.status = 'ready'
        WHERE origin.version_id IS NULL
          AND occurrence.deployment_id = claim.deployment_id
          AND occurrence.claim_id = claim.claim_id
        ORDER BY version.version_no DESC, version.version_id DESC
        LIMIT 1
      ) carried ON true
    )
"""

_METADATA = rf"""
    , lineages AS MATERIALIZED (
      SELECT document.doc_id, document.source_kind, document.title AS lineage_title,
             document.source_ref, document.source_uri,
             ARRAY(
               SELECT tag.name
               FROM document_tags assignment
               JOIN tags tag USING (deployment_id, tag_id)
               WHERE assignment.deployment_id = :deployment_id
                 AND assignment.doc_id = document.doc_id
               ORDER BY lower(tag.name), tag.name
               LIMIT {TAG_LIMIT}
             ) AS tags
      FROM (SELECT DISTINCT doc_id FROM carriers) source
      JOIN documents document ON document.deployment_id = :deployment_id
                             AND document.doc_id = source.doc_id
    ), versions AS MATERIALIZED (
      SELECT source.version_id, metadata.title AS version_title,
             metadata.source_path, metadata.file_name,
             ARRAY(
               SELECT author
               FROM (
                 SELECT ordinal, CASE
                   WHEN name <> '' AND address <> '' AND name <> address
                     THEN name || ' <' || address || '>'
                   ELSE coalesce(nullif(name, ''), address)
                 END AS author
                 FROM (
                   SELECT ordinal,
                     regexp_replace(regexp_replace(coalesce(display_name, ''),
                         U&'[\0001-\001F\007F-\009F]+', ' ', 'g'),
                         '^[[:space:]]+|[[:space:]]+$', '', 'g') AS name,
                     regexp_replace(regexp_replace(coalesce(address, ''),
                         U&'[\0001-\001F\007F-\009F]+', ' ', 'g'),
                         '^[[:space:]]+|[[:space:]]+$', '', 'g') AS address
                   FROM document_people
                   WHERE deployment_id = :deployment_id
                     AND version_id = source.version_id AND role = 'author'
                 ) cleaned
               ) formatted
               WHERE author <> ''
               GROUP BY author
               ORDER BY min(ordinal)
               LIMIT {AUTHOR_LIMIT}
             ) AS authors
      FROM (SELECT DISTINCT version_id FROM carriers WHERE version_id IS NOT NULL) source
      LEFT JOIN document_metadata metadata ON metadata.deployment_id = :deployment_id
                                          AND metadata.version_id = source.version_id
    )
    SELECT requested.*, carriers.doc_id, carriers.version_id, carriers.asserted_at,
           carriers.claim_text, lineages.source_kind, lineages.lineage_title,
           lineages.source_ref, lineages.source_uri, lineages.tags,
           versions.version_title, versions.source_path, versions.file_name, versions.authors
    FROM requested
    JOIN carriers USING (claim_id)
    JOIN lineages ON lineages.doc_id = carriers.doc_id
    LEFT JOIN versions ON versions.version_id = carriers.version_id
"""

_CLAIM_SOURCES = text(
    f"""
    WITH requested AS (
      SELECT claim_id, position
      FROM unnest(CAST(:claim_ids AS uuid[])) WITH ORDINALITY AS input(claim_id, position)
    ), {_CARRIERS}
    {_METADATA}
    ORDER BY requested.position
    """
)

_RECOGNITION_SOURCES = text(
    f"""
    WITH nominated AS (
      SELECT *
      FROM unnest(CAST(:entity_ids AS uuid[]), CAST(:ranks AS int[]),
                  CAST(:kinds AS text[]), CAST(:fact_ids AS uuid[]))
           AS input(entity_id, rank, kind, fact_id)
    ), supported AS MATERIALIZED (
      SELECT fact.kind, fact.fact_id, source.doc_id, source.claim_id
      FROM (SELECT DISTINCT kind, fact_id FROM nominated) fact
      CROSS JOIN LATERAL (
        SELECT DISTINCT ON (support.doc_id) support.doc_id, support.claim_id
        {ELIGIBLE_FACT_SUPPORT_SQL}
        ORDER BY support.doc_id, support.claim_id
        LIMIT :sources_per_candidate
      ) source
    ), best_by_doc AS (
      SELECT DISTINCT ON (n.entity_id, s.doc_id) n.entity_id, n.rank, s.doc_id, s.claim_id
      FROM nominated n JOIN supported s USING (kind, fact_id)
      ORDER BY n.entity_id, s.doc_id, n.rank, s.claim_id
    ), ranked AS (
      SELECT entity_id, rank, claim_id,
             row_number() OVER (PARTITION BY entity_id ORDER BY rank, doc_id) AS position
      FROM best_by_doc
    ), requested AS (
      SELECT entity_id, position, claim_id FROM ranked WHERE position <= :sources_per_candidate
      UNION ALL
      SELECT NULL::uuid, 0, CAST(:mention_claim_id AS uuid)
    ), {_CARRIERS}
    {_METADATA}
    ORDER BY requested.entity_id, requested.position
    """
)
