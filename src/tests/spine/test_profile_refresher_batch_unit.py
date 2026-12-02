"""Unit tests for D164 batched profile refresh commits and the D166 request hook."""

from __future__ import annotations

from contextlib import AbstractContextManager
from contextlib import nullcontext
from datetime import datetime
from datetime import UTC
from typing import cast
from uuid import UUID
from uuid import uuid4

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.spine.profile_refresher import _PreparedProfile
from rememberstack.spine.profile_refresher import EntityProfileRefresher

_DEPLOYMENT_ID = UUID("d1640000-0000-0000-0000-000000000001")
_E1 = UUID("d1640000-0000-0000-0000-000000000011")
_E2 = UUID("d1640000-0000-0000-0000-000000000012")


class _Result:
    """Minimal SQLAlchemy result double for unit tests."""

    def __init__(
        self,
        *,
        scalars: list[object] | None = None,
        rows: list[tuple[object, ...]] | None = None,
        mappings: list[dict[str, object]] | None = None,
    ) -> None:
        self._scalars = scalars or []
        self._rows = rows or []
        self._mappings = mappings or []

    def scalars(self) -> list[object]:
        return self._scalars

    def scalar_one(self) -> object:
        return self._scalars[0]

    def first(self) -> object:
        return self._mappings[0] if self._mappings else None

    def all(self) -> list[object]:
        return list(self._rows) if self._rows else list(self._mappings)

    def mappings(self) -> "_Result":
        return self

    def __iter__(self) -> object:
        return iter(self._mappings if self._mappings else self._rows)


class _CommitMismatchConnection:
    """Simulate a RETURNING entity_id mismatch during _commit_batch_if_current."""

    def __init__(
        self, *, rows: list[dict[str, object]], facts: dict[UUID, str]
    ) -> None:
        self._rows = rows
        self._facts = facts
        self.lock_keys_batches: list[list[str]] = []
        self.identity_requests: list[list[UUID]] = []
        self.slot_rows: list[dict[str, object]] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        sql = str(statement)
        params = cast(dict[str, object], parameters or {})
        if "observation_candidates" in sql:
            ids = cast(list[UUID], params["entity_ids"])
            return _Result(
                rows=[
                    (
                        eid,
                        "observation",
                        self._facts[eid],
                        None,
                        None,
                        None,
                        None,
                        None,
                        "unknown",
                        uuid4(),
                        eid,
                        None,
                    )
                    for eid in ids
                    if eid in self._facts
                ]
            )
        if "WITH RECURSIVE requested" in sql and "members(profile_entity_id" in sql:
            ids = cast(list[UUID], params["entity_ids"])
            return _Result(rows=[(eid, eid) for eid in ids])
        if "INSERT INTO identity_check_requests" in sql:
            self.identity_requests.append(list(cast(list[UUID], params["entity_ids"])))
            return _Result()
        if "SELECT clock_timestamp()" in sql:
            return _Result(scalars=[datetime(2026, 11, 30, 12, 0, 30, tzinfo=UTC)])
        if "INSERT INTO processing_state" in sql:
            self.slot_rows.append(dict(params))
            return _Result(mappings=[{"processing_id": uuid4()}])
        if "pg_advisory_xact_lock(hashtextextended(lock_key" in sql:
            self.lock_keys_batches.append(list(cast(list[str], params["keys"])))
            return _Result()
        if "FOR NO KEY UPDATE" in sql:
            return _Result(mappings=self._rows)
        if "UPDATE entities SET" in sql and "RETURNING entities.entity_id" in sql:
            # Drop the second entity from RETURNING to trigger mismatch guard.
            ids = cast(list[UUID], params["entity_ids"])
            return _Result(scalars=list(ids[:1]))
        return _Result()


class _SingleConnEngine:
    """Expose one connection double via Engine.begin() and Engine.connect()."""

    def __init__(self, connection: object) -> None:
        self.connection = connection

    def begin(self) -> AbstractContextManager[object]:
        return nullcontext(self.connection)

    def connect(self) -> AbstractContextManager[object]:
        return nullcontext(self.connection)


def test_commit_batch_raises_on_returning_entity_id_mismatch() -> None:
    """Missing rows in UPDATE ... RETURNING entity_id must raise RuntimeError."""
    f1 = "Alice works in Zurich"
    f2 = "Bob works in Bern"
    p1_input = entity_profile_embedding_input(
        canonical_name="Alice", profile_summary=f1, salient_facts=(f1,)
    )
    p2_input = entity_profile_embedding_input(
        canonical_name="Bob", profile_summary=f2, salient_facts=(f2,)
    )
    conn = _CommitMismatchConnection(
        rows=[
            {
                "entity_id": _E1,
                "canonical_name": "Alice",
                "status": "active",
                "profile_summary": None,
                "has_embedding": False,
                "embedding_model": None,
                "embedding_input_policy_version": None,
                "embedding_text_hash": None,
            },
            {
                "entity_id": _E2,
                "canonical_name": "Bob",
                "status": "active",
                "profile_summary": None,
                "has_embedding": False,
                "embedding_model": None,
                "embedding_input_policy_version": None,
                "embedding_text_hash": None,
            },
        ],
        facts={_E1: f1, _E2: f2},
    )
    refresher = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=cast(Engine, _SingleConnEngine(conn)),
        model_provider=FakeModelProvider(),
        embedding_model="unit-embed",
    )
    batch = (
        (
            _E1,
            _PreparedProfile(
                canonical_name="Alice",
                profile_summary=f1,
                profile_input=p1_input,
                input_hash=embedding_text_hash(p1_input),
                salient_facts=(f1,),
            ),
        ),
        (
            _E2,
            _PreparedProfile(
                canonical_name="Bob",
                profile_summary=f2,
                profile_input=p2_input,
                input_hash=embedding_text_hash(p2_input),
                salient_facts=(f2,),
            ),
        ),
    )

    with pytest.raises(RuntimeError, match="batch update mismatch"):
        refresher._commit_batch_if_current(
            deployment_id=_DEPLOYMENT_ID,
            batch=batch,
            vector_literals=("[0.1]", "[0.2]"),
        )
    assert conn.lock_keys_batches == [
        sorted([f"{_DEPLOYMENT_ID}:obs:{_E1}", f"{_DEPLOYMENT_ID}:obs:{_E2}"])
    ]


