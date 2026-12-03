"""Explicit pair decisions: merge or keep apart, by a principal (D166 §8.4).

An explicit decision is recorded through the engine's API rather than by the
identity convergence job, under the stored label ``human`` ("an explicit
decision recorded by a principal"), with the caller's ``principal_id`` when
attribution is trusted. The newest explicit decision wins; automatic
decisions never overwrite one. Explicit cannot-links are never retired: inside
one closure no cannot-link is consulted, so an explicit merge overrides an
explicit keep-apart between its closures without touching it, and once
explicit reversals separate the two entities again it binds again.

Every decision runs in one transaction under the identity epoch exclusive and
takes its row locks in the §12 order: the epoch, the ``merge_events`` row a
one-root ``keep_apart`` reverses, every entity row it updates or links in one
ascending pass, then exclusion rows in key order. Affected profiles are
refreshed with the base refresher after commit.
"""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.model import IngestPrincipal
from rememberstack.model import PairDecisionError
from rememberstack.model import UnmergeError
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.ports.profile_refresher import ProfileRefresherPort
from rememberstack.spine.document_catalog import upsert_principal_on
from rememberstack.spine.identity_convergence import request_identity_checks_on
from rememberstack.spine.identity_merges import apply_merge
from rememberstack.spine.identity_merges import BLAST_RADIUS_MANY
from rememberstack.spine.identity_merges import LOCK_IDENTITY_EXCLUSIVE
from rememberstack.spine.identity_merges import LOCK_MERGE_ENTITIES
from rememberstack.spine.identity_merges import lock_merge_event_on
from rememberstack.spine.identity_merges import refresh_after_identity_change
from rememberstack.spine.identity_merges import reverse_merge_on
from rememberstack.spine.identity_merges import UnmergeResult
from rememberstack.spine.identity_merges import upsert_explicit_cannot_link_on
from rememberstack.spine.profile_refresher import profile_refresh_targets

PairDecision = Literal["merge", "keep_apart"]

KEEP_APART_REASON = "explicit:keep_apart"
"""The fixed, content-free reason of a ``keep_apart`` cannot-link (§8.4)."""


@dataclass(frozen=True)
class PairDecisionResult:
    """What one explicit pair decision left in place.

    ``roots`` are the current roots of the two named ids after the decision
    (one root after a merge). ``merge_id`` is the merge event an explicit
    merge wrote, None when the two ids were already one root. ``reversal``
    is the reversal a one-root ``keep_apart`` performed.
    """

    decision: PairDecision
    roots: tuple[UUID, ...]
    merge_id: UUID | None
    reversal: UnmergeResult | None


def record_principal(
    *, engine: Engine, deployment_id: UUID, principal: IngestPrincipal
) -> UUID:
    """Upsert the caller's principal in its own short transaction (§8.4).

    It commits before the decision's transaction takes the identity epoch,
    so its row lock is never held with any identity lock; the decision then
    carries only the returned ``principal_id``.
    """
    with engine.begin() as connection:
        return upsert_principal_on(
            connection=connection, deployment_id=deployment_id, principal=principal
        )


def decide_pair(
    *,
    engine: Engine,
    profile_refresher: ProfileRefresherPort,
    deployment_id: UUID,
    entity_a: UUID,
    entity_b: UUID,
    decision: PairDecision,
    principal_id: UUID | None,
    identity_interval_s: float,
    meter: CostMeterPort | None = None,
) -> PairDecisionResult:
    """Record one explicit pair decision (D166 §8.4); idempotent in effect.

    Refuses, writing nothing, identical ids, ids unknown in the deployment,
    retired ids and ids whose redirect chain does not end in an active root.
    ``keep_apart`` on two roots writes the explicit cannot-link between the
    two named ids; on one root it reverses the separating merge and writes
    only that link. ``merge`` merges the two roots into the older one,
    retiring the effective automatic cannot-links between their closures.
    """
    if decision not in ("merge", "keep_apart"):
        raise PairDecisionError(f"unknown pair decision {decision!r}")
    if entity_a == entity_b:
        raise PairDecisionError("a pair decision needs two different entities")
    with engine.begin() as connection:
        connection.execute(
            LOCK_IDENTITY_EXCLUSIVE, {"key": f"{deployment_id}:identity-epoch"}
        )
        chain_a = _redirect_chain(
            connection=connection, deployment_id=deployment_id, entity_id=entity_a
        )
        chain_b = _redirect_chain(
            connection=connection, deployment_id=deployment_id, entity_id=entity_b
        )
        if decision == "merge":
            result, targets = _merge(
                connection=connection,
                deployment_id=deployment_id,
                entity_a=entity_a,
                entity_b=entity_b,
                root_a=chain_a[-1],
                root_b=chain_b[-1],
                principal_id=principal_id,
                identity_interval_s=identity_interval_s,
            )
        elif chain_a[-1] != chain_b[-1]:
            result, targets = _keep_apart_roots(
                connection=connection,
                deployment_id=deployment_id,
                entity_a=entity_a,
                entity_b=entity_b,
                root_a=chain_a[-1],
                root_b=chain_b[-1],
                principal_id=principal_id,
                identity_interval_s=identity_interval_s,
            )
        else:
            result, targets = _keep_apart_one_root(
                connection=connection,
                deployment_id=deployment_id,
                chain_a=chain_a,
                chain_b=chain_b,
                principal_id=principal_id,
                identity_interval_s=identity_interval_s,
            )
    if targets:
        refresh_after_identity_change(
            profile_refresher=profile_refresher,
            deployment_id=deployment_id,
            entity_ids=targets,
            meter=meter,
            call_key=f"profile:pair_decision:{decision}:{entity_a}:{entity_b}",
        )
    return result


