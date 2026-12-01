"""Unit tests for D164 batched profile refresh and clustering mechanics."""

from __future__ import annotations

from contextlib import AbstractContextManager
from contextlib import nullcontext
import random
import struct
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.model import ClusterConfig
from rememberstack.model import MergeProposal
from rememberstack.model import NeighborhoodReport
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.p1_index import EntityIndexPort
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.spine.clustering import _cosine
from rememberstack.spine.clustering import _hac_pieces
from rememberstack.spine.clustering import _vector_norm
from rememberstack.spine.clustering import EntityClusterer
from rememberstack.spine.clustering import RECLUSTER_TXN_ENTITIES
from rememberstack.spine.clustering import RECLUSTER_TXN_LEMMAS
from rememberstack.spine.profile_refresher import _PreparedProfile
from rememberstack.spine.profile_refresher import EntityProfileRefresher
from tests.spine.d164_pre_oracle import pre_d164_cosine
from tests.spine.d164_pre_oracle import pre_d164_hac_pieces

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


def test_recluster_entities_auto_merge_lock_order() -> None:
    """Auto-merge acquires cluster -> identity-epoch -> sorted :obs: -> entities FOR NO KEY UPDATE."""
    e_root = UUID("d1640000-0000-0000-0000-000000000050")
    e_member = UUID("d1640000-0000-0000-0000-000000000010")
    e_other = UUID("d1640000-0000-0000-0000-000000000030")
    lock_events: list[tuple[str, object]] = []

    class _AutoMergeLockOrderConn:
        def execute(self, statement: object, parameters: object = None) -> _Result:
            sql = str(statement)
            params = cast(dict[str, object], parameters or {})
            if "SELECT DISTINCT normalized_lemma" in sql:
                return _Result(scalars=["alice"])
            if "pg_advisory_xact_lock_shared" in sql:
                lock_events.append(("identity_shared", params["key"]))
                return _Result()
            if "pg_advisory_xact_lock(hashtextextended(lock_key" in sql:
                lock_events.append(("obs_batch", list(cast(list[str], params["keys"]))))
                return _Result()
            if "pg_advisory_xact_lock(hashtextextended(:key" in sql:
                key = str(params["key"])
                kind = (
                    "identity_exclusive"
                    if key.endswith(":identity-epoch")
                    else "cluster"
                )
                lock_events.append((kind, key))
                return _Result()
            if "input_lemmas" in sql:
                return _Result(
                    mappings=[
                        {
                            "lemma": "alice",
                            "entity_id": e_root,
                            "canonical_name": "Alice Root",
                            "first_seen": None,
                            "current_root": e_root,
                        },
                        {
                            "lemma": "alice",
                            "entity_id": e_other,
                            "canonical_name": "Alice Other",
                            "first_seen": None,
                            "current_root": e_other,
                        },
                    ]
                )
            if "members(profile_entity_id" in sql:
                return _Result(
                    rows=[(e_root, e_root), (e_root, e_member), (e_other, e_other)]
                )
            if "FOR NO KEY UPDATE" in sql:
                lock_events.append(
                    (
                        "entities_for_no_key_update",
                        list(cast(list[UUID], params["entity_ids"])),
                    )
                )
                return _Result(mappings=[])
            return _Result()

    class _EmptyIndex:
        def entity_vectors(
            self, *, deployment_id: str, entity_ids: tuple[str, ...]
        ) -> dict[str, tuple[float, ...]]:
            del deployment_id, entity_ids
            return {}

    clusterer = EntityClusterer(
        engine=cast(Engine, _SingleConnEngine(_AutoMergeLockOrderConn())),
        entity_index=cast(EntityIndexPort, _EmptyIndex()),
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(auto_merge_enabled=True),
    )

    reports = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(e_root,)
    )

    assert reports == (NeighborhoodReport(members=2),)
    assert lock_events == [
        ("cluster", f"{_DEPLOYMENT_ID}:cluster"),
        ("identity_exclusive", f"{_DEPLOYMENT_ID}:identity-epoch"),
        (
            "obs_batch",
            sorted(
                [
                    f"{_DEPLOYMENT_ID}:obs:{e_member}",
                    f"{_DEPLOYMENT_ID}:obs:{e_other}",
                    f"{_DEPLOYMENT_ID}:obs:{e_root}",
                ]
            ),
        ),
        ("entities_for_no_key_update", sorted([e_root, e_other], key=str)),
    ]


