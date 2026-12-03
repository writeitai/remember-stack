"""Reversible entity merges (D21) and the indexed spelling gather (D164 §2.1).

A merge is a redirect: the absorbed entity keeps its id, becomes ``merged``
and points at the survivor through ``merged_into``. Before redirecting, the
merge records a snapshot of which mentions belonged to which entity, and an
append-only ``merge_events`` row. ``unmerge`` replays that snapshot, so every
merge can be undone exactly. D166's identity convergence job, explicit pair
decisions and tests all merge through :func:`apply_merge`; unmerge and a
one-root ``keep_apart`` reverse through :func:`reverse_merge_on`.

The gather statement nominates spelling neighbours for identity convergence
(D166 §5): trigram similarity or a shared Daitch–Mokotoff phonetic code over
the alias indexes, resolved to current roots.
"""

from dataclasses import dataclass
import logging
from uuid import UUID
from uuid import uuid4

from sqlalchemy import bindparam
from sqlalchemy import JSON
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping

from rememberstack.model import MergeApplicationError
from rememberstack.model import ProviderAccountingError
from rememberstack.model import UnmergeError
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.profile_refresher import ProfileRefresherPort
from rememberstack.spine.document_bindings import DOCUMENT_BINDING_GENERATION
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.identity_convergence import canonical_pair
from rememberstack.spine.identity_convergence import request_identity_checks_on
from rememberstack.spine.profile_refresher import profile_refresh_targets

