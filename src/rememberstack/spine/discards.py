"""D165 discard items: durable deletion of raw objects no content keeps.

E0 never deletes in a request. An object that registration finds redundant,
or that a refusal leaves behind, gets a ``discard_object`` work-ledger item in
the transaction that decided it, and the work ledger retries its deletion
with dependency backoff for as long as the store is unavailable.

**A discarded key is never reused.** Recording an item and making a key a
content's kept object both run under one transaction-scoped advisory lock on
the key. An item is recorded only while no content keeps the key, and a
registration never makes a key that has an item (in any status) the kept
object. Whichever transaction locks second sees the other's committed result,
so once an item exists its key is never kept again, and neither the handler
nor a forget sweep can delete an original a registration relies on.
"""

from datetime import UTC
import re
from typing import Final
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from sqlalchemy import text
from sqlalchemy.engine import Connection

from rememberstack.model import EnqueueWork
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingTarget
from rememberstack.spine.work_ledger import enqueue_on

DISCARD_COMPONENT_VERSION: Final = "discard-v1"
"""Every item's component version starts with this, followed by a fresh ID."""

DISCARD_MAX_ATTEMPTS: Final = 32_767
"""No practical attempt cap: an outage delays a discard but never drops it.

A permanent failure dead-letters the item sooner (``workers.discard``)."""

UNKNOWN_CONTENT_HASH: Final = ""
"""The content hash of an item recorded without reading the object."""

_ORIGINAL_NAME: Final = re.compile(r"original(?:\.[^/]*)?")
"""A byte-ingest original's last key segment: ``original<suffix>``."""

_DISCARD_NAMESPACE: Final = UUID("d1650000-0000-4000-8000-00000000d15c")


def discard_target_id(*, deployment_id: UUID, key: str) -> UUID:
    """The work-ledger target of every discard item for one key.

    Derived without a byte-ingest key's ``original<suffix>`` segment, so the
    ID that outlives a forget cannot reveal the file extension; sibling keys
    that differ only in that segment share it, which only makes a registration
    treat more keys as discarded.
    """
    return uuid5(_DISCARD_NAMESPACE, f"{deployment_id}:{_scope(key)}")


def _scope(key: str) -> str:
    """The key without a byte-ingest original's ``original<suffix>`` segment."""
    owner, _, name = key.rpartition("/")
    original = (
        bool(owner)
        and not key.startswith("uploads/")
        and _ORIGINAL_NAME.fullmatch(name) is not None
    )
    return f"{owner}/" if original else key


def lock_raw_key_on(*, connection: Connection, deployment_id: UUID, key: str) -> None:
    """Serialize recording a discard and keeping ``key``, until this transaction ends.

    The lock covers the same scope as the discard target, so keys that share
    a target (differing only in ``original<suffix>``) are serialized too.
    """
    connection.execute(_LOCK_KEY, {"deployment_id": deployment_id, "key": _scope(key)})


def key_discarded_on(*, connection: Connection, deployment_id: UUID, key: str) -> bool:
    """Whether any discard item, in any status, names ``key``."""
    return bool(
        connection.execute(
            _DISCARDED,
            {
                "deployment_id": deployment_id,
                "target_id": discard_target_id(deployment_id=deployment_id, key=key),
            },
        ).scalar_one()
    )


def raw_key_kept_on(*, connection: Connection, deployment_id: UUID, key: str) -> bool:
    """Whether any content records ``key`` as its object (retired rows name none)."""
    return bool(
        connection.execute(
            _KEPT, {"deployment_id": deployment_id, "key": key}
        ).scalar_one()
    )


def record_discard_on(
    *, connection: Connection, deployment_id: UUID, key: str, content_hash: str
) -> bool:
    """Record a new discard item for ``key`` unless a content keeps it.

    Returns whether an item was recorded. An item for this exact key that is
    still waiting to run, or was dead-lettered, is superseded (marked
    succeeded, its key cleared), so at most one unfinished item that is not
    running holds a key however often a host re-records it, and a forget that
    read the old item and finishes it by ID cannot finish the new one. The new item keeps what the
    superseded one promised: an unknown hash when their hashes differ (every
    forget still finds the key), and its outage backoff. The caller's
    transaction commits it; the item is woken when it is due.
    """
    lock_raw_key_on(connection=connection, deployment_id=deployment_id, key=key)
    if raw_key_kept_on(connection=connection, deployment_id=deployment_id, key=key):
        return False
    target_id = discard_target_id(deployment_id=deployment_id, key=key)
    superseded = (
        connection.execute(
            _SUPERSEDE,
            {"deployment_id": deployment_id, "target_id": target_id, "key": key},
        )
        .mappings()
        .all()
    )
    if any(row["content_hash"] != content_hash for row in superseded):
        content_hash = UNKNOWN_CONTENT_HASH
    not_before = max(
        (
            row["not_before"].astimezone(UTC)
            for row in superseded
            if row["not_before"] is not None
        ),
        default=None,
    )
    enqueue_on(
        connection=connection,
        work=EnqueueWork(
            deployment_id=deployment_id,
            target_kind=ProcessingTarget.RAW_OBJECT,
            target_id=target_id,
            stage=PipelineStage.DISCARD_OBJECT,
            # Each recording is a new item: a key discarded again after an
            # earlier item finished is deleted again.
            component_version=f"{DISCARD_COMPONENT_VERSION}/{uuid4().hex}",
            content_hash=content_hash,
            lane=None,
            payload={"key": key},
            not_before=not_before,
            max_attempts=DISCARD_MAX_ATTEMPTS,
        ),
    )
    return True


