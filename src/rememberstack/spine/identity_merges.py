"""Reversible entity merges (D21) and the indexed spelling gather (D164 §2.1).

A merge is a redirect: the absorbed entity keeps its id, becomes ``merged``
and points at the survivor through ``merged_into``. Before redirecting, the
merge records a snapshot of which mentions belonged to which entity, and an
append-only ``merge_events`` row. ``unmerge`` replays that snapshot, so every
merge can be undone exactly. D166's identity convergence job, human review
verdicts and tests all merge through :func:`apply_merge`.

The gather statement nominates spelling neighbours for identity convergence
(D166 §5): trigram similarity or a shared Daitch–Mokotoff phonetic code over
the alias indexes, resolved to current roots.
"""

from collections.abc import Iterable
from uuid import UUID
from uuid import uuid4

from sqlalchemy import bindparam
from sqlalchemy import JSON
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.model import MergeApplicationError
from rememberstack.model import UnmergeError
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.profile_refresher import ProfileRefresherPort
from rememberstack.spine.document_bindings import DOCUMENT_BINDING_GENERATION
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.profile_refresher import profile_refresh_targets


def lock_merge_entities(
    *,
    connection: Connection,
    deployment_id: UUID,
    survivor_id: UUID,
    absorbed_ids: Iterable[UUID],
) -> None:
    """Lock every entity row a merge of ``absorbed_ids`` into ``survivor_id`` updates.

    The survivor's live root and each absorbed entity, in one statement, in
    ascending id order, ``FOR NO KEY UPDATE`` (D166 §12). A caller that also
    locks review rows takes these first, as the identity job's verdict apply
    does; :func:`apply_merge` re-locks rows already held, which is harmless.
    """
    survivor_root = connection.execute(
        _SELECT_SURVIVOR_ROOT,
        {"deployment_id": deployment_id, "entity_id": survivor_id},
    ).scalar_one_or_none()
    connection.execute(
        LOCK_MERGE_ENTITIES,
        {
            "deployment_id": deployment_id,
            "entity_ids": [UUID(str(survivor_root or survivor_id)), *absorbed_ids],
        },
    )


def apply_merge(
    *,
    connection: Connection,
    deployment_id: UUID,
    survivor_id: UUID,
    absorbed_id: UUID,
    trigger_lemmas: list[str],
    evidence: dict[str, object],
    blast_radius: int,
    decided_by: str,
) -> UUID | None:
    """Perform one reversible merge on an open transaction (D21).

    Snapshot first, redirect (rowcount-guarded: an already-merged entity
    mints no duplicate event), then the append-only event. Shared by the
    identity convergence job and human review verdicts — one mechanism, one
    audit shape. Returns the merge id, or None if nothing was redirected.
    """
    connection.execute(
        LOCK_IDENTITY_EXCLUSIVE, {"key": f"{deployment_id}:identity-epoch"}
    )
    survivor_root = connection.execute(
        _SELECT_SURVIVOR_ROOT,
        {"deployment_id": deployment_id, "entity_id": survivor_id},
    ).scalar_one_or_none()
    if survivor_root is None:
        raise MergeApplicationError(
            f"merge survivor {survivor_id} has no valid terminal redirect"
        )
    survivor_id = UUID(str(survivor_root))
    absorbed = connection.execute(
        _SELECT_ENTITY_ROOT_AND_STATUS,
        {"deployment_id": deployment_id, "entity_id": absorbed_id},
    ).one_or_none()
    if absorbed is None:
        raise MergeApplicationError(f"merge target {absorbed_id} does not exist")
    absorbed_root, absorbed_status = absorbed
    if UUID(str(absorbed_root)) == survivor_id:
        return None
    if str(absorbed_status) != "active":
        raise MergeApplicationError(
            f"merge target {absorbed_id} is no longer active; re-evaluate the cluster"
        )
    # Both rows this merge updates, in ascending id order before either
    # update (D166 §12): a batch's verdict apply holds FOR SHARE on roots in
    # the same order, so the two can wait for each other but never in a cycle.
    connection.execute(
        LOCK_MERGE_ENTITIES,
        {"deployment_id": deployment_id, "entity_ids": [survivor_id, absorbed_id]},
    )
    snapshot = _membership_snapshot(
        connection=connection,
        deployment_id=deployment_id,
        entity_ids=(survivor_id, absorbed_id),
    )
    redirected = connection.execute(
        _REDIRECT_ABSORBED,
        {
            "deployment_id": deployment_id,
            "entity_id": absorbed_id,
            "survivor_id": survivor_id,
        },
    ).rowcount
    if redirected != 1:
        return None
    merge_id = uuid4()
    connection.execute(
        _INSERT_MERGE_EVENT,
        {
            "merge_id": merge_id,
            "deployment_id": deployment_id,
            "survivor_id": survivor_id,
            "absorbed_id": absorbed_id,
            "trigger_lemmas": trigger_lemmas,
            "evidence": evidence,
            "blast_radius": blast_radius,
            "snapshot": snapshot,
            "decided_by": decided_by,
        },
    )
    # The survivor's published profile no longer describes its closure. Clear
    # it in the merge transaction (fail-closed, as the refresher does before a
    # provider call): whatever happens to the refresh after commit, the job's
    # heal step (D166 §4.2 step 2) sees an unprofiled root and rebuilds it,
    # instead of reusing pre-merge verdicts against a stale profile hash.
    connection.execute(
        _CLEAR_SURVIVOR_PROFILE,
        {"deployment_id": deployment_id, "entity_id": survivor_id},
    )
    return merge_id