def test_hac_pieces_and_cached_cosines_match_pre_d164_oracle_bit_identically() -> None:
    """Randomised old-vs-new HAC proof: None vectors, ties, exclusions, blob_cap, cache."""
    rng = random.Random(20261129)

    for trial in range(40):
        dim = rng.choice((3, 8, 32))
        n_entities = rng.randint(4, 18)
        entity_ids = [f"ent-{trial:02d}-{idx:03d}" for idx in range(n_entities)]
        # Build vectors covering random floats, exact ties (shared prototypes),
        # zero vectors, and None (omitted) vectors.
        prototypes = [
            tuple(rng.uniform(-1.0, 1.0) for _ in range(dim)) for _ in range(3)
        ]
        vectors: dict[str, tuple[float, ...]] = {}
        for idx, eid in enumerate(entity_ids):
            roll = rng.random()
            if roll < 0.15:
                continue  # None vector (missing profile)
            if roll < 0.22:
                vectors[eid] = (0.0,) * dim  # zero vector
            elif roll < 0.45:
                # Exact tie with a prototype (possibly perturbed slightly or identical).
                base = prototypes[idx % len(prototypes)]
                vectors[eid] = (
                    base
                    if rng.random() < 0.6
                    else tuple(v + rng.uniform(-0.08, 0.08) for v in base)
                )
            else:
                vectors[eid] = tuple(rng.uniform(-1.0, 1.0) for _ in range(dim))

        # Check bit-identical cosine values vs pre_d164_cosine for every pair.
        present_ids = list(vectors)
        for i in range(len(present_ids)):
            va = vectors[present_ids[i]]
            na = _vector_norm(va)
            for j in range(i + 1, len(present_ids)):
                vb = vectors[present_ids[j]]
                nb = _vector_norm(vb)
                old_cos = pre_d164_cosine(va, vb)
                new_cos = _cosine(va, vb, norm_a=na, norm_b=nb)
                assert struct.pack("!d", new_cos) == struct.pack("!d", old_cos)

        # Build durable cannot-link exclusions.
        exclusions_set: set[tuple[str, str]] = set()
        for i in range(n_entities):
            for j in range(i + 1, n_entities):
                if rng.random() < 0.12:
                    a, b = sorted((entity_ids[i], entity_ids[j]))
                    exclusions_set.add((a, b))
        exclusions = frozenset(exclusions_set)

        # Simulate a multi-slot batch sharing vector_norms and pair_cosine_cache
        # across overlapping subsets of members and varying cuts.
        batch_norms: dict[str, float] = {}
        batch_cosines: dict[tuple[str, str], float] = {}
        for slot in range(4):
            if slot == 0:
                chosen = list(entity_ids)
            else:
                k = rng.randint(2, n_entities)
                chosen = rng.sample(entity_ids, k)
            rng.shuffle(chosen)
            members: list[dict[str, object]] = [{"entity_id": eid} for eid in chosen]
            slot_vectors = {eid: vectors[eid] for eid in chosen if eid in vectors}
            cut = rng.choice((0.0, 0.15, 0.35, 0.75, 1.5))

            expected = pre_d164_hac_pieces(
                members=members,
                vectors=slot_vectors,
                distance_cut=cut,
                exclusions=exclusions,
            )
            actual_uncached = _hac_pieces(
                members=members,
                vectors=slot_vectors,
                distance_cut=cut,
                exclusions=exclusions,
            )
            actual_cached = _hac_pieces(
                members=members,
                vectors=slot_vectors,
                distance_cut=cut,
                exclusions=exclusions,
                vector_norms=batch_norms,
                pair_cosine_cache=batch_cosines,
            )
            assert actual_uncached == expected
            assert actual_cached == expected

        # Verify every cached pair cosine is bit-identical to pre_d164_cosine.
        for (left_id, right_id), cached_cos in batch_cosines.items():
            old_cos = pre_d164_cosine(vectors[left_id], vectors[right_id])
            assert struct.pack("!d", cached_cos) == struct.pack("!d", old_cos)

    # Blob above blob_cap: verify black-hole guard tightens distance_cut by 2x
    # and _decide_neighborhood matches pre_d164_hac_pieces(distance_cut=cut / 2.0).
    blob_cap = 6
    blob_members: list[dict[str, object]] = [
        {"entity_id": f"blob-{idx:03d}"} for idx in range(blob_cap + 5)
    ]
    # Construct pairs with distances ~0.30 (below cut=0.35, above tightened 0.175)
    # and one tight pair with distance ~0.05 (below tightened 0.175).
    blob_vectors: dict[str, tuple[float, ...]] = {
        "blob-000": (1.0, 0.0, 0.0),
        "blob-001": (
            0.95,
            0.3122498999,
            0.0,
        ),  # distance ~0.05 -> merges even tightened
        "blob-002": (
            0.68,
            0.7332121112,
            0.0,
        ),  # distance ~0.32 -> splits when tightened
        "blob-003": (0.68, 0.7332121112, 0.0),  # exact tie with blob-002 -> excluded
        "blob-004": (0.0, 1.0, 0.0),
        # blob-005 intentionally missing (None vector)
        "blob-006": (0.0, 0.0, 1.0),
        "blob-007": (0.0, 0.0, 0.0),  # zero vector
        "blob-008": (0.68, -0.7332121112, 0.0),
        "blob-009": (-1.0, 0.0, 0.0),
        "blob-010": (0.0, -1.0, 0.0),
    }
    blob_exclusions = frozenset({("blob-002", "blob-003")})  # block the exact-tie pair
    captured_pieces: list[tuple[tuple[dict[str, object], ...], ...]] = []

    class _ProbeClusterer(EntityClusterer):
        def _proposals(
            self,
            *,
            connection: Connection,
            deployment_id: UUID,
            pieces: tuple[tuple[dict[str, object], ...], ...],
        ) -> tuple[MergeProposal, ...]:
            del connection, deployment_id
            captured_pieces.append(pieces)
            return ()

    clusterer = _ProbeClusterer(
        engine=cast(Engine, _SingleConnEngine(_Result())),
        entity_index=cast(EntityIndexPort, object()),
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(
            auto_merge_enabled=False, distance_cut=0.35, blob_cap=blob_cap
        ),
    )
    blob_norms: dict[str, float] = {}
    blob_cosines: dict[tuple[str, str], float] = {}
    report, changed = clusterer._decide_neighborhood(
        connection=cast(Connection, _Result()),
        deployment_id=_DEPLOYMENT_ID,
        lemma="blob",
        members=blob_members,
        vectors=blob_vectors,
        exclusions=blob_exclusions,
        vector_norms=blob_norms,
        pair_cosine_cache=blob_cosines,
    )
    assert report.black_hole_tightened is True
    assert report.members == len(blob_members)
    assert changed == frozenset()
    assert len(captured_pieces) == 1
    expected_blob_pieces = pre_d164_hac_pieces(
        members=blob_members,
        vectors=blob_vectors,
        distance_cut=0.35 / 2.0,
        exclusions=blob_exclusions,
    )
    assert captured_pieces[0] == expected_blob_pieces
    # Confirm blob-000 & blob-001 merged while excluded tie (blob-002, blob-003) stayed split.
    piece_id_sets = [
        {str(m["entity_id"]) for m in piece} for piece in captured_pieces[0]
    ]
    assert {"blob-000", "blob-001"} in piece_id_sets
    assert {"blob-002"} in piece_id_sets
    assert {"blob-003"} in piece_id_sets
    assert {"blob-005"} in piece_id_sets
