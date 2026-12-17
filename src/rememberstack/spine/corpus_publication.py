"""D155 publication transactions and the deployment's session advisory lock.

The existing work ledger, nullable marker and possibly written folder paths are
durable. Events carry a document id, never a desired revision/path.
Profile activation, lifecycle removal and scheduling are composed separately.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import replace
from datetime import timedelta
import math
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from rememberstack.core.corpus_export import corpus_policy_version
from rememberstack.core.corpus_export import CorpusDocument
from rememberstack.core.corpus_export import CorpusPolicy
from rememberstack.core.corpus_export import DEFAULT_CORPUS_POLICY
from rememberstack.core.corpus_export import desired_export_revision
from rememberstack.model import ClaimedWork
from rememberstack.model import EnqueueOutcome
from rememberstack.model import EnqueueWork
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingTarget
from rememberstack.spine.corpus_export import _DOCUMENTS
from rememberstack.spine.work_ledger import enqueue_on


class CorpusLockLostError(RuntimeError):
    """The original lock session or this work's live claim no longer owns IO."""


def corpus_changed_on(
    *,
    connection: Connection,
    doc_id: UUID,
    policy: CorpusPolicy = DEFAULT_CORPUS_POLICY,
) -> EnqueueOutcome:
    """Invalidate and enqueue a fresh event in the authoritative transaction.

    The row update serializes with the final marker transaction. A later commit
    always gets a fresh target, including a return to earlier inputs (A→B→A).
    """
    connection.execute(
        text("""UPDATE documents SET corpus_published_revision = NULL
        WHERE doc_id = :doc"""),
        {"doc": doc_id},
    )
    return enqueue_on(
        connection=connection,
        work=EnqueueWork(
            target_kind=ProcessingTarget.CORPUS_PUBLICATION,
            target_id=uuid4(),
            stage=PipelineStage.PUBLISH_CORPUS,
            component_version=corpus_policy_version(policy),
            content_hash=str(doc_id),
            lane=None,
            payload={"doc_id": str(doc_id)},
        ),
    )


def corpus_version_changed_on(*, connection: Connection, version_id: UUID) -> None:
    """A converter metadata change affects only a served converted reading.

    During promotion of a ``files_only`` version (``current_representation_id IS
    NULL``), converter metadata merges before structure commits; deferring
    invalidation until ``record_section_tree`` keeps the published original live.
    """
    doc_id = connection.execute(
        text("""SELECT d.doc_id FROM documents d
        JOIN document_versions v ON v.version_id = d.current_version_id
        WHERE d.current_version_id = :v
          AND d.deleted_at IS NULL
          AND v.current_representation_id IS NOT NULL"""),
        {"v": version_id},
    ).scalar_one_or_none()
    if doc_id is not None:
        corpus_changed_on(connection=connection, doc_id=doc_id)


def document_on(*, connection: Connection, doc_id: UUID) -> CorpusDocument | None:
    """Read current served inputs in the caller's transaction."""
    row = (
        connection.execute(
            text(_DOCUMENTS + " AND d.doc_id = :doc_id"), {"doc_id": doc_id}
        )
        .mappings()
        .one_or_none()
    )
    return CorpusDocument(**dict(row)) if row is not None else None


@dataclass
class CorpusPublicationLock:
    """Publication ownership on one checked-out session.

    It may not reconnect or reacquire silently; losing it stops further IO.
    ``deployment_id`` only names the session lock (``corpus-publication:<id>``),
    whose key text stays the same across releases (D182).
    """

    connection: Connection
    deployment_id: UUID
    backend_pid: int
    work: ClaimedWork | None = None

    def check(self) -> None:
        """Confirm actual lock ownership and live claim before a provider mutation."""
        with self.transaction():
            pass

    @contextmanager
    def transaction(self, *, check: bool = True) -> Iterator[Connection]:
        """Use the lock session for a short SQL operation and end its transaction."""
        if self.connection.closed or self.connection.invalidated:
            raise CorpusLockLostError("corpus publication session was lost")
        try:
            with self.connection.begin():
                if check:
                    self._check_on()
                yield self.connection
        except DBAPIError as error:
            if not error.connection_invalidated:
                raise
            raise CorpusLockLostError("corpus publication session was lost") from error

    def _check_on(self) -> None:
        try:
            held = _holds_lock(
                connection=self.connection,
                pid=self.backend_pid,
                key=f"corpus-publication:{self.deployment_id}",
                mode="ExclusiveLock",
            )
            if held and self.work is not None:
                held = self.connection.execute(
                    text("""SELECT EXISTS (
                    SELECT 1 FROM processing_state WHERE processing_id = :p
                    AND status = 'running' AND attempts = :a
                    AND lease_until > clock_timestamp())"""),
                    {"p": self.work.processing_id, "a": self.work.attempt},
                ).scalar_one()
        except DBAPIError as error:
            raise CorpusLockLostError(
                "corpus publication lock session failed"
            ) from error
        if not held:
            raise CorpusLockLostError("corpus publication lost its lock or work claim")