def unmerge(
    *,
    engine: Engine,
    profile_refresher: ProfileRefresherPort,
    deployment_id: UUID,
    merge_id: UUID,
    meter: CostMeterPort | None = None,
) -> UUID:
    """Reverse one merge by replaying its snapshot (D21).

    The absorbed entity becomes active again (redirect removed); a
    reversal event is appended and linked from the original — nothing is
    overwritten, the full history survives. Returns the reversal id.
    """
    with engine.begin() as connection:
        connection.execute(  # exclusive: wait out in-flight adjudications
            LOCK_IDENTITY_EXCLUSIVE, {"key": f"{deployment_id}:identity-epoch"}
        )
        event = (
            connection.execute(
                _SELECT_MERGE_LOCKED,
                {"deployment_id": deployment_id, "merge_id": merge_id},
            )
            .mappings()
            .one_or_none()
        )
        if event is None:
            raise UnmergeError(f"merge event {merge_id} does not exist")
        if event["reversed_by"] is not None:
            raise UnmergeError(f"merge event {merge_id} is already reversed")
        reversal_id = _reverse_event(
            connection=connection,
            deployment_id=deployment_id,
            event={**event, "merge_id": merge_id},
        )
        affected_entity_ids = profile_refresh_targets(
            connection=connection,
            deployment_id=deployment_id,
            entity_ids=(
                UUID(str(event["survivor_id"])),
                UUID(str(event["absorbed_id"])),
            ),
        )
    profile_refresher.refresh_many(
        deployment_id=deployment_id,
        entity_ids=affected_entity_ids,
        meter=meter,
        call_key=f"profile:unmerge:{merge_id}",
    )
    return reversal_id


def _reverse_event(
    *, connection: Connection, deployment_id: UUID, event: dict[str, object]
) -> UUID:
    """Reverse one live merge: restore, replay the snapshot, link.

    Snapshot replay: any mention that belonged to the absorbed entity
    pre-merge but whose live decision now points elsewhere gets a
    superseding decision restoring it — the membership picture returns to
    the snapshot, not just the redirect.
    """
    absorbed_id = event["absorbed_id"]
    connection.execute(
        _RESTORE_ABSORBED, {"deployment_id": deployment_id, "entity_id": absorbed_id}
    )
    snapshot = event["pre_merge_membership_snapshot"]
    mentions = (
        snapshot.get("mentions_by_entity", {}).get(str(absorbed_id), [])
        if isinstance(snapshot, dict)
        else []
    )
    for mention_id in mentions:
        _restore_mention_decision(
            connection=connection,
            deployment_id=deployment_id,
            mention_id=UUID(str(mention_id)),
            entity_id=UUID(str(absorbed_id)),
        )
    reversal_id = uuid4()
    connection.execute(
        _INSERT_MERGE_EVENT,
        {
            "merge_id": reversal_id,
            "deployment_id": deployment_id,
            "survivor_id": absorbed_id,
            "absorbed_id": event["survivor_id"],
            "trigger_lemmas": [],
            "evidence": {"unmerge_of": str(event["merge_id"])},
            "blast_radius": event["blast_radius"],
            "snapshot": snapshot,
            "decided_by": "human",
        },
    )
    marked = connection.execute(
        _MARK_REVERSED, {"merge_id": event["merge_id"], "reversal_id": reversal_id}
    ).rowcount
    if marked != 1:
        raise UnmergeError(f"merge event {event['merge_id']} was reversed concurrently")
    _flag_ripple(
        connection=connection,
        deployment_id=deployment_id,
        survivor_id=UUID(str(event["survivor_id"])),
        absorbed_id=UUID(str(absorbed_id)),
        reversal_id=reversal_id,
    )
    return reversal_id