def test_commit_batch_skips_already_current_row_with_updated_false() -> None:
    """When a concurrent refresher already wrote an identical profile, skip writing it."""
    f1 = "Alice works in Zurich"
    f2 = "Bob works in Bern"
    p1_input = entity_profile_embedding_input(
        canonical_name="Alice", profile_summary=f1, salient_facts=(f1,)
    )
    p2_input = entity_profile_embedding_input(
        canonical_name="Bob", profile_summary=f2, salient_facts=(f2,)
    )
    p1_hash = embedding_text_hash(p1_input)
    p2_hash = embedding_text_hash(p2_input)
    updated_payload_ids: list[UUID] = []

    class _AlreadyCurrentConn(_CommitMismatchConnection):
        def execute(self, statement: object, parameters: object = None) -> _Result:
            sql = str(statement)
            params = cast(dict[str, object], parameters or {})
            if "UPDATE entities SET" in sql and "RETURNING entities.entity_id" in sql:
                ids = list(cast(list[UUID], params["entity_ids"]))
                updated_payload_ids.extend(ids)
                return _Result(scalars=list(ids))
            return super().execute(statement, parameters)

    conn = _AlreadyCurrentConn(
        rows=[
            {
                "entity_id": _E1,
                "canonical_name": "Alice",
                "status": "active",
                "profile_summary": f1,
                "has_embedding": True,
                "embedding_model": "unit-embed",
                "embedding_input_policy_version": ENTITY_INPUT_POLICY,
                "embedding_text_hash": p1_hash,
            },
            {
                "entity_id": _E2,
                "canonical_name": "Bob",
                "status": "active",
                "profile_summary": None,
                "has_embedding": False,
                "embedding_model": None,
                "embedding_input_policy_version": None,
                "embedding_text_hash": None,
            },
        ],
        facts={_E1: f1, _E2: f2},
    )
    refresher = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=cast(Engine, _SingleConnEngine(conn)),
        model_provider=FakeModelProvider(),
        embedding_model="unit-embed",
    )
    batch = (
        (
            _E1,
            _PreparedProfile(
                canonical_name="Alice",
                profile_summary=f1,
                profile_input=p1_input,
                input_hash=p1_hash,
                salient_facts=(f1,),
            ),
        ),
        (
            _E2,
            _PreparedProfile(
                canonical_name="Bob",
                profile_summary=f2,
                profile_input=p2_input,
                input_hash=p2_hash,
                salient_facts=(f2,),
            ),
        ),
    )

    completed, retry = refresher._commit_batch_if_current(
        deployment_id=_DEPLOYMENT_ID, batch=batch, vector_literals=("[0.1]", "[0.2]")
    )

    assert retry == []
    assert updated_payload_ids == [_E2]
    assert completed[_E1].updated is False
    assert completed[_E1].has_evidence is True
    assert completed[_E1].input_hash == p1_hash
    assert completed[_E2].updated is True
    assert completed[_E2].has_evidence is True
    # D166 §3.2: only the written active entity is queued, then one slot row.
    assert conn.identity_requests == [[_E2]]
    assert [row["stage"] for row in conn.slot_rows] == ["converge_identities"]
    assert conn.slot_rows[0]["not_before"] == datetime(2026, 11, 30, 12, 1, tzinfo=UTC)


def test_acquire_profile_locks_batch_translates_57014_only() -> None:
    """SQLSTATE 57014 becomes ProfileRefreshContendedError; other errors re-raise."""
    from rememberstack.spine.profile_refresher import _acquire_profile_locks_batch

    class _FakeOrig(Exception):
        def __init__(self, sqlstate: str) -> None:
            self.sqlstate = sqlstate

    class _FailingConn:
        def __init__(self, sqlstate: str) -> None:
            self._sqlstate = sqlstate

        def execute(self, statement: object, parameters: object = None) -> None:
            del statement, parameters
            raise OperationalError("stmt", {}, _FakeOrig(self._sqlstate))

    with pytest.raises(ProfileRefreshContendedError):
        _acquire_profile_locks_batch(
            connection=cast(object, _FailingConn("57014")),  # type: ignore[arg-type]
            keys=["k1"],
        )

    with pytest.raises(OperationalError):
        _acquire_profile_locks_batch(
            connection=cast(object, _FailingConn("40P01")),  # type: ignore[arg-type]
            keys=["k1"],
        )