def _redirect_chain(
    *, connection: Connection, deployment_id: UUID, entity_id: UUID
) -> tuple[UUID, ...]:
    """The id's redirect chain up to its active root, or a refusal."""
    rows = connection.execute(
        _SELECT_REDIRECT_CHAIN, {"deployment_id": deployment_id, "entity_id": entity_id}
    ).all()
    if not rows:
        raise PairDecisionError(f"entity {entity_id} does not exist")
    if str(rows[0][1]) == "retired":
        raise PairDecisionError(f"entity {entity_id} is retired")
    if str(rows[-1][1]) != "active":
        raise PairDecisionError(
            f"entity {entity_id} does not redirect to an active root"
        )
    return tuple(UUID(str(row[0])) for row in rows)


def _merge(
    *,
    connection: Connection,
    deployment_id: UUID,
    entity_a: UUID,
    entity_b: UUID,
    root_a: UUID,
    root_b: UUID,
    principal_id: UUID | None,
    identity_interval_s: float,
) -> tuple[PairDecisionResult, tuple[UUID, ...]]:
    """Merge the two roots into the older one, regardless of guards and verdicts."""
    if root_a == root_b:
        return PairDecisionResult(
            decision="merge", roots=(root_a,), merge_id=None, reversal=None
        ), ()
    created = {
        UUID(str(row["entity_id"])): row["created_at"]
        for row in connection.execute(
            LOCK_MERGE_ENTITIES,
            {
                "deployment_id": deployment_id,
                "entity_ids": [entity_a, entity_b, root_a, root_b],
            },
        ).mappings()
    }
    survivor = min((root_a, root_b), key=lambda root: (created[root], root.int))
    absorbed = root_b if survivor == root_a else root_a
    survivor_members = _closure_members(
        connection=connection, deployment_id=deployment_id, root_id=survivor
    )
    absorbed_members = _closure_members(
        connection=connection, deployment_id=deployment_id, root_id=absorbed
    )
    all_members = [*survivor_members, *absorbed_members]
    blast_radius = connection.execute(
        BLAST_RADIUS_MANY,
        {
            "deployment_id": deployment_id,
            "set_numbers": [0] * len(all_members),
            "member_ids": all_members,
        },
    ).one_or_none()
    merge_id = apply_merge(
        connection=connection,
        deployment_id=deployment_id,
        survivor_id=survivor,
        absorbed_id=absorbed,
        trigger_lemmas=[],
        evidence={
            "decision": "merge",
            "entity_a": str(entity_a),
            "entity_b": str(entity_b),
        },
        blast_radius=int(blast_radius[1]) if blast_radius is not None else 0,
        decided_by="human",
        principal_id=principal_id,
    )
    if merge_id is None:
        raise PairDecisionError(f"entity {absorbed} could not be merged")
    connection.execute(
        _RETIRE_AUTOMATIC_LINKS,
        {
            "deployment_id": deployment_id,
            "left_ids": survivor_members,
            "right_ids": absorbed_members,
            "merge_id": merge_id,
        },
    )
    request_identity_checks_on(
        connection=connection,
        deployment_id=deployment_id,
        entity_ids=(survivor,),
        interval_s=identity_interval_s,
    )
    targets = profile_refresh_targets(
        connection=connection,
        deployment_id=deployment_id,
        entity_ids=(survivor, absorbed),
    )
    return PairDecisionResult(
        decision="merge", roots=(survivor,), merge_id=merge_id, reversal=None
    ), targets