def _flag_ripple(
    *,
    connection: Connection,
    deployment_id: UUID,
    survivor_id: UUID,
    absorbed_id: UUID,
    reversal_id: UUID,
) -> None:
    """The un-merge → supersession ripple (registries §11.3).

    A validity window closed ACROSS the split identities was adjudicated as
    one person's history and may now be wrong — never silently reopened,
    always flagged for review with the pair attached.
    """
    rows = connection.execute(
        _CROSS_IDENTITY_CLOSURES,
        {
            "deployment_id": deployment_id,
            "left_id": survivor_id,
            "right_id": absorbed_id,
        },
    ).all()  # both sides are FULL post-unmerge identity closures
    for relation_id, related_id in rows:
        connection.execute(
            _INSERT_RIPPLE_REVIEW,
            {
                "review_id": uuid4(),
                "deployment_id": deployment_id,
                "candidate": {
                    "reason": "unmerge_supersession_ripple",
                    "closed_relation_id": str(relation_id),
                    "superseding_relation_id": str(related_id),
                    "unmerge_event_id": str(reversal_id),
                },
                "blast_radius": 2,
                "confidence": 0.5,
                "expected_impact": 1.0,
            },
        )


def _restore_mention_decision(
    *, connection: Connection, deployment_id: UUID, mention_id: UUID, entity_id: UUID
) -> None:
    """Re-point one mention to its pre-merge entity, superseding (D17)."""
    live = (
        connection.execute(
            _LIVE_DECISION_FOR_MENTION,
            {"deployment_id": deployment_id, "mention_id": mention_id},
        )
        .mappings()
        .one_or_none()
    )
    if live is None or live["entity_id"] == entity_id:
        return
    restored_id = uuid4()
    canonical_surface = str(live["canonical_name_form"] or live["surface_form"])
    connection.execute(
        _INSERT_RESTORE_DECISION,
        {
            "decision_id": restored_id,
            "deployment_id": deployment_id,
            "mention_id": mention_id,
            "entity_id": entity_id,
            "resolver_version": str(live["resolver_version"]),
            "features": {
                "unmerge_replay": True,
                "document_t0": {
                    "contract": DOCUMENT_BINDING_GENERATION,
                    "doc_id": str(live["doc_id"]),
                    "canonical_lemma": normalized_lemma(surface=canonical_surface),
                },
            },
        },
    )
    connection.execute(
        _SUPERSEDE_DECISION,
        {"decision_id": live["decision_id"], "superseded_by": restored_id},
    )


