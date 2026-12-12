"""Resolve the fixture's roles and prove each one, every floor and the views.

Roles and floors are checked against the base tables, with index-driven
statements, so validation stays cheap at every size. Each memory_v1 view
the reads use is probed once, for a role row, to prove it shows the
synthetic data.
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from benchmarks.read_growth.plan import COMMON_TERM
from benchmarks.read_growth.plan import FIRST_TAG_NAME
from benchmarks.read_growth.plan import FLOOR
from benchmarks.read_growth.plan import HEAVIEST_CLAIMS
from benchmarks.read_growth.plan import HUB_NAME
from benchmarks.read_growth.plan import LATE_START
from benchmarks.read_growth.plan import PREDICATE_COUNT
from benchmarks.read_growth.plan import ROLE_PREDICATE
from benchmarks.read_growth.plan import SMALL_PAGE_FLOOR
from benchmarks.read_growth.plan import synthetic_id
from benchmarks.read_growth.plan import TAG_COUNT
from benchmarks.read_growth.plan import TODAY
from benchmarks.read_growth.plan import TYPICAL_CLAIMS

RoleValue = str | list[str]

COMMON_TERM_SAMPLE = 200
"""Live documents, earliest first, the common term's share is measured on."""

VIEW_PROBES = (
    ("documents_live", "doc_id", "typical_document"),
    ("document_versions_visible", "version_id", "version"),
    ("sections_live", "doc_id", "heaviest_document"),
    ("chunks_live", "chunk_id", "chunk"),
    ("claims_live", "claim_id", "claim"),
    ("claims_visible_history", "claim_id", "claim"),
    ("mentions_live", "doc_id", "typical_document"),
    ("entities_current", "entity_id", "typical_entity"),
    ("entity_aliases_current", None, None),
    ("entity_document_mentions", "doc_id", "typical_document"),
    ("facts_current", "fact_id", "relation"),
    ("facts_visible_history", "fact_id", "hub_observation"),
    ("tags_current", "tag_id", "first_tag"),
    ("document_tags_live", "doc_id", "heaviest_document"),
    ("testimony_currency_events_visible", None, None),
)
"""One probe per memory_v1 view the reads use: (view, column, role)."""


class FixtureCheckError(RuntimeError):
    """A generated fixture breaks a §8.2 shape, floor or role."""


def resolve_roles(
    *, connection: Connection, deployment_id: UUID
) -> dict[str, RoleValue]:
    """Each fixture role's one value, as the harness binds it."""
    hub = synthetic_id(kind="entity", key="hub")
    heaviest = synthetic_id(kind="doc", key="1")
    relation_id, predicate = connection.execute(
        text(
            """
            SELECT relation_id, predicate FROM relations
            WHERE deployment_id = :d AND subject_entity_id = :hub
              AND invalidated_at IS NULL AND predicate IS NOT NULL
            ORDER BY ingested_at DESC, relation_id DESC
            LIMIT 1
            """
        ),
        {"d": deployment_id, "hub": hub},
    ).one()
    version_id = connection.execute(
        text("SELECT current_version_id FROM documents WHERE doc_id = :doc"),
        {"doc": heaviest},
    ).scalar_one()
    section_key = connection.execute(
        text(
            """
            SELECT s.section_key FROM document_sections s
            JOIN chunks c ON c.section_id = s.section_id
            WHERE c.chunk_id = :chunk
            """
        ),
        {"chunk": synthetic_id(kind="chunk", key="1.1.0")},
    ).scalar_one()
    forget_id = connection.execute(
        text(
            """
            SELECT forget_id FROM forgets
            WHERE deployment_id = :d AND status = 'erasing'
            ORDER BY requested_at, forget_id
            LIMIT 1
            """
        ),
        {"d": deployment_id},
    ).scalar_one()
    return {
        "deployment": str(deployment_id),
        "heaviest_document": str(heaviest),
        "typical_document": str(synthetic_id(kind="doc", key="2")),
        "hub_entity": str(hub),
        "hub_entity_name": HUB_NAME,
        # two hops from the hub: hub -> 2.1 -> 2.2 (source.write_facts)
        "typical_entity": str(synthetic_id(kind="entity", key="2.2")),
        "merged_entity": str(synthetic_id(kind="entity", key="chain.1")),
        "hub_observation": str(synthetic_id(kind="observation", key="hub")),
        "relation": str(relation_id),
        "predicate": str(predicate),
        "tags": [
            str(synthetic_id(kind="tag", key="1")),
            str(synthetic_id(kind="tag", key="2")),
        ],
        "claim": str(synthetic_id(kind="claim", key="1.1.0")),
        "chunk": str(synthetic_id(kind="chunk", key="1.1.0")),
        "version": str(version_id),
        "section": str(section_key),
        "forget": str(forget_id),
        "common_term": COMMON_TERM,
        "today": TODAY.isoformat().replace("+00:00", "Z"),
    }


