"""Resolve the fixture's roles and prove each one, and every floor, in the views."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from benchmarks.read_growth.plan import FLOOR
from benchmarks.read_growth.plan import HEAVIEST_CLAIMS
from benchmarks.read_growth.plan import ROLE_PREDICATE
from benchmarks.read_growth.plan import synthetic_id
from benchmarks.read_growth.plan import TODAY
from benchmarks.read_growth.plan import TYPICAL_CLAIMS

RoleValue = str | list[str]

VISIBLE_VIEWS = (
    "documents_live",
    "document_versions_visible",
    "sections_live",
    "chunks_live",
    "claims_live",
    "claims_visible_history",
    "mentions_live",
    "entities_current",
    "entity_aliases_current",
    "entity_document_mentions",
    "facts_current",
    "facts_visible_history",
    "tags_current",
    "document_tags_live",
    "testimony_currency_events_visible",
)
"""The memory_v1 views every fixture must return rows from."""


class FixtureCheckError(RuntimeError):
    """A generated fixture breaks a §8.2 shape, floor or role."""


def resolve_roles(
    *, connection: Connection, deployment_id: UUID
) -> dict[str, RoleValue]:
    """Each §8.2 role's one value, as the harness binds it."""
    hub = synthetic_id(kind="entity", key="hub")
    typical_survivors = connection.execute(
        text("SELECT es FROM rg_doc WHERE n = 2")
    ).scalar_one()
    relation_id, predicate = connection.execute(
        text(
            """
            SELECT relation_id, predicate FROM relations
            WHERE deployment_id = :d
              AND (subject_entity_id = :hub OR object_entity_id = :hub)
            ORDER BY ingested_at DESC, relation_id DESC
            LIMIT 1
            """
        ),
        {"d": deployment_id, "hub": hub},
    ).one()
    return {
        "deployment": str(deployment_id),
        "heaviest_document": str(synthetic_id(kind="doc", key="1")),
        "typical_document": str(synthetic_id(kind="doc", key="2")),
        "hub_entity": str(hub),
        "typical_entity": str(
            synthetic_id(kind="entity", key=f"2.{typical_survivors - 1}")
        ),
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
        "today": TODAY.isoformat().replace("+00:00", "Z"),
    }


def validate_roles(
    *, connection: Connection, roles: dict[str, RoleValue], size: int
) -> None:
    """Prove every role resolves through the views and has its declared shape."""
    params: dict[str, object] = {
        key: value for key, value in roles.items() if isinstance(value, str)
    }
    params["tag_ids"] = roles["tags"]
    params["size"] = size
    for name, sql in _ROLE_CHECKS:
        if not connection.execute(text(sql), params).scalar_one():
            raise FixtureCheckError(f"role {name} does not have its §8.2 shape")


def validate_floors(*, connection: Connection, roles: dict[str, RoleValue]) -> None:
    """Every next-page value has at least ``FLOOR`` qualifying rows."""
    params: dict[str, object] = {
        "hub": roles["hub_entity"],
        "predicate": roles["predicate"],
        "tag_ids": roles["tags"],
        "heaviest": roles["heaviest_document"],
    }
    for name, sql in _FLOOR_COUNTS:
        count = connection.execute(text(sql), params).scalar_one()
        if count < FLOOR:
            raise FixtureCheckError(f"floor {name}: {count} rows, need {FLOOR}")


def validate_views(*, connection: Connection, roles: dict[str, RoleValue]) -> None:
    """Every memory_v1 view the reads use returns synthetic rows.

    The aggregate ``entity_document_mentions`` is probed for the typical
    document, as reads filter it; unfiltered it folds every mention.
    """
    for view in VISIBLE_VIEWS:
        where = (
            "WHERE doc_id = CAST(:doc AS uuid)"
            if view == "entity_document_mentions"
            else ""
        )
        if not connection.execute(
            text(f"SELECT EXISTS (SELECT 1 FROM memory_v1.{view} {where})"),
            {"doc": roles["typical_document"]},
        ).scalar_one():
            raise FixtureCheckError(f"memory_v1.{view} returns no rows")