_logger = logging.getLogger(__name__)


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
    principal_id: UUID | None = None,
) -> UUID | None:
    """Perform one reversible merge on an open transaction (D21).

    Snapshot first, redirect (rowcount-guarded: an already-merged entity
    mints no duplicate event), then the append-only event, whose
    ``merge_seq`` the column default draws under the identity epoch (D166
    §8.5.1). Shared by the identity convergence job and explicit pair
    decisions (``decided_by = human`` with the caller's ``principal_id``) —
    one mechanism, one audit shape. Returns the merge id, or None if nothing
    was redirected.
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
            "principal_id": principal_id,
        },
    )
    # The survivor's published profile no longer describes its closure. Clear
    # it in the merge transaction (fail-closed, as the refresher does before a
    # provider call): whatever happens to the refresh after commit, the job's
    # heal step (D166 §4.2 step 2) sees an unprofiled root and rebuilds it,
    # instead of reusing pre-merge verdicts against a stale profile hash. A
    # merged row keeps no profile (D166 §13), so the absorbed row's goes too.
    connection.execute(
        _CLEAR_PROFILES,
        {"deployment_id": deployment_id, "entity_ids": [survivor_id, absorbed_id]},
    )
    return merge_id


@dataclass(frozen=True)
class UnmergeResult:
    """What one reversal did (D166 §8.4).

    ``kept_supersessions`` counts the cross-identity closures recorded on the
    reversal event. The consolidation counts (``restored``, ``kept``,
    ``erased``, ``pending``) describe the reversed merge's own consolidation
    items; no merge has any before fact consolidation exists, so they are 0.
    """

    reversal_id: UUID
    already_reversed: bool
    snapshot_erased: bool
    kept_supersessions: int
    restored: int
    kept: int
    erased: int
    pending: int


def unmerge(
    *,
    engine: Engine,
    profile_refresher: ProfileRefresherPort,
    deployment_id: UUID,
    merge_id: UUID,
    principal_id: UUID | None,
    identity_interval_s: float,
    meter: CostMeterPort | None = None,
) -> UnmergeResult:
    """Reverse one merge event by replaying its snapshot (D21, D166 §8.4).

    Checks in order, writing nothing until the last passes: an unknown id or
    a reversal row's id is refused; an already reversed merge returns its
    existing reversal (``already_reversed``); an unreversed merge whose
    absorbed entity no longer redirects to its survivor, or whose survivor
    no longer ends in an active root, is refused. The reversal also writes
    the explicit ``(survivor, absorbed)`` cannot-link, so the job does not
    re-merge what the caller undid. After commit the affected roots are
    refreshed with the base refresher.
    """
    with engine.begin() as connection:
        connection.execute(  # exclusive: no merge or decision interleaves
            LOCK_IDENTITY_EXCLUSIVE, {"key": f"{deployment_id}:identity-epoch"}
        )
        event = lock_merge_event_on(
            connection=connection, deployment_id=deployment_id, merge_id=merge_id
        )
        if event is None:
            raise UnmergeError(f"merge event {merge_id} does not exist")
        if event["is_reversal"]:
            raise UnmergeError(
                f"merge event {merge_id} is a reversal, not a forward merge event"
            )
        if event["reversed_by"] is not None:
            return _existing_reversal(
                connection=connection, deployment_id=deployment_id, event=event
            )
        result, targets = reverse_merge_on(
            connection=connection,
            deployment_id=deployment_id,
            event=event,
            principal_id=principal_id,
            identity_interval_s=identity_interval_s,
            decision="unmerge",
        )
    refresh_after_identity_change(
        profile_refresher=profile_refresher,
        deployment_id=deployment_id,
        entity_ids=targets,
        meter=meter,
        call_key=f"profile:unmerge:{merge_id}",
    )
    return result


def lock_merge_event_on(
    *, connection: Connection, deployment_id: UUID, merge_id: UUID
) -> RowMapping | None:
    """Lock one merge event ``FOR UPDATE`` and report whether it is a reversal.

    A row is a reversal when another row's ``reversed_by`` names it (D166
    §8.4); ``evidence`` is never consulted, because forget may clear it.
    Callers hold the identity epoch exclusive (§12 lock order).
    """
    return (
        connection.execute(
            _SELECT_MERGE_LOCKED, {"deployment_id": deployment_id, "merge_id": merge_id}
        )
        .mappings()
        .one_or_none()
    )


def reverse_merge_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    event: RowMapping,
    principal_id: UUID | None,
    identity_interval_s: float,
    decision: str,
) -> tuple[UnmergeResult, tuple[UUID, ...]]:
    """Reverse one unreversed forward merge event on an open transaction.

    The caller holds the identity epoch exclusive and the event row ``FOR
    UPDATE``. Any merge shape is reversed by the same steps (newest, sibling,
    interior): the absorbed entity's subtree is detached, every other merge
    stays. ``decision`` is ``unmerge``, which also writes the explicit
    ``(survivor, absorbed)`` cannot-link, or ``keep_apart``, whose caller
    writes the named-ids link instead. Returns the result and the profile
    refresh targets for after commit.
    """
    merge_id = UUID(str(event["merge_id"]))
    survivor_id = UUID(str(event["survivor_id"]))
    absorbed_id = UUID(str(event["absorbed_id"]))
    absorbed = connection.execute(
        _SELECT_ENTITY_REDIRECT,
        {"deployment_id": deployment_id, "entity_id": absorbed_id},
    ).one_or_none()
    if absorbed is None or (str(absorbed[0]), absorbed[1]) != ("merged", survivor_id):
        raise UnmergeError(
            f"merge event {merge_id}: absorbed entity {absorbed_id} no longer"
            f" redirects to survivor {survivor_id}"
        )
    live_root = connection.execute(
        _SELECT_SURVIVOR_ROOT,
        {"deployment_id": deployment_id, "entity_id": survivor_id},
    ).scalar_one_or_none()
    if live_root is None:
        raise UnmergeError(
            f"merge event {merge_id}: survivor {survivor_id} does not end in an"
            " active root"
        )
    live_root = UUID(str(live_root))
    connection.execute(
        LOCK_MERGE_ENTITIES,
        {
            "deployment_id": deployment_id,
            "entity_ids": [survivor_id, absorbed_id, live_root],
        },
    )
    restored = connection.execute(
        _RESTORE_ABSORBED,
        {
            "deployment_id": deployment_id,
            "entity_id": absorbed_id,
            "survivor_id": survivor_id,
        },
    ).rowcount
    if restored != 1:
        raise UnmergeError(f"merge event {merge_id}: the absorbed entity moved")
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
            entity_id=absorbed_id,
        )
    # The two identities are now the detached subtree and the live root's
    # whole closure: closures streaming adjudication made across them are
    # kept as decided and recorded on the reversal (D166 §8.4).
    kept_supersessions = [
        {
            "closed_relation_id": str(closed_id),
            "superseding_relation_id": str(superseding_id),
        }
        for closed_id, superseding_id in connection.execute(
            _CROSS_IDENTITY_CLOSURES,
            {
                "deployment_id": deployment_id,
                "left_id": live_root,
                "right_id": absorbed_id,
            },
        )
    ]
    reversal_id = uuid4()
    connection.execute(
        _INSERT_MERGE_EVENT,
        {
            "merge_id": reversal_id,
            "deployment_id": deployment_id,
            "survivor_id": absorbed_id,
            "absorbed_id": survivor_id,
            "trigger_lemmas": [],
            "evidence": {
                "decision": decision,
                "unmerge_of": str(merge_id),
                "kept_supersessions": kept_supersessions,
            },
            "blast_radius": event["blast_radius"],
            "snapshot": snapshot,
            "decided_by": "human",
            "principal_id": principal_id,
        },
    )
    marked = connection.execute(
        _MARK_REVERSED, {"merge_id": merge_id, "reversal_id": reversal_id}
    ).rowcount
    if marked != 1:
        raise UnmergeError(f"merge event {merge_id} was reversed concurrently")
    if decision == "unmerge":
        upsert_explicit_cannot_link_on(
            connection=connection,
            deployment_id=deployment_id,
            entity_a=survivor_id,
            entity_b=absorbed_id,
            principal_id=principal_id,
            reason=f"explicit:unmerge:{merge_id}",
        )
    # Both roots' profiles no longer describe their closures; the restored
    # entity may still hold a stale member-local profile (D166 §13).
    connection.execute(
        _CLEAR_PROFILES,
        {"deployment_id": deployment_id, "entity_ids": [live_root, absorbed_id]},
    )
    request_identity_checks_on(
        connection=connection,
        deployment_id=deployment_id,
        entity_ids=(live_root, absorbed_id),
        interval_s=identity_interval_s,
    )
    targets = profile_refresh_targets(
        connection=connection,
        deployment_id=deployment_id,
        entity_ids=(live_root, survivor_id, absorbed_id),
    )
    return (
        UnmergeResult(
            reversal_id=reversal_id,
            already_reversed=False,
            snapshot_erased=snapshot == {},
            kept_supersessions=len(kept_supersessions),
            restored=0,
            kept=0,
            erased=0,
            pending=0,
        ),
        targets,
    )


def upsert_explicit_cannot_link_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    entity_a: UUID,
    entity_b: UUID,
    principal_id: UUID | None,
    reason: str,
) -> None:
    """Write an effective explicit cannot-link, unconditionally (D166 §8.4).

    An existing row of any basis becomes ``human``, effective, with the new
    principal and content-free reason; its retirement and automatic
    provenance are cleared. The newest explicit decision wins.
    """
    low, high = canonical_pair(entity_a, entity_b)
    connection.execute(
        _UPSERT_EXPLICIT_CANNOT_LINK,
        {
            "deployment_id": deployment_id,
            "low": low,
            "high": high,
            "principal_id": principal_id,
            "reason": reason,
        },
    )


def refresh_after_identity_change(
    *,
    profile_refresher: ProfileRefresherPort,
    deployment_id: UUID,
    entity_ids: tuple[UUID, ...],
    meter: CostMeterPort | None,
    call_key: str,
) -> None:
    """Refresh the affected profiles after an explicit change commits.

    A failure is logged: the affected roots are queued and unprofiled, so
    the identity job heals them (D166 §4.2 step 2). A
    ``ProviderAccountingError`` is raised, so a paid call whose usage is
    missing is never repeated by that heal (§7.3).
    """
    try:
        profile_refresher.refresh_many(
            deployment_id=deployment_id,
            entity_ids=entity_ids,
            meter=meter,
            call_key=call_key,
        )
    except ProviderAccountingError:  # error-contract: raised to the caller
        raise
    except Exception:  # noqa: BLE001 — the queued roots are healed by the job
        _logger.exception(
            "profile refresh after an explicit identity change failed",
            extra={"error_code": "identity_explicit_refresh_failed"},
        )


def _existing_reversal(
    *, connection: Connection, deployment_id: UUID, event: RowMapping
) -> UnmergeResult:
    """The result of a merge already reversed: its existing reversal row."""
    reversal_id = UUID(str(event["reversed_by"]))
    evidence = connection.execute(
        _SELECT_EVENT_EVIDENCE,
        {"deployment_id": deployment_id, "merge_id": reversal_id},
    ).scalar_one()
    kept = evidence.get("kept_supersessions") if isinstance(evidence, dict) else None
    return UnmergeResult(
        reversal_id=reversal_id,
        already_reversed=True,
        snapshot_erased=event["pre_merge_membership_snapshot"] == {},
        kept_supersessions=len(kept) if isinstance(kept, list) else 0,
        restored=0,
        kept=0,
        erased=0,
        pending=0,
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
        evidence, blast_radius, pre_merge_membership_snapshot, decided_by,
        principal_id
    ) VALUES (
        :merge_id, :deployment_id, :survivor_id, :absorbed_id, :trigger_lemmas,
        :evidence, :blast_radius, :snapshot, :decided_by, :principal_id
    )
    """
).bindparams(bindparam("evidence", type_=JSON), bindparam("snapshot", type_=JSON))