def validate_roles(
    *, connection: Connection, roles: dict[str, RoleValue], size: int
) -> None:
    """Prove every role has its declared shape, from the base tables."""
    params = _params(roles=roles)
    params["size"] = size
    for name, sql in _ROLE_CHECKS:
        if not connection.execute(text(sql), params).scalar_one():
            raise FixtureCheckError(f"role {name} does not have its declared shape")


def validate_floors(*, connection: Connection, roles: dict[str, RoleValue]) -> None:
    """Every value bound to a next-page entry has enough qualifying rows."""
    params = _params(roles=roles)
    for name, floor, sql in _FLOOR_COUNTS:
        count = connection.execute(text(sql), params).scalar_one()
        if count < floor:
            raise FixtureCheckError(f"floor {name}: {count} rows, need {floor}")


def validate_views(*, connection: Connection, roles: dict[str, RoleValue]) -> None:
    """Every memory_v1 view the reads use shows a synthetic role row.

    Each probe looks up one role row by its key, so its cost does not grow
    with the fixture where the view lets the key reach an index.
    """
    params = _params(roles=roles)
    for view, column, role in VIEW_PROBES:
        where = f"WHERE {column} = CAST(:{role} AS uuid)" if column else ""
        if not connection.execute(
            text(f"SELECT EXISTS (SELECT 1 FROM memory_v1.{view} {where})"), params
        ).scalar_one():
            raise FixtureCheckError(f"memory_v1.{view} does not show the fixture")


def _params(*, roles: dict[str, RoleValue]) -> dict[str, object]:
    """Statement parameters: every role, the first role tag, the constants."""
    params: dict[str, object] = dict(roles)
    params["first_tag"] = roles["tags"][0]
    params["tag_ids"] = roles["tags"]
    params["late_start"] = LATE_START
    params["term_pattern"] = rf"\m{COMMON_TERM}\M"
    params["term_sample"] = COMMON_TERM_SAMPLE
    return params


_LIVE_DOCUMENT = """
    d.deleted_at IS NULL AND d.archived_at IS NULL
"""

_HAS_TERM_CLAIM = """
    EXISTS (SELECT 1 FROM claims c
            WHERE c.doc_id = d.doc_id AND c.is_current_testimony
              AND c.claim_text ~* :term_pattern)
"""

_VALID_IN_JUNE = """
    r.invalidated_at IS NULL
    AND coalesce(r.valid_from, '-infinity') <= '2026-06-01T00:00:00Z'
    AND coalesce(r.valid_until, 'infinity') > '2026-06-01T00:00:00Z'
"""
"""The catalog's ``valid_at`` instant (``api.lookup_relations:subject_valid_at``)."""