def _keep_apart_roots(
    *,
    connection: Connection,
    deployment_id: UUID,
    entity_a: UUID,
    entity_b: UUID,
    root_a: UUID,
    root_b: UUID,
    principal_id: UUID | None,
    identity_interval_s: float,
) -> tuple[PairDecisionResult, tuple[UUID, ...]]:
    """Link the two named ids (not their roots); queue both roots."""
    connection.execute(
        LOCK_MERGE_ENTITIES,
        {
            "deployment_id": deployment_id,
            "entity_ids": [entity_a, entity_b, root_a, root_b],
        },
    )
    upsert_explicit_cannot_link_on(
        connection=connection,
        deployment_id=deployment_id,
        entity_a=entity_a,
        entity_b=entity_b,
        principal_id=principal_id,
        reason=KEEP_APART_REASON,
    )
    request_identity_checks_on(
        connection=connection,
        deployment_id=deployment_id,
        entity_ids=(root_a, root_b),
        interval_s=identity_interval_s,
    )
    return PairDecisionResult(
        decision="keep_apart", roots=(root_a, root_b), merge_id=None, reversal=None
    ), ()


def _keep_apart_one_root(
    *,
    connection: Connection,
    deployment_id: UUID,
    chain_a: tuple[UUID, ...],
    chain_b: tuple[UUID, ...],
    principal_id: UUID | None,
    identity_interval_s: float,
) -> tuple[PairDecisionResult, tuple[UUID, ...]]:
    """Reverse the separating merge and link the two named ids only.

    Every merge edge on the redirect-tree path between the two ids is a
    candidate: reversing any one separates them. An automatic edge goes
    before an explicit one, then the newest in merge order (``merge_seq``,
    legacy rows first by ``(decided_at, merge_id)``). A path edge with no
    forward merge event is refused, naming the edge.
    """
    entity_a, entity_b, root = chain_a[0], chain_b[0], chain_a[-1]
    ancestors_b = frozenset(chain_b)
    common = next(entity for entity in chain_a if entity in ancestors_b)
    edges = [
        (chain[index], chain[index + 1])
        for chain in (chain_a, chain_b)
        for index in range(chain.index(common))
    ]
    candidates = connection.execute(
        _SELECT_EDGE_EVENTS,
        {
            "deployment_id": deployment_id,
            "children": [child for child, _ in edges],
            "parents": [parent for _, parent in edges],
        },
    ).mappings()
    events = []
    for row in candidates:
        if row["merge_id"] is None:
            raise PairDecisionError(
                f"merge edge {row['child']} -> {row['parent']} has no merge event"
            )
        events.append(row)
    chosen = max(
        events,
        key=lambda row: (
            row["decided_by"] == "auto",
            row["merge_seq"] is not None,
            row["merge_seq"] or 0,
            row["decided_at"],
            UUID(str(row["merge_id"])).int,
        ),
    )
    event = lock_merge_event_on(
        connection=connection,
        deployment_id=deployment_id,
        merge_id=UUID(str(chosen["merge_id"])),
    )
    if event is None or event["is_reversal"] or event["reversed_by"] is not None:
        raise PairDecisionError(f"merge event {chosen['merge_id']} changed")
    connection.execute(
        LOCK_MERGE_ENTITIES,
        {
            "deployment_id": deployment_id,
            "entity_ids": [
                entity_a,
                entity_b,
                root,
                UUID(str(event["survivor_id"])),
                UUID(str(event["absorbed_id"])),
            ],
        },
    )
    try:
        reversal, targets = reverse_merge_on(
            connection=connection,
            deployment_id=deployment_id,
            event=event,
            principal_id=principal_id,
            identity_interval_s=identity_interval_s,
            decision="keep_apart",
        )
    except UnmergeError as error:
        raise PairDecisionError(str(error)) from error
    upsert_explicit_cannot_link_on(
        connection=connection,
        deployment_id=deployment_id,
        entity_a=entity_a,
        entity_b=entity_b,
        principal_id=principal_id,
        reason=KEEP_APART_REASON,
    )
    roots = tuple(
        _redirect_chain(
            connection=connection, deployment_id=deployment_id, entity_id=entity
        )[-1]
        for entity in (entity_a, entity_b)
    )
    return PairDecisionResult(
        decision="keep_apart", roots=roots, merge_id=None, reversal=reversal
    ), targets