_ROLE_CHECKS = (
    (
        "deployment",
        "SELECT EXISTS (SELECT 1 FROM deployments "
        "WHERE deployment_id = CAST(:deployment AS uuid))",
    ),
    (
        "heaviest_document",
        f"""
        SELECT (SELECT count(*) FROM memory_v1.claims_live
                WHERE doc_id = CAST(:heaviest_document AS uuid)) = {HEAVIEST_CLAIMS}
           AND (SELECT max(claims) FROM (
                    SELECT count(*) AS claims FROM memory_v1.claims_live
                    WHERE doc_id <> CAST(:heaviest_document AS uuid)
                    GROUP BY doc_id) other) < {HEAVIEST_CLAIMS}
           AND EXISTS (SELECT 1 FROM memory_v1.documents_live
                       WHERE doc_id = CAST(:heaviest_document AS uuid)
                         AND archived_at IS NULL)
        """,
    ),
    (
        "typical_document",
        f"""
        SELECT (SELECT count(*) FROM memory_v1.claims_live
                WHERE doc_id = CAST(:typical_document AS uuid)) = {TYPICAL_CLAIMS}
           AND EXISTS (SELECT 1 FROM memory_v1.documents_live
                       WHERE doc_id = CAST(:typical_document AS uuid)
                         AND archived_at IS NULL)
        """,
    ),
    (
        "hub_entity",
        """
        SELECT coalesce((SELECT live_document_count * 4 >= :size
                         FROM memory_v1.entities_current
                         WHERE entity_id = CAST(:hub_entity AS uuid)), false)
        """,
    ),
    (
        "typical_entity",
        """
        SELECT coalesce((SELECT live_document_count = 1
                         FROM memory_v1.entities_current
                         WHERE entity_id = CAST(:typical_entity AS uuid)), false)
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
        SELECT EXISTS (SELECT 1 FROM memory_v1.facts_current
                       WHERE fact_id = CAST(:hub_observation AS uuid)
                         AND fact_kind = 'observation'
                         AND subject_entity_id = CAST(:hub_entity AS uuid)
                         AND evidence_count * 100 >= :size)
        """,
    ),
    (
        "relation",
        """
        SELECT EXISTS (SELECT 1 FROM memory_v1.facts_current
                       WHERE fact_id = CAST(:relation AS uuid)
                         AND fact_kind = 'relation'
                         AND predicate = :predicate
                         AND CAST(:hub_entity AS uuid)
                             IN (subject_entity_id, object_entity_id))
        """,
    ),
    (
        "predicate",
        f"""
        SELECT :predicate = '{ROLE_PREDICATE}'
           AND (SELECT count(*) FROM predicates) >= 100
        """,
    ),
    (
        "tags",
        """
        SELECT (SELECT count(*) FROM memory_v1.tags_current
                WHERE tag_id = ANY(CAST(:tag_ids AS uuid[]))) = 2
           AND (SELECT count(*) FROM memory_v1.tags_current) > 50
        """,
    ),
    (
        "claim",
        """
        SELECT EXISTS (SELECT 1 FROM memory_v1.claims_live
                       WHERE claim_id = CAST(:claim AS uuid)
                         AND doc_id = CAST(:heaviest_document AS uuid)
                         AND chunk_id = CAST(:chunk AS uuid)
                         AND char_start = (SELECT min(char_start)
                                           FROM memory_v1.claims_live
                                           WHERE doc_id = CAST(:heaviest_document
                                                               AS uuid)))
        """,
    ),
    (
        "chunk",
        """
        SELECT EXISTS (SELECT 1 FROM memory_v1.chunks_live
                       WHERE chunk_id = CAST(:chunk AS uuid)
                         AND doc_id = CAST(:heaviest_document AS uuid))
        """,
    ),
    (
        "today",
        """
        SELECT CAST(:today AS timestamptz) > greatest(
            (SELECT max(ingested_at) FROM document_versions),
            (SELECT max(archived_at) FROM documents),
            (SELECT max(updated_at) FROM relations),
            (SELECT max(updated_at) FROM observations),
            (SELECT max(updated_at) FROM entities),
            (SELECT max(occurred_at) FROM testimony_currency_events))
        """,
    ),
)

_FLOOR_COUNTS = (
    (
        "archived documents",
        "SELECT count(*) FROM memory_v1.documents_live WHERE archived_at IS NOT NULL",
    ),
    (
        "documents carrying both role tags",
        """
        SELECT count(*) FROM memory_v1.documents_live d
        WHERE d.archived_at IS NULL
          AND (SELECT count(*) FROM memory_v1.document_tags_live t
               WHERE t.doc_id = d.doc_id
                 AND t.tag_id = ANY(CAST(:tag_ids AS uuid[]))) = 2
        """,
    ),
    (
        "relations of the role predicate",
        """
        SELECT count(*) FROM memory_v1.facts_visible_history
        WHERE fact_kind = 'relation' AND predicate = :predicate
          AND invalidated_at IS NULL
        """,
    ),
    (
        "relations of hub_entity",
        """
        SELECT count(*) FROM memory_v1.facts_visible_history
        WHERE fact_kind = 'relation' AND invalidated_at IS NULL
          AND CAST(:hub AS uuid) IN (subject_entity_id, object_entity_id)
        """,
    ),
    (
        "claims of heaviest_document",
        """
        SELECT count(*) FROM memory_v1.claims_live
        WHERE doc_id = CAST(:heaviest AS uuid)
        """,
    ),
)