_ROLE_CHECKS = (
    (
        "deployment",
        "SELECT EXISTS (SELECT 1 FROM deployments "
        "WHERE deployment_id = CAST(:deployment AS uuid))",
    ),
    (
        "heaviest_document",
        f"""
        SELECT (SELECT count(*) FROM claims
                WHERE deployment_id = CAST(:deployment AS uuid)
                  AND doc_id = CAST(:heaviest_document AS uuid)
                  AND is_current_testimony) = {HEAVIEST_CLAIMS}
           AND NOT EXISTS (
               SELECT 1 FROM claims
               WHERE deployment_id = CAST(:deployment AS uuid) AND is_current_testimony
                 AND doc_id <> CAST(:heaviest_document AS uuid)
               GROUP BY doc_id HAVING count(*) >= {HEAVIEST_CLAIMS})
           AND EXISTS (SELECT 1 FROM documents d
                       WHERE d.doc_id = CAST(:heaviest_document AS uuid)
                         AND {_LIVE_DOCUMENT})
        """,
    ),
    (
        "typical_document",
        f"""
        SELECT (SELECT count(*) FROM claims
                WHERE deployment_id = CAST(:deployment AS uuid)
                  AND doc_id = CAST(:typical_document AS uuid)
                  AND is_current_testimony) = {TYPICAL_CLAIMS}
           AND EXISTS (SELECT 1 FROM documents d
                       WHERE d.doc_id = CAST(:typical_document AS uuid)
                         AND {_LIVE_DOCUMENT})
        """,
    ),
    (
        "hub_entity",
        f"""
        SELECT (SELECT count(DISTINCT m.doc_id)
                FROM resolution_decisions rd
                JOIN mentions m ON m.mention_id = rd.mention_id
                JOIN documents d ON d.doc_id = m.doc_id
                WHERE rd.deployment_id = CAST(:deployment AS uuid)
                  AND rd.entity_id = CAST(:hub_entity AS uuid)
                  AND rd.superseded_by IS NULL AND {_LIVE_DOCUMENT}) * 4 >= :size
           AND EXISTS (SELECT 1 FROM entities
                       WHERE entity_id = CAST(:hub_entity AS uuid)
                         AND status = 'active'
                         AND canonical_name = :hub_entity_name)
        """,
    ),
    (
        "typical_entity",
        """
        SELECT (SELECT count(DISTINCT m.doc_id)
                FROM resolution_decisions rd
                JOIN mentions m ON m.mention_id = rd.mention_id
                WHERE rd.deployment_id = CAST(:deployment AS uuid)
                  AND rd.entity_id IN (
                      SELECT entity_id FROM entities
                      WHERE entity_id = CAST(:typical_entity AS uuid)
                         OR merged_into = CAST(:typical_entity AS uuid))
                  AND rd.superseded_by IS NULL) = 1
           AND EXISTS (SELECT 1 FROM entities
                       WHERE entity_id = CAST(:typical_entity AS uuid)
                         AND status = 'active')
        """,
    ),
    (
        "typical_entity route from hub_entity",
        """
        SELECT EXISTS (
            SELECT 1 FROM relations one
            JOIN relations two ON two.subject_entity_id = one.object_entity_id
            WHERE one.subject_entity_id = CAST(:hub_entity AS uuid)
              AND two.object_entity_id = CAST(:typical_entity AS uuid)
              AND one.invalidated_at IS NULL AND two.invalidated_at IS NULL
              AND coalesce(one.valid_until, 'infinity') > CAST(:today AS timestamptz)
              AND coalesce(two.valid_until, 'infinity') > CAST(:today AS timestamptz))
        """,
    ),
    (
        "merged_entity",
        """
        SELECT EXISTS (
            SELECT 1
            FROM entities one
            JOIN entities two ON two.entity_id = one.merged_into
            JOIN entities three ON three.entity_id = two.merged_into
            WHERE one.entity_id = CAST(:merged_entity AS uuid)
              AND three.merged_into = CAST(:hub_entity AS uuid))
           AND EXISTS (SELECT 1 FROM v_memory_entity_survivor
                       WHERE entity_id = CAST(:merged_entity AS uuid)
                         AND survivor_entity_id = CAST(:hub_entity AS uuid))
        """,
    ),
    (
        "hub_observation",
        """
        SELECT EXISTS (SELECT 1 FROM observations
                       WHERE observation_id = CAST(:hub_observation AS uuid)
                         AND subject_entity_id = CAST(:hub_entity AS uuid)
                         AND invalidated_at IS NULL
                         AND evidence_count * 100 >= :size
                         AND valid_from < CAST(:today AS timestamptz)
                         AND (valid_until IS NULL
                              OR valid_until > CAST(:today AS timestamptz)))
        """,
    ),
    (
        "relation",
        """
        SELECT EXISTS (SELECT 1 FROM relations
                       WHERE relation_id = CAST(:relation AS uuid)
                         AND predicate = :predicate AND invalidated_at IS NULL
                         AND evidence_count > 0
                         AND CAST(:hub_entity AS uuid)
                             IN (subject_entity_id, object_entity_id))
        """,
    ),
    (
        "predicate",
        f"""
        SELECT :predicate = '{ROLE_PREDICATE}'
           AND (SELECT count(*) FROM predicates
                WHERE deployment_id = CAST(:deployment AS uuid)) >= {PREDICATE_COUNT}
        """,
    ),
    (
        "tags",
        f"""
        SELECT (SELECT count(*) FROM tags
                WHERE tag_id = ANY(CAST(:tag_ids AS uuid[]))) = 2
           AND (SELECT name FROM tags WHERE tag_id = CAST(:first_tag AS uuid))
               = '{FIRST_TAG_NAME}'
           AND (SELECT count(*) FROM tags
                WHERE deployment_id = CAST(:deployment AS uuid)) = {TAG_COUNT}
        """,
    ),
    (
        "claim",
        """
        SELECT EXISTS (SELECT 1 FROM claims c
                       WHERE c.claim_id = CAST(:claim AS uuid)
                         AND c.doc_id = CAST(:heaviest_document AS uuid)
                         AND c.chunk_id = CAST(:chunk AS uuid)
                         AND c.is_current_testimony
                         AND c.char_start = (
                             SELECT min(char_start) FROM claims
                             WHERE deployment_id = CAST(:deployment AS uuid)
                               AND doc_id = CAST(:heaviest_document AS uuid)
                               AND is_current_testimony))
        """,
    ),
    (
        "chunk",
        """
        SELECT EXISTS (SELECT 1 FROM chunks
                       WHERE chunk_id = CAST(:chunk AS uuid)
                         AND doc_id = CAST(:heaviest_document AS uuid)
                         AND version_id = CAST(:version AS uuid))
        """,
    ),
    (
        "version",
        """
        SELECT EXISTS (SELECT 1 FROM documents d
                       JOIN document_versions v ON v.version_id = d.current_version_id
                       WHERE d.doc_id = CAST(:heaviest_document AS uuid)
                         AND v.version_id = CAST(:version AS uuid)
                         AND v.status = 'ready' AND v.deleted_at IS NULL)
        """,
    ),
    (
        "section",
        """
        SELECT EXISTS (SELECT 1 FROM document_sections
                       WHERE doc_id = CAST(:heaviest_document AS uuid)
                         AND version_id = CAST(:version AS uuid)
                         AND section_key = :section
                         AND own_content_hash IS NOT NULL)
        """,
    ),
    (
        "section reference to typical_document",
        """
        SELECT EXISTS (SELECT 1 FROM document_crossrefs x
                       JOIN document_reference_generations g
                         ON g.generation_id = x.generation_id
                        AND g.status = 'active' AND g.origin = 'supplied'
                       WHERE x.from_doc_id = CAST(:heaviest_document AS uuid)
                         AND x.from_version_id = CAST(:version AS uuid)
                         AND x.from_section_key = :section
                         AND x.kind = 'refers_to' AND x.resolved
                         AND x.to_doc_id = CAST(:typical_document AS uuid))
        """,
    ),
    (
        "forget",
        """
        SELECT EXISTS (SELECT 1 FROM forgets f
                       JOIN documents d ON d.doc_id = f.doc_id
                       WHERE f.forget_id = CAST(:forget AS uuid)
                         AND f.status = 'erasing' AND f.completed_at IS NULL
                         AND d.deleted_at IS NOT NULL)
        """,
    ),
    (
        "common_term",
        """
        WITH sample AS (
            SELECT d.doc_id FROM documents d
            WHERE d.deployment_id = CAST(:deployment AS uuid) AND d.deleted_at IS NULL
              AND d.archived_at IS NULL
            ORDER BY d.first_seen_at, d.doc_id
            LIMIT :term_sample
        )
        SELECT 2 * count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM claims c
                   WHERE c.deployment_id = CAST(:deployment AS uuid)
                     AND c.doc_id = s.doc_id AND c.is_current_testimony
                     AND c.claim_text ~* :term_pattern)) > count(*)
           AND 2 * count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM chunks ch
                   JOIN chunk_search cs ON cs.chunk_id = ch.chunk_id
                   WHERE ch.deployment_id = CAST(:deployment AS uuid)
                     AND ch.doc_id = s.doc_id
                     AND cs.search_text ~* :term_pattern)) > count(*)
        FROM sample s
        """,
    ),
    (
        "today",
        """
        SELECT CAST(:today AS timestamptz) > greatest(
            (SELECT max(ingested_at) FROM document_versions),
            (SELECT max(archived_at) FROM documents),
            (SELECT max(requested_at) FROM forgets),
            (SELECT max(updated_at) FROM relations),
            (SELECT max(updated_at) FROM observations),
            (SELECT max(updated_at) FROM entities),
            (SELECT max(decided_at) FROM merge_events),
            (SELECT max(occurred_at) FROM testimony_currency_events))
        """,
    ),
)

