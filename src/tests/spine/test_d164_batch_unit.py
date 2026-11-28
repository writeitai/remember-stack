"""Unit tests for D164 batched profile refresh and clustering mechanics."""

from __future__ import annotations

from contextlib import AbstractContextManager
from contextlib import nullcontext
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.model import ClusterConfig
from rememberstack.model import NeighborhoodReport
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.p1_index import EntityIndexPort
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.spine.clustering import EntityClusterer
from rememberstack.spine.clustering import RECLUSTER_TXN_ENTITIES
from rememberstack.spine.clustering import RECLUSTER_TXN_LEMMAS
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
                    )
                    for eid in ids
                    if eid in self._facts
                ]
            )
        if "WITH RECURSIVE requested" in sql and "members(profile_entity_id" in sql:
            ids = cast(list[UUID], params["entity_ids"])
            return _Result(rows=[(eid, eid) for eid in ids])
        if "pg_advisory_xact_lock(hashtextextended(lock_key" in sql:
            self.lock_keys_batches.append(list(cast(list[str], params["keys"])))
            return _Result()
        if "FOR UPDATE" in sql:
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


def test_recluster_entities_preserves_sql_slot_order_and_pre_sorts_cluster_keys() -> (
    None
):
    """Non-ASCII and duplicate-normalizing SQL rows keep 1-to-1 reports and sorted keys."""
    raw_sql_order = ["Café", "Zebra", "cafe", "İ"]
    recorded_cluster_key_batches: list[list[str]] = []

    class _ClusterUnitConn:
        def execute(self, statement: object, parameters: object = None) -> _Result:
            sql = str(statement)
            params = cast(dict[str, object], parameters or {})
            if "SELECT DISTINCT normalized_lemma" in sql:
                return _Result(scalars=list(raw_sql_order))
            if "pg_try_advisory_xact_lock" in sql:
                keys = list(cast(list[str], params["keys"]))
                recorded_cluster_key_batches.append(keys)
                return _Result(rows=[(key, not key.endswith(":zebra")) for key in keys])
            if "input_lemmas" in sql:
                return _Result(mappings=[])
            return _Result()

    class _UnusedIndex:
        def entity_vectors(
            self, *, deployment_id: str, entity_ids: tuple[str, ...]
        ) -> dict[str, tuple[float, ...]]:
            del deployment_id, entity_ids
            return {}

    clusterer = EntityClusterer(
        engine=cast(Engine, _SingleConnEngine(_ClusterUnitConn())),
        entity_index=cast(EntityIndexPort, _UnusedIndex()),
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(auto_merge_enabled=False),
    )

    reports = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(_E1,)
    )

    assert len(reports) == len(raw_sql_order)
    assert reports == (
        NeighborhoodReport(members=0),
        NeighborhoodReport(members=0),
        NeighborhoodReport(members=0),
        NeighborhoodReport(members=0),
    )
    assert len(recorded_cluster_key_batches) == 1
    assert recorded_cluster_key_batches[0] == sorted(recorded_cluster_key_batches[0])
    assert len(set(recorded_cluster_key_batches[0])) == len(
        recorded_cluster_key_batches[0]
    )
    assert RECLUSTER_TXN_LEMMAS == 64
    assert RECLUSTER_TXN_ENTITIES == 256
