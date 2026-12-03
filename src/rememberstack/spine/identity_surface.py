"""The identity agent surface: list merges, unmerge, decide a pair (D166 §10.1).

Three operations reach reversibility and explicit decisions without spine
code: the newest-first list of forward merge events, :func:`unmerge` of one
merge event and :func:`decide_pair`. Every refusal keeps the spine's stable
code. Answers carry ids, canonical names, probabilities and timestamps only:
no source text and no caller identity. A merge event's ``evidence`` is never
returned whole, because merges older than D166 may hold free text; only a
well-formed ``p_same`` and guard are read from it.
"""

from __future__ import annotations

import base64
from datetime import datetime
import json
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from remember.models import IDENTITY_MERGES_DEFAULT_LIMIT
from remember.models import IDENTITY_MERGES_MAX_LIMIT
from remember.models import IdentityMerge
from remember.models import IdentityMergeGuard
from remember.models import IdentityMergePage
from remember.models import IdentityMergeReversal
from remember.models import IdentityPairDecision
from remember.models import IdentityPairDecisionRequest
from remember.models import IdentityUnmerge
from rememberstack.core.cursor_scope import assert_cursor_scope
from rememberstack.core.cursor_scope import cursor_scope_hash
from rememberstack.ports.profile_refresher import ProfileRefresherPort
from rememberstack.spine.identity_decisions import decide_pair
from rememberstack.spine.identity_merges import unmerge
from rememberstack.spine.surface_cost import open_surface_scope
from rememberstack.spine.surface_cost import SqlSurfaceCostRecorder
from rememberstack.spine.surface_cost import SurfaceCallSite
from rememberstack.spine.surface_cost import SurfaceCostKind
from rememberstack.spine.surface_cost import SurfaceCostMeter


class IdentityAgentSurface:
    """Serve the three identity operations over one spine database."""

    def __init__(
        self,
        *,
        engine: Engine,
        profile_refresher: ProfileRefresherPort,
        identity_interval_s: float,
    ) -> None:
        """Bind the spine, the base profile refresher and the check cadence."""
        self._engine = engine
        self._profile_refresher = profile_refresher
        self._identity_interval_s = identity_interval_s

    def list_merges(
        self,
        *,
        deployment_id: UUID,
        limit: int = IDENTITY_MERGES_DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> IdentityMergePage:
        """One page of forward merge events, newest first (D154 keyset paging).

        Ordered by ``(decided_at DESC, merge_id DESC)`` through
        ``ix_merge_events_recent``. A reversal row is not listed on its own;
        it appears as the ``reversal`` of the merge it reversed. A cursor that
        does not parse or belongs to another listing raises ``ValueError``.
        """
        size = max(1, min(int(limit), IDENTITY_MERGES_MAX_LIMIT))
        scope = cursor_scope_hash(
            {"listing": "identity_merges"}, deployment_id=deployment_id
        )
        cursor_at, cursor_id = _decode_cursor(cursor=cursor, scope_hash=scope)
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _PAGE,
                    {
                        "deployment_id": deployment_id,
                        "limit": size + 1,
                        "cursor_at": cursor_at,
                        "cursor_id": cursor_id,
                    },
                )
                .mappings()
                .all()
            )
        more = len(rows) > size
        page = rows[:size]
        next_cursor = (
            _encode_cursor(
                scope_hash=scope,
                decided_at=page[-1]["decided_at"],
                merge_id=page[-1]["merge_id"],
            )
            if more and page
            else None
        )
        return IdentityMergePage(
            merges=tuple(_merge(row=row) for row in page), next_cursor=next_cursor
        )

    def unmerge(self, *, deployment_id: UUID, merge_id: UUID) -> IdentityUnmerge:
        """Reverse one merge event; a retry returns the existing reversal.

        Raises ``UnmergeError`` with its stable code for every refusal.
        """
        with open_surface_scope(surface=SurfaceCostKind.OPERATION):
            result = unmerge(
                engine=self._engine,
                profile_refresher=self._profile_refresher,
                deployment_id=deployment_id,
                merge_id=merge_id,
                identity_interval_s=self._identity_interval_s,
                meter=self._meter(deployment_id=deployment_id),
            )
        return IdentityUnmerge(
            reversal_id=result.reversal_id,
            already_reversed=result.already_reversed,
            snapshot_erased=result.snapshot_erased,
            kept_supersessions=result.kept_supersessions,
        )

    def decide_pair(
        self, *, deployment_id: UUID, request: IdentityPairDecisionRequest
    ) -> IdentityPairDecision:
        """Record one explicit pair decision; a repeat returns the same state.

        Raises ``PairDecisionError`` with its stable code for every refusal.
        """
        with open_surface_scope(surface=SurfaceCostKind.OPERATION):
            result = decide_pair(
                engine=self._engine,
                profile_refresher=self._profile_refresher,
                deployment_id=deployment_id,
                entity_a=request.entity_a,
                entity_b=request.entity_b,
                decision=request.decision,
                identity_interval_s=self._identity_interval_s,
                meter=self._meter(deployment_id=deployment_id),
            )
        return IdentityPairDecision(
            decision=result.decision, roots=result.roots, merge_id=result.merge_id
        )

    def _meter(self, *, deployment_id: UUID) -> SurfaceCostMeter:
        """The surface cost meter for the profile refresh after commit."""
        return SurfaceCostMeter(
            recorder=SqlSurfaceCostRecorder(
                engine=self._engine, deployment_id=deployment_id
            ),
            deployment_id=deployment_id,
            call_site=SurfaceCallSite.PROFILE_IDENTITY_DECISION,
        )