_FLOOR_COUNTS = (
    (
        "archived documents",
        FLOOR,
        """
        SELECT count(*) FROM documents d
        WHERE d.deleted_at IS NULL AND d.archived_at IS NOT NULL
        """,
    ),
    (
        "documents carrying both role tags",
        FLOOR,
        f"""
        SELECT count(*) FROM documents d
        WHERE {_LIVE_DOCUMENT}
          AND (SELECT count(*) FROM document_tags t
               WHERE t.doc_id = d.doc_id
                 AND t.tag_id = ANY(CAST(:tag_ids AS uuid[]))) = 2
        """,
    ),
    (
        "relations of the role predicate",
        FLOOR,
        """
        SELECT count(*) FROM relations
        WHERE deployment_id = CAST(:deployment AS uuid) AND predicate = :predicate
          AND invalidated_at IS NULL
        """,
    ),
    (
        "relations of hub_entity",
        FLOOR,
        """
        SELECT count(*) FROM relations
        WHERE deployment_id = CAST(:deployment AS uuid) AND invalidated_at IS NULL
          AND CAST(:hub_entity AS uuid) IN (subject_entity_id, object_entity_id)
        """,
    ),
    (
        "markdown documents",
        FLOOR,
        f"""
        SELECT count(*) FROM documents d
        WHERE {_LIVE_DOCUMENT} AND d.source_uri ~* '[.](md|markdown)$'
        """,
    ),
    (
        "documents whose latest version is ready",
        FLOOR,
        f"""
        SELECT count(*) FROM documents d
        JOIN LATERAL (SELECT v.status FROM document_versions v
                      WHERE v.doc_id = d.doc_id AND v.deleted_at IS NULL
                      ORDER BY v.version_no DESC LIMIT 1) latest ON true
        WHERE {_LIVE_DOCUMENT} AND latest.status = 'ready'
        """,
    ),
    (
        "documents whose latest version failed",
        SMALL_PAGE_FLOOR,
        f"""
        SELECT count(*) FROM documents d
        JOIN LATERAL (SELECT v.status FROM document_versions v
                      WHERE v.doc_id = d.doc_id AND v.deleted_at IS NULL
                      ORDER BY v.version_no DESC LIMIT 1) latest ON true
        WHERE {_LIVE_DOCUMENT} AND latest.status = 'failed'
        """,
    ),
    (
        "documents whose latest version is processing",
        1,
        f"""
        SELECT count(*) FROM documents d
        JOIN LATERAL (SELECT v.status FROM document_versions v
                      WHERE v.doc_id = d.doc_id AND v.deleted_at IS NULL
                      ORDER BY v.version_no DESC LIMIT 1) latest ON true
        WHERE {_LIVE_DOCUMENT}
          AND latest.status IN ('ingesting', 'converting', 'structuring')
        """,
    ),
    (
        "documents uploaded, published and modified after the late instant",
        FLOOR,
        f"""
        SELECT count(*) FROM documents d
        JOIN document_versions v ON v.version_id = d.current_version_id
        WHERE {_LIVE_DOCUMENT} AND d.first_seen_at >= :late_start
          AND v.published_at >= date_trunc('day', CAST(:late_start AS timestamptz))
          AND v.source_modified_at >= :late_start
        """,
    ),
    (
        "file types with a live document (of 15)",
        15,
        f"""
        SELECT count(DISTINCT coalesce(
                   substring(d.source_uri FROM '[.]([a-z0-9]+)$'), 'other'))
        FROM documents d WHERE {_LIVE_DOCUMENT}
        """,
    ),
    (
        "identity merges",
        SMALL_PAGE_FLOOR,
        """
        SELECT count(*) FROM merge_events
        WHERE deployment_id = CAST(:deployment AS uuid)
        """,
    ),
    (
        "current relations of hub_entity with the role predicate",
        FLOOR,
        """
        SELECT count(*) FROM relations
        WHERE deployment_id = CAST(:deployment AS uuid)
          AND subject_entity_id = CAST(:hub_entity AS uuid)
          AND predicate = :predicate AND invalidated_at IS NULL
          AND coalesce(valid_until, 'infinity') > CAST(:today AS timestamptz)
        """,
    ),
    (
        "relations of hub_entity valid at 2026-06-01",
        FLOOR,
        f"""
        SELECT count(*) FROM relations r
        WHERE r.deployment_id = CAST(:deployment AS uuid)
          AND r.subject_entity_id = CAST(:hub_entity AS uuid) AND {_VALID_IN_JUNE}
        """,
    ),
    (
        "relations of hub_entity valid at 2026-06-01 with common_term evidence",
        1,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM relations r
            JOIN relation_evidence e ON e.relation_id = r.relation_id
            JOIN claims c ON c.claim_id = e.claim_id
            WHERE r.deployment_id = CAST(:deployment AS uuid)
              AND r.subject_entity_id = CAST(:hub_entity AS uuid) AND {_VALID_IN_JUNE}
              AND c.claim_text ~* :term_pattern
            LIMIT 1) x
        """,
    ),
    (
        "documents carrying neither role tag",
        SMALL_PAGE_FLOOR,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM documents d
            WHERE {_LIVE_DOCUMENT}
              AND NOT EXISTS (SELECT 1 FROM document_tags t
                              WHERE t.doc_id = d.doc_id
                                AND t.tag_id = ANY(CAST(:tag_ids AS uuid[])))
            LIMIT {SMALL_PAGE_FLOOR}) x
        """,
    ),
    (
        "documents carrying both role tags with a common_term claim",
        1,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM documents d
            WHERE {_LIVE_DOCUMENT}
              AND (SELECT count(*) FROM document_tags t
                   WHERE t.doc_id = d.doc_id
                     AND t.tag_id = ANY(CAST(:tag_ids AS uuid[]))) = 2
              AND {_HAS_TERM_CLAIM}
            LIMIT 1) x
        """,
    ),
    (
        "alice@acme.com documents created since 2025 with a common_term claim",
        1,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM documents d
            JOIN document_people p ON p.version_id = d.current_version_id
             AND p.role = 'author' AND p.normalized_address = 'alice@acme.com'
            JOIN document_metadata m ON m.version_id = d.current_version_id
             AND m.created_at >= '2025-01-01T00:00:00Z'
            WHERE {_LIVE_DOCUMENT} AND {_HAS_TERM_CLAIM}
            LIMIT 1) x
        """,
    ),
    (
        "spreadsheet-family documents with a common_term claim",
        1,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM documents d
            JOIN document_metadata m ON m.version_id = d.current_version_id
             AND m.family = 'spreadsheet'
            WHERE {_LIVE_DOCUMENT} AND {_HAS_TERM_CLAIM}
            LIMIT 1) x
        """,
    ),
    (
        "current relations labelled invoice exporter with evidence",
        1,
        """
        SELECT count(*) FROM (
            SELECT 1 FROM relations
            WHERE deployment_id = CAST(:deployment AS uuid)
              AND fact_label ~~* '%invoice exporter%' AND evidence_count > 0
              AND invalidated_at IS NULL
            LIMIT 1) x
        """,
    ),
    (
        "current relations whose newest testimony contradicts",
        1,
        """
        SELECT count(*) FROM relations r
        WHERE r.relation_id IN (SELECT relation_id FROM relation_evidence
                                WHERE stance = 'contradicts')
          AND r.invalidated_at IS NULL
          AND coalesce(r.valid_until, 'infinity') > CAST(:today AS timestamptz)
          AND (SELECT e.stance FROM relation_evidence e
               JOIN claims c ON c.claim_id = e.claim_id
               WHERE e.relation_id = r.relation_id
               ORDER BY c.asserted_at DESC, c.claim_id DESC
               LIMIT 1) = 'contradicts'
        """,
    ),
    (
        "compiled pages citing a document that mentions hub_entity",
        1,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM knowledge_artifacts a
            JOIN knowledge_artifact_evidence e ON e.artifact_id = a.artifact_id
            JOIN documents d ON d.doc_id = e.doc_id
            WHERE a.status = 'active' AND {_LIVE_DOCUMENT}
              AND EXISTS (SELECT 1 FROM mentions m
                          JOIN resolution_decisions rd ON rd.mention_id = m.mention_id
                          WHERE m.doc_id = d.doc_id
                            AND rd.entity_id = CAST(:hub_entity AS uuid)
                            AND rd.superseded_by IS NULL)
            LIMIT 1) x
        """,
    ),
    (
        "documents with e in their title or source URI",
        SMALL_PAGE_FLOOR,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM documents d
            WHERE {_LIVE_DOCUMENT}
              AND (d.title ILIKE '%e%' OR d.source_uri ILIKE '%e%')
            LIMIT {SMALL_PAGE_FLOOR}) x
        """,
    ),
    (
        "active entities with e in their name",
        SMALL_PAGE_FLOOR,
        f"""
        SELECT count(*) FROM (
            SELECT 1 FROM entities
            WHERE deployment_id = CAST(:deployment AS uuid) AND status = 'active'
              AND canonical_name ILIKE '%e%'
            LIMIT {SMALL_PAGE_FLOOR}) x
        """,
    ),
)