def _closure_members(
    *, connection: Connection, deployment_id: UUID, root_id: UUID
) -> list[UUID]:
    """The root and every entity that redirects into it."""
    return [
        UUID(str(value))
        for value in connection.execute(
            _SELECT_CLOSURE_MEMBERS,
            {"deployment_id": deployment_id, "root_id": root_id},
        ).scalars()
    ]


_SELECT_REDIRECT_CHAIN = text(
    """
    WITH RECURSIVE up(depth, entity_id, status, merged_into, path) AS (
      SELECT 0, entity.entity_id, entity.status, entity.merged_into,
             ARRAY[entity.entity_id]
      FROM entities entity
      WHERE entity.deployment_id = :deployment_id
        AND entity.entity_id = :entity_id
      UNION ALL
      SELECT up.depth + 1, parent.entity_id, parent.status, parent.merged_into,
             up.path || parent.entity_id
      FROM up
      JOIN entities parent
        ON parent.deployment_id = :deployment_id
       AND parent.entity_id = up.merged_into
      WHERE up.status = 'merged'
        AND NOT parent.entity_id = ANY(up.path)
    )
    SELECT entity_id, status::text FROM up ORDER BY depth
    """
)
"""The id, then each entity its redirects lead to, ending at its root."""

_SELECT_CLOSURE_MEMBERS = text(
    """
    WITH RECURSIVE members(entity_id, path) AS (
      SELECT CAST(:root_id AS uuid), ARRAY[CAST(:root_id AS uuid)]
      UNION ALL
      SELECT child.entity_id, members.path || child.entity_id
      FROM members
      JOIN entities child
        ON child.deployment_id = :deployment_id
       AND child.merged_into = members.entity_id
       AND child.status = 'merged'
      WHERE NOT child.entity_id = ANY(members.path)
    )
    SELECT entity_id FROM members ORDER BY entity_id
    """
)

_SELECT_EDGE_EVENTS = text(
    """
    SELECT edge.child, edge.parent, event.merge_id, event.decided_by,
           event.merge_seq, event.decided_at
    FROM unnest(CAST(:children AS uuid[]), CAST(:parents AS uuid[]))
         AS edge(child, parent)
    LEFT JOIN LATERAL (
      SELECT forward.merge_id, forward.decided_by::text AS decided_by,
             forward.merge_seq, forward.decided_at
      FROM merge_events forward
      WHERE forward.deployment_id = :deployment_id
        AND forward.survivor_id = edge.parent
        AND forward.absorbed_id = edge.child
        AND forward.reversed_by IS NULL
        AND NOT EXISTS (
          SELECT 1 FROM merge_events later
          WHERE later.reversed_by = forward.merge_id
            AND later.deployment_id = forward.deployment_id
        )
      ORDER BY forward.merge_seq DESC NULLS LAST, forward.decided_at DESC,
               forward.merge_id DESC
      LIMIT 1
    ) event ON true
    """
)
"""Each path edge's newest unreversed forward merge event, or NULL (§8.4).

A forward merge event is a row no other row's ``reversed_by`` names; merge
order is ``(merge_seq IS NOT NULL, merge_seq, decided_at, merge_id)``.
"""

_RETIRE_AUTOMATIC_LINKS = text(
    """
    WITH locked AS (
      SELECT x.entity_id_low, x.entity_id_high
      FROM resolution_exclusions x
      WHERE x.deployment_id = :deployment_id
        AND x.is_effective
        AND x.basis IN ('supported_different', 'pair_different')
        AND ((x.entity_id_low = ANY(CAST(:left_ids AS uuid[]))
              AND x.entity_id_high = ANY(CAST(:right_ids AS uuid[])))
          OR (x.entity_id_low = ANY(CAST(:right_ids AS uuid[]))
              AND x.entity_id_high = ANY(CAST(:left_ids AS uuid[]))))
      ORDER BY x.entity_id_low, x.entity_id_high
      FOR UPDATE OF x
    )
    UPDATE resolution_exclusions x
    SET is_effective = false, retired_at = now(),
        retired_by_decision_id = :merge_id
    FROM locked
    WHERE x.deployment_id = :deployment_id
      AND x.entity_id_low = locked.entity_id_low
      AND x.entity_id_high = locked.entity_id_high
    """
)
"""Retire the effective automatic cannot-links between two closures (§8.4).

Explicit rows are never retired, and rows already retired or legacy are not
touched. The rows are locked in pair order in a locking CTE, the order
every other writer of these rows takes them (§12).
"""