def _membership_snapshot(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> dict[str, object]:
    """The before picture: which mentions belong to which entity (D21)."""
    rows = connection.execute(
        _SNAPSHOT_MEMBERSHIP,
        {"deployment_id": deployment_id, "entity_ids": list(entity_ids)},
    ).all()
    snapshot: dict[str, list[str]] = {str(e): [] for e in entity_ids}
    for entity_id, mention_id in rows:
        snapshot[str(entity_id)].append(str(mention_id))
    return {"mentions_by_entity": snapshot}


GATHER_NEIGHBORHOOD_MANY = text(
    """
    WITH RECURSIVE input_lemmas AS MATERIALIZED (
        SELECT DISTINCT lemma
        FROM unnest(CAST(:lemmas AS text[])) AS nominated(lemma)
        WHERE lemma IS NOT NULL
    ), matched AS MATERIALIZED (
        SELECT input_lemmas.lemma, aliases.entity_id,
               similarity(aliases.normalized_lemma, input_lemmas.lemma) AS similarity
        FROM input_lemmas
        JOIN aliases
          ON aliases.deployment_id = :deployment_id
         AND aliases.normalized_lemma % input_lemmas.lemma
         AND similarity(aliases.normalized_lemma, input_lemmas.lemma) >= 0.3
        UNION
        SELECT input_lemmas.lemma, aliases.entity_id,
               similarity(aliases.normalized_lemma, input_lemmas.lemma) AS similarity
        FROM input_lemmas
        JOIN aliases
          ON aliases.deployment_id = :deployment_id
         AND daitch_mokotoff(aliases.normalized_lemma)
             && daitch_mokotoff(input_lemmas.lemma)
    ), reached AS MATERIALIZED (
        SELECT matched.lemma, entities.entity_id, entities.status,
               entities.merged_into, max(matched.similarity) AS similarity
        FROM matched
        JOIN entities
          ON entities.deployment_id = :deployment_id
         AND entities.entity_id = matched.entity_id
        WHERE entities.status IN ('active', 'merged')
          -- Probe the primary key with the matched ids, never scan entities.
          AND entities.entity_id = ANY(ARRAY(SELECT entity_id FROM matched))
        GROUP BY matched.lemma, entities.entity_id, entities.status,
                 entities.merged_into
    ), up(lemma, origin_id, entity_id, status, merged_into, path) AS (
        SELECT reached.lemma, reached.entity_id, reached.entity_id, reached.status,
               reached.merged_into, ARRAY[reached.entity_id]
        FROM reached
        UNION ALL
        SELECT up.lemma, up.origin_id, parent.entity_id, parent.status,
               parent.merged_into, up.path || parent.entity_id
        FROM up
        JOIN entities parent
          ON parent.deployment_id = :deployment_id
         AND parent.entity_id = up.merged_into
        WHERE up.status = 'merged'
          AND NOT parent.entity_id = ANY(up.path)
    )
    SELECT reached.lemma, up.entity_id AS current_root,
           max(reached.similarity) AS similarity
    FROM reached
    JOIN up
      ON up.lemma = reached.lemma
     AND up.origin_id = reached.entity_id
     AND up.status = 'active'
    GROUP BY reached.lemma, up.entity_id
    """
)
"""Spelling neighbours of each input lemma as current roots with best similarity.

Trigram similarity ≥ 0.3 through ``ix_aliases_lemma_trgm`` (the ``%``
operator, which needs ``pg_trgm.similarity_threshold`` pinned to 0.3 in the
same transaction, as D166 nomination does), or a shared Daitch–Mokotoff code through ``ix_aliases_lemma_dm``.
A phonetic-only match still reports its trigram similarity, which may be
below 0.3; it ranks behind every spelling match.
"""

LOCK_IDENTITY_EXCLUSIVE = text(
    "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"
)


_SELECT_SURVIVOR_ROOT = text(
    """
    WITH RECURSIVE up(entity_id, status, merged_into, path) AS (
      SELECT entity.entity_id, entity.status, entity.merged_into,
             ARRAY[entity.entity_id]
      FROM entities entity
      WHERE entity.deployment_id = :deployment_id
        AND entity.entity_id = :entity_id
      UNION ALL
      SELECT parent.entity_id, parent.status, parent.merged_into,
             up.path || parent.entity_id
      FROM up
      JOIN entities parent
        ON parent.deployment_id = :deployment_id
       AND parent.entity_id = up.merged_into
      WHERE up.status = 'merged'
        AND NOT parent.entity_id = ANY(up.path)
    )
    SELECT entity_id FROM up WHERE status = 'active'
    """
)


_SELECT_ENTITY_ROOT_AND_STATUS = text(
    """
    WITH RECURSIVE up(entity_id, status, merged_into, origin_status, path) AS (
      SELECT entity.entity_id, entity.status, entity.merged_into,
             entity.status, ARRAY[entity.entity_id]
      FROM entities entity
      WHERE entity.deployment_id = :deployment_id
        AND entity.entity_id = :entity_id
      UNION ALL
      SELECT parent.entity_id, parent.status, parent.merged_into,
             up.origin_status, up.path || parent.entity_id
      FROM up
      JOIN entities parent
        ON parent.deployment_id = :deployment_id
       AND parent.entity_id = up.merged_into
      WHERE up.status = 'merged'
        AND NOT parent.entity_id = ANY(up.path)
    )
    SELECT entity_id, origin_status::text FROM up WHERE status = 'active'
    """
)


LOCK_MERGE_ENTITIES = text(
    """
    SELECT entity_id, status::text AS status, embedding_text_hash, created_at
    FROM entities
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
    ORDER BY entity_id
    FOR NO KEY UPDATE
    """
)
"""The rows a merge updates, locked in id order before either update.

A merge rewrites ``status`` and ``merged_into``, not a key column, so
``FOR NO KEY UPDATE`` leaves foreign-key inserts (``FOR KEY SHARE``)
unblocked while serializing with every other ``entities`` writer. The
identity job's merge transaction re-reads its two roots with it (D166 §8.2).
"""

BLAST_RADIUS_CTES = """
    blast_members AS MATERIALIZED (
      SELECT DISTINCT m.set_number, m.entity_id
      FROM unnest(CAST(:set_numbers AS bigint[]), CAST(:member_ids AS uuid[]))
           AS m(set_number, entity_id)
    ), blast_ids AS MATERIALIZED (
      SELECT DISTINCT entity_id FROM blast_members
    ), blast_adjacency AS (
      SELECT endpoint_id, count(*)::int AS degree
      FROM (
        SELECT subject_entity_id AS endpoint_id
        FROM rememberstack_graph_internal.relations_current
        WHERE deployment_id = :deployment_id
          AND subject_entity_id = ANY(ARRAY(SELECT entity_id FROM blast_ids))
        UNION ALL
        SELECT object_entity_id AS endpoint_id
        FROM rememberstack_graph_internal.relations_current
        WHERE deployment_id = :deployment_id
          AND object_entity_id = ANY(ARRAY(SELECT entity_id FROM blast_ids))
      ) AS endpoints
      GROUP BY endpoint_id
    ), blast_radius AS (
      SELECT blast_members.set_number,
             coalesce(
               sum(entity.mention_count + coalesce(blast_adjacency.degree, 0)), 0
             )::int AS radius
      FROM blast_members
      JOIN entities entity
        ON entity.deployment_id = :deployment_id
       AND entity.entity_id = blast_members.entity_id
      LEFT JOIN blast_adjacency
        ON blast_adjacency.endpoint_id = blast_members.entity_id
      GROUP BY blast_members.set_number
    )
"""
"""Common table expressions computing the D24 blast radius (mentions plus
current degree) of numbered entity sets, ending in ``blast_radius(set_number,
radius)``. Each set is summed over its distinct entities; a set none of whose
entities exist is absent (radius 0)."""

BLAST_RADIUS_MANY = text(
    "WITH " + BLAST_RADIUS_CTES + " SELECT set_number, radius FROM blast_radius"
)
"""The D24 blast radius of several numbered entity sets."""


_SNAPSHOT_MEMBERSHIP = text(
    """
    SELECT entity_id, mention_id FROM resolution_decisions
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(:entity_ids)
      AND superseded_by IS NULL
    ORDER BY decided_at
    """
)


_INSERT_MERGE_EVENT = text(
    """
    INSERT INTO merge_events (
        merge_id, deployment_id, survivor_id, absorbed_id, trigger_lemmas,
        evidence, blast_radius, pre_merge_membership_snapshot, decided_by
    ) VALUES (
        :merge_id, :deployment_id, :survivor_id, :absorbed_id, :trigger_lemmas,
        :evidence, :blast_radius, :snapshot, :decided_by
    )
    """
).bindparams(bindparam("evidence", type_=JSON), bindparam("snapshot", type_=JSON))


_CLEAR_SURVIVOR_PROFILE = text(
    """
    UPDATE entities
    SET profile_summary = NULL, embedding = NULL, embedding_model = NULL,
        embedding_input_policy_version = NULL, embedding_text_hash = NULL,
        updated_at = now()
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
      AND status = 'active'
    """
)

_REDIRECT_ABSORBED = text(
    """
    UPDATE entities
    SET status = 'merged', merged_into = :survivor_id, updated_at = now()
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
      AND status = 'active'
    """
)


_RESTORE_ABSORBED = text(
    """
    UPDATE entities
    SET status = 'active', merged_into = NULL, updated_at = now()
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
      AND status = 'merged'
    """
)


_MARK_REVERSED = text(
    "UPDATE merge_events SET reversed_by = :reversal_id WHERE merge_id = :merge_id"
)


_SELECT_MERGE_LOCKED = text(
    """
    SELECT survivor_id, absorbed_id, blast_radius,
           pre_merge_membership_snapshot, reversed_by
    FROM merge_events
    WHERE deployment_id = :deployment_id AND merge_id = :merge_id
    FOR UPDATE
    """
)


_LIVE_DECISION_FOR_MENTION = text(
    """
    SELECT decision.decision_id, decision.entity_id, decision.resolver_version,
           mention.doc_id, mention.canonical_name_form, mention.surface_form
    FROM resolution_decisions decision
    JOIN mentions mention
      ON mention.deployment_id = decision.deployment_id
     AND mention.mention_id = decision.mention_id
    WHERE decision.deployment_id = :deployment_id
      AND decision.mention_id = :mention_id
      AND decision.superseded_by IS NULL
    ORDER BY decision.decided_at DESC
    LIMIT 1
    """
)


_INSERT_RESTORE_DECISION = text(
    """
    INSERT INTO resolution_decisions (
        decision_id, deployment_id, mention_id, entity_id, method,
        confidence, is_new_entity, features, resolver_version, decided_by
    ) VALUES (
        :decision_id, :deployment_id, :mention_id, :entity_id, 'human',
        1.0, false, :features, :resolver_version, 'human'
    )
    """
).bindparams(bindparam("features", type_=JSON))


_SUPERSEDE_DECISION = text(
    """
    UPDATE resolution_decisions SET superseded_by = :superseded_by
    WHERE decision_id = :decision_id
    """
)


_CROSS_IDENTITY_CLOSURES = text(
    """
    WITH RECURSIVE left_side AS (
        SELECT CAST(:left_id AS uuid) AS entity_id
        UNION ALL
        SELECT m.entity_id FROM entities m
        JOIN left_side ON m.merged_into = left_side.entity_id
        WHERE m.status = 'merged' AND m.deployment_id = :deployment_id
    ),
    right_side AS (
        SELECT CAST(:right_id AS uuid) AS entity_id
        UNION ALL
        SELECT m.entity_id FROM entities m
        JOIN right_side ON m.merged_into = right_side.entity_id
        WHERE m.status = 'merged' AND m.deployment_id = :deployment_id
    )
    SELECT a.relation_id, a.related_relation_id
    FROM relation_adjudications a
    JOIN relations closed ON closed.relation_id = a.relation_id
    JOIN relations superseding ON superseding.relation_id = a.related_relation_id
    WHERE a.deployment_id = :deployment_id
      AND a.outcome IN ('supersede', 'update')
      AND a.superseded_by IS NULL
      AND ((closed.subject_entity_id IN (SELECT entity_id FROM left_side)
            AND superseding.subject_entity_id
                IN (SELECT entity_id FROM right_side))
        OR (closed.subject_entity_id IN (SELECT entity_id FROM right_side)
            AND superseding.subject_entity_id
                IN (SELECT entity_id FROM left_side)))
    """
)


_INSERT_RIPPLE_REVIEW = text(
    """
    INSERT INTO review_queue (
        review_id, deployment_id, item_kind, candidate, blast_radius,
        confidence, expected_impact
    ) VALUES (
        :review_id, :deployment_id, 'split_cluster', :candidate,
        :blast_radius, :confidence, :expected_impact
    )
    """
).bindparams(bindparam("candidate", type_=JSON))