_CLEAR_PROFILES = text(
    """
    UPDATE entities
    SET profile_summary = NULL, embedding = NULL, embedding_model = NULL,
        embedding_input_policy_version = NULL, embedding_text_hash = NULL,
        updated_at = now()
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(CAST(:entity_ids AS uuid[]))
      AND num_nonnulls(
        profile_summary, embedding, embedding_model,
        embedding_input_policy_version, embedding_text_hash
      ) > 0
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
      AND status = 'merged' AND merged_into = :survivor_id
    """
)


_SELECT_ENTITY_REDIRECT = text(
    """
    SELECT status::text, merged_into FROM entities
    WHERE deployment_id = :deployment_id AND entity_id = :entity_id
    """
)


_MARK_REVERSED = text(
    """
    UPDATE merge_events SET reversed_by = :reversal_id
    WHERE merge_id = :merge_id AND reversed_by IS NULL
    """
)


_SELECT_MERGE_LOCKED = text(
    """
    SELECT event.merge_id, event.survivor_id, event.absorbed_id,
           event.blast_radius, event.pre_merge_membership_snapshot,
           event.reversed_by,
           EXISTS (
             SELECT 1 FROM merge_events forward
             WHERE forward.reversed_by = event.merge_id
               AND forward.deployment_id = event.deployment_id
           ) AS is_reversal
    FROM merge_events event
    WHERE event.deployment_id = :deployment_id AND event.merge_id = :merge_id
    FOR UPDATE OF event
    """
)
"""One merge event, locked, with whether it is a reversal (D166 §8.4).

A reversal is a row another row's ``reversed_by`` names, probed through
``ix_merge_events_reversed_by``; forget never clears ``reversed_by``.
"""


_SELECT_EVENT_EVIDENCE = text(
    """
    SELECT evidence FROM merge_events
    WHERE deployment_id = :deployment_id AND merge_id = :merge_id
    """
)


_UPSERT_EXPLICIT_CANNOT_LINK = text(
    """
    INSERT INTO resolution_exclusions (
        deployment_id, entity_id_low, entity_id_high, reason, created_by,
        basis, principal_id, is_effective
    ) VALUES (
        :deployment_id, :low, :high, :reason, 'human', 'human',
        :principal_id, true
    )
    ON CONFLICT (deployment_id, entity_id_low, entity_id_high) DO UPDATE SET
        reason = EXCLUDED.reason,
        created_by = 'human',
        basis = 'human',
        principal_id = EXCLUDED.principal_id,
        is_effective = true,
        retired_at = NULL,
        retired_by_decision_id = NULL,
        source_decision_id = NULL,
        source_resolver_version = NULL
    """
)
"""The unconditional explicit cannot-link upsert (D166 §8.4)."""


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
    SELECT DISTINCT a.relation_id, a.related_relation_id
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
    ORDER BY a.relation_id, a.related_relation_id
    """
)