def _merge(*, row: Any) -> IdentityMerge:
    """One list row; only a well-formed ``p_same`` and guard leave ``evidence``."""
    evidence = row["evidence"] if isinstance(row["evidence"], dict) else {}
    reversal = None
    if row["reversal_id"] is not None:
        kept = (
            row["reversal_evidence"].get("kept_supersessions")
            if isinstance(row["reversal_evidence"], dict)
            else None
        )
        reversal = IdentityMergeReversal(
            reversal_id=row["reversal_id"],
            reversed_at=row["reversed_at"],
            kept_supersessions=len(kept) if isinstance(kept, list) else 0,
        )
    return IdentityMerge(
        merge_id=row["merge_id"],
        survivor_id=row["survivor_id"],
        survivor_name=row["survivor_name"],
        absorbed_id=row["absorbed_id"],
        absorbed_name=row["absorbed_name"],
        decided_by=row["decided_by"],
        decided_at=row["decided_at"],
        p_same=_probability(evidence.get("p_same")),
        guard=_guard(evidence.get("guard")),
        reversal=reversal,
    )


def _probability(value: object) -> float | None:
    """A probability in [0, 1], or None for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if 0 <= value <= 1 else None


def _guard(value: object) -> IdentityMergeGuard | None:
    """The guard facts an automatic merge recorded, or None when malformed."""
    if not isinstance(value, dict) or value.get("kind") not in ("hub", "closure"):
        return None
    counts = [value.get(key) for key in ("survivor_value", "absorbed_value", "cap")]
    if any(isinstance(count, bool) or not isinstance(count, int) for count in counts):
        return None
    return IdentityMergeGuard(
        kind=value["kind"],
        survivor_value=value["survivor_value"],
        absorbed_value=value["absorbed_value"],
        cap=value["cap"],
        bar=_probability(value.get("bar")),
    )


def _encode_cursor(*, scope_hash: str, decided_at: datetime, merge_id: UUID) -> str:
    """Opaque keyset position on the immutable ``(decided_at, merge_id)``."""
    raw = json.dumps(
        {"s": scope_hash, "a": decided_at.isoformat(), "i": str(merge_id)},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(
    *, cursor: str | None, scope_hash: str
) -> tuple[datetime | None, UUID | None]:
    """Read a cursor back, or refuse one that does not parse or fit this call."""
    if cursor is None:
        return None, None
    padding = "=" * (-len(cursor) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor + padding).decode())
        if not isinstance(payload, dict) or any(
            not isinstance(payload.get(key), str) for key in ("a", "i", "s")
        ):
            raise ValueError("cursor fields must be strings")
        decided_at = datetime.fromisoformat(payload["a"])
        merge_id = UUID(payload["i"])
        payload_scope = payload["s"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as error:
        raise ValueError("cursor is malformed") from error
    if decided_at.tzinfo is None:
        raise ValueError("cursor is malformed")
    assert_cursor_scope(payload_scope=payload_scope, expected_scope=scope_hash)
    return decided_at, merge_id


_PAGE = text(
    """
    SELECT event.merge_id, event.survivor_id, survivor.canonical_name AS survivor_name,
           event.absorbed_id, absorbed.canonical_name AS absorbed_name,
           event.decided_by::text AS decided_by, event.decided_at, event.evidence,
           reversal.merge_id AS reversal_id, reversal.decided_at AS reversed_at,
           reversal.evidence AS reversal_evidence
    FROM merge_events event
    JOIN entities survivor
      ON survivor.deployment_id = event.deployment_id
     AND survivor.entity_id = event.survivor_id
    JOIN entities absorbed
      ON absorbed.deployment_id = event.deployment_id
     AND absorbed.entity_id = event.absorbed_id
    LEFT JOIN merge_events reversal
      ON reversal.deployment_id = event.deployment_id
     AND reversal.merge_id = event.reversed_by
    WHERE event.deployment_id = :deployment_id
      -- A forward merge event: no other row's reversed_by names it (D166 §8.4).
      AND NOT EXISTS (
        SELECT 1 FROM merge_events forward
        WHERE forward.reversed_by = event.merge_id
          AND forward.deployment_id = event.deployment_id
      )
      AND (
        CAST(:cursor_at AS timestamptz) IS NULL
        OR (event.decided_at, event.merge_id)
             < (CAST(:cursor_at AS timestamptz), CAST(:cursor_id AS uuid))
      )
    ORDER BY event.decided_at DESC, event.merge_id DESC
    LIMIT :limit
    """
)
"""Forward merge events, newest first, through ``ix_merge_events_recent``."""