def pending_discards_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    content_hashes: tuple[str, ...],
    doc_id: UUID,
) -> tuple[tuple[UUID, str], ...]:
    """Unfinished items a forget purges: ``(processing_id, key)`` pairs.

    An item is purged when its content hash is one of ``content_hashes`` or
    unknown, or when its key lies under the document's prefix (a refused
    draft of other bytes). An item whose key was already cleared has nothing
    left to delete.
    """
    return tuple(
        (row["processing_id"], str(row["key"]))
        for row in connection.execute(
            _PENDING,
            {
                "deployment_id": deployment_id,
                "hashes": [*content_hashes, UNKNOWN_CONTENT_HASH],
                "prefix": f"{doc_id}/",
            },
        ).mappings()
        if row["key"]
    )


def finish_discards_on(
    *, connection: Connection, processing_ids: tuple[UUID, ...]
) -> None:
    """Mark items a forget purged succeeded, with their keys cleared."""
    connection.execute(_FINISH, {"processing_ids": list(processing_ids)})


def clear_discard_key_on(*, connection: Connection, processing_id: UUID) -> None:
    """Drop the key from a finished item, so the ledger keeps no file extension."""
    connection.execute(_CLEAR_KEY, {"processing_id": processing_id})


_LOCK_KEY = text(
    """
    SELECT pg_advisory_xact_lock(
        hashtextextended(
            'raw-key:' || CAST(:deployment_id AS text) || ':' || :key, 0
        )
    )
    """
)

_DISCARDED = text(
    """
    SELECT EXISTS (
        SELECT 1 FROM processing_state
        WHERE target_kind = 'raw_object' AND target_id = :target_id
          AND deployment_id = :deployment_id AND stage = 'discard_object'
    )
    """
)

_SUPERSEDE = text(
    """
    UPDATE processing_state
    SET status = 'succeeded', finished_at = now(), payload = '{}'::jsonb,
        last_error = NULL, defer_reason = NULL, lease_until = NULL
    WHERE target_kind = 'raw_object' AND target_id = :target_id
      AND deployment_id = :deployment_id AND stage = 'discard_object'
      AND status IN ('pending', 'failed', 'dead_letter') AND payload->>'key' = :key
    RETURNING content_hash,
              CASE WHEN not_before > now() THEN not_before END AS not_before
    """
)

_KEPT = text(
    """
    SELECT EXISTS (
        SELECT 1 FROM content_objects
        WHERE deployment_id = :deployment_id AND raw_uri = :key
    )
    """
)

_PENDING = text(
    """
    SELECT p.processing_id, p.payload->>'key' AS key FROM processing_state p
    WHERE p.deployment_id = :deployment_id AND p.stage = 'discard_object'
      AND p.status <> 'succeeded'
      AND (p.content_hash = ANY(CAST(:hashes AS text[]))
           OR starts_with(p.payload->>'key', :prefix))
      -- Defensive: a previous-release process (D160 rollout) does not know
      -- discard items and could have kept the key since.
      AND NOT EXISTS (
          SELECT 1 FROM content_objects c
          WHERE c.deployment_id = p.deployment_id
            AND c.raw_uri = p.payload->>'key'
      )
    ORDER BY p.processing_id
    """
)

_FINISH = text(
    """
    UPDATE processing_state
    SET status = 'succeeded', finished_at = COALESCE(finished_at, now()),
        payload = '{}'::jsonb, last_error = NULL, defer_reason = NULL,
        lease_until = NULL
    WHERE processing_id = ANY(CAST(:processing_ids AS uuid[]))
      AND stage = 'discard_object' AND status <> 'succeeded'
    """
)

_CLEAR_KEY = text(
    """
    UPDATE processing_state SET payload = '{}'::jsonb
    WHERE processing_id = :processing_id AND stage = 'discard_object'
    """
)