def _holds_lock(*, connection: Connection, pid: int, key: str, mode: str) -> bool:
    return bool(
        connection.execute(
            text("""SELECT pg_backend_pid() = :pid AND EXISTS (
        SELECT 1 FROM pg_locks WHERE locktype = 'advisory'
        AND pid = pg_backend_pid() AND granted AND mode = :mode
        AND classid = ((hashtextextended(:key, 0) >> 32) & 4294967295)::oid
        AND objid = (hashtextextended(:key, 0) & 4294967295)::oid
        AND objsubid = 1)"""),
            {"pid": pid, "key": key, "mode": mode},
        ).scalar_one()
    )


class CorpusPublicationCatalog:
    """Own lock lifetime, folder/marker commits and current-policy seeding."""

    def __init__(self, *, engine: Engine) -> None:
        self._engine = engine

    def schedule_verification(
        self,
        *,
        deployment_id: UUID,
        interval_s: float,
        policy: CorpusPolicy = DEFAULT_CORPUS_POLICY,
    ) -> EnqueueOutcome:
        """One delayed event per cadence slot, using D67/D147 delivery and retries.

        Setup and each successful verification seed the next slot. Deterministic
        targets make duplicate seeds harmless; no scheduler or mutable timer row.
        ``deployment_id`` is the target's ``uuid5`` namespace, unchanged so
        targets derived before D182 still match.
        """
        interval_s = float(interval_s)
        if not math.isfinite(interval_s) or interval_s <= 0:
            raise ValueError("corpus verification interval must be positive")
        with self._engine.begin() as connection:
            now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
            slot = int(now.timestamp() // interval_s) + 1
            version = corpus_policy_version(policy)
            return enqueue_on(
                connection=connection,
                work=EnqueueWork(
                    target_kind=ProcessingTarget.CORPUS_PUBLICATION,
                    target_id=uuid5(
                        deployment_id, f"corpus-verify:{version}:{interval_s}:{slot}"
                    ),
                    stage=PipelineStage.RECONCILE_CORPUS,
                    component_version=version,
                    content_hash=version,
                    lane=None,
                    not_before=now + timedelta(seconds=interval_s),
                ),
            )

    @contextmanager
    def locked(
        self, *, deployment_id: UUID, work: ClaimedWork | None = None
    ) -> Iterator[CorpusPublicationLock]:
        """Serialize publishers on a dedicated session, including all streamed IO."""
        with self._engine.connect() as connection:
            params = {"key": f"corpus-publication:{deployment_id}"}
            try:
                with connection.begin():
                    connection.execute(
                        text("SELECT pg_advisory_lock(hashtextextended(:key, 0))"),
                        params,
                    )
                    lock = CorpusPublicationLock(
                        connection=connection,
                        deployment_id=deployment_id,
                        backend_pid=connection.execute(
                            text("SELECT pg_backend_pid()")
                        ).scalar_one(),
                        work=work,
                    )
                    lock._check_on()
                yield lock
            finally:
                if not connection.invalidated and not connection.closed:
                    try:
                        with connection.begin():
                            connection.execute(
                                text(
                                    "SELECT pg_advisory_unlock(hashtextextended(:key, 0))"
                                ),
                                params,
                            )
                    except (  # error-contract: exempt cleanup discards the broken connection
                        DBAPIError
                    ):
                        connection.invalidate()

    def clear(
        self, *, lock: CorpusPublicationLock, doc_id: UUID
    ) -> CorpusDocument | None:
        """Clear before store mutation, then read authority after acquiring the lock.

        When first publishing an unconverted ``files_only`` document (D185),
        persist its validated initial path in ``corpus_pinned_path`` before any
        object write so later promotion keeps the original in place.
        """
        with lock.transaction() as connection:
            document = document_on(connection=connection, doc_id=doc_id)
            if (
                document is not None
                and not document.has_representation
                and document.corpus_pinned_path is None
            ):
                pinned = connection.execute(
                    text("""UPDATE documents
                    SET corpus_published_revision = NULL,
                        corpus_pinned_path = COALESCE(corpus_pinned_path, :path)
                    WHERE doc_id = :doc
                    RETURNING corpus_pinned_path"""),
                    {"doc": doc_id, "path": document.path},
                ).scalar_one_or_none()
                if pinned is None:
                    return None
                return replace(document, corpus_pinned_path=pinned)
            connection.execute(
                text("""UPDATE documents SET corpus_published_revision = NULL
                WHERE doc_id = :doc"""),
                {"doc": doc_id},
            )
            return document

    def paths(self, *, lock: CorpusPublicationLock, doc_id: UUID) -> set[str]:
        """Read cleanup state even for a deleted or no-longer-served document."""
        with lock.transaction() as connection:
            paths = connection.execute(
                text("SELECT corpus_paths FROM documents WHERE doc_id = :doc"),
                {"doc": doc_id},
            ).scalar_one_or_none()
        return set(paths or ())

    def set_paths(
        self, *, lock: CorpusPublicationLock, doc_id: UUID, paths: set[str]
    ) -> None:
        """Commit on the lock session before IO; never reconnect after lock loss.

        Keep old paths until their navigation is repaired too, so a crash after
        the last old object deletion still leaves its ancestors discoverable.
        """
        with lock.transaction() as connection:
            row = connection.execute(
                text("""UPDATE documents SET corpus_paths = :paths
                WHERE doc_id = :doc RETURNING doc_id"""),
                {"doc": doc_id, "paths": sorted(paths) or None},
            ).scalar_one_or_none()
            if paths and row is None:
                raise RuntimeError("document disappeared before corpus path recording")

    def clear_unselected_paths(
        self, *, lock: CorpusPublicationLock, doc_ids: tuple[UUID, ...]
    ) -> None:
        """Full reconcile removed all folders outside the served DB selection."""
        with lock.transaction() as connection:
            connection.execute(
                text("""UPDATE documents SET corpus_paths = NULL
                WHERE NOT (doc_id = ANY(CAST(:ids AS uuid[])))
                AND corpus_paths IS NOT NULL"""),
                {"ids": list(doc_ids)},
            )

    def finish(
        self,
        *,
        lock: CorpusPublicationLock,
        doc_id: UUID,
        revision: str | None,
        policy: CorpusPolicy,
    ) -> bool:
        """Set success only against matching inputs; retain a durable newer wake-up."""
        with lock.transaction(check=False) as connection:
            connection.execute(
                text("SELECT doc_id FROM documents WHERE doc_id = :doc FOR UPDATE"),
                {"doc": doc_id},
            )
            lock._check_on()
            current = document_on(connection=connection, doc_id=doc_id)
            desired = (
                desired_export_revision(current, policy=policy) if current else None
            )
            if desired != revision:
                corpus_changed_on(connection=connection, doc_id=doc_id, policy=policy)
                return False
            if current:
                connection.execute(
                    text("""UPDATE documents SET corpus_published_revision = :r
                    WHERE doc_id = :doc"""),
                    {"doc": doc_id, "r": revision},
                )
            return True

    def seed_current_policy(
        self, *, policy: CorpusPolicy = DEFAULT_CORPUS_POLICY, batch_size: int = 500
    ) -> int:
        """Seed each lineage lacking work for this policy, in bounded transactions.

        Existing succeeded/dead-letter work stays intact; seeding never resets
        attempts or silently retries a DLQ. Each policy cut uses ordinary events.
        """
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        total = 0
        while True:
            with self._engine.begin() as connection:
                ids = list(
                    connection.execute(
                        text("""SELECT d.doc_id FROM documents d
                    WHERE NOT EXISTS (
                        SELECT 1 FROM processing_state p
                        WHERE p.stage = 'publish_corpus' AND p.component_version = :policy
                        AND p.payload->>'doc_id' = d.doc_id::text)
                    ORDER BY d.doc_id LIMIT :batch FOR UPDATE OF d SKIP LOCKED"""),
                        {"policy": corpus_policy_version(policy), "batch": batch_size},
                    ).scalars()
                )
                for doc_id in ids:
                    corpus_changed_on(
                        connection=connection, doc_id=doc_id, policy=policy
                    )
                total += len(ids)
            if len(ids) < batch_size:
                return total
