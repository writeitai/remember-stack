"""D99/D164 convergence lock policy without a PostgreSQL fixture."""

from contextlib import AbstractContextManager
from contextlib import nullcontext
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.model import ClusterConfig
from rememberstack.model import NeighborhoodReport
from rememberstack.ports.p1_index import EntityIndexPort
from rememberstack.spine.clustering import _identity_epoch_lock
from rememberstack.spine.clustering import EntityClusterer
from rememberstack.spine.profile_refresher import attest_profile_entities_batch

_DEPLOYMENT_ID = UUID("c0000000-0000-0000-0000-000000000001")
_ENTITY_ID = UUID("c0000000-0000-0000-0000-000000000010")


class _EmptyResult:
    """Minimal empty SQL result for the early-return convergence path."""

    def mappings(self) -> "_EmptyResult":
        """Return self for SQLAlchemy mappings().all() or iteration."""
        return self

    def all(self) -> list[object]:
        """Return no rows."""
        return []

    def __iter__(self) -> object:
        """Return an empty iterator."""
        return iter(())


class _ScalarResult:
    """Scalar iterable result for scripted alias lemmas."""

    def __init__(self, values: tuple[object, ...]) -> None:
        """Store the scripted scalar values."""
        self._values = values

    def scalars(self) -> tuple[object, ...]:
        """Return the scripted scalar values."""
        return self._values


class _RowsResult:
    """Tuple-row result for batch try-lock or closure queries."""

    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        """Store the scripted tuple rows."""
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        """Return the scripted rows."""
        return list(self._rows)


class _RecordingConnection:
    """Record SQL strings while returning scripted lemmas and an empty gather result."""

    def __init__(
        self, *, lemmas: tuple[str, ...] = ("Caroline",), try_lock_acquired: bool = True
    ) -> None:
        """Start with no executed statements."""
        self._lemmas = lemmas
        self._try_lock_acquired = try_lock_acquired
        self.executions: list[tuple[str, dict[str, object]]] = []

    def execute(self, statement: object, parameters: object = None) -> object:
        """Record one statement and return the scripted result."""
        sql = str(statement)
        params = cast(dict[str, object], parameters or {})
        self.executions.append((sql, params))
        if "SELECT DISTINCT normalized_lemma" in sql:
            return _ScalarResult(self._lemmas)
        if "pg_try_advisory_xact_lock" in sql:
            keys = cast(list[str], params["keys"])
            return _RowsResult([(key, self._try_lock_acquired) for key in keys])
        return _EmptyResult()


class _RecordingEngine:
    """Expose one recording connection through the Engine connect/begin contracts."""

    def __init__(self) -> None:
        """Create the shared recording connection."""
        self.connection = _RecordingConnection()

    def connect(self) -> AbstractContextManager[_RecordingConnection]:
        """Open a no-op connection context around the recording connection."""
        return nullcontext(self.connection)

    def begin(self) -> AbstractContextManager[_RecordingConnection]:
        """Open a no-op transaction context around the recording connection."""
        return nullcontext(self.connection)


class _UnusedEntityIndex:
    """Entity index double for a convergence path with no gathered members."""

    def entity_vectors(
        self, *, deployment_id: str, entity_ids: tuple[str, ...]
    ) -> dict[str, tuple[float, ...]]:
        """Return no vectors; the early-return path never calls this method."""
        del deployment_id, entity_ids
        return {}


@pytest.mark.parametrize(
    ("auto_merge_enabled", "shared_expected"), ((False, True), (True, False))
)
def test_recluster_executes_lock_selected_by_mutation_policy(
    *, auto_merge_enabled: bool, shared_expected: bool
) -> None:
    """The public convergence call site must pass its actual mutation policy."""
    engine = _RecordingEngine()
    clusterer = EntityClusterer(
        engine=cast(Engine, engine),
        entity_index=cast(EntityIndexPort, _UnusedEntityIndex()),
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(auto_merge_enabled=auto_merge_enabled),
    )

    clusterer.recluster_entities(deployment_id=_DEPLOYMENT_ID, entity_ids=(_ENTITY_ID,))

    selected = next(
        statement
        for statement, parameters in engine.connection.executions
        if parameters.get("key") == f"{_DEPLOYMENT_ID}:identity-epoch"
    )
    assert ("pg_advisory_xact_lock_shared" in selected) is shared_expected


@pytest.mark.parametrize(
    ("auto_merge_enabled", "try_lock_expected"), ((False, True), (True, False))
)
def test_recluster_entities_lock_matches_mutation_policy(
    *, auto_merge_enabled: bool, try_lock_expected: bool
) -> None:
    """Proposal nomination coalesces while mutation keeps global serialization."""
    engine = _RecordingEngine()
    clusterer = EntityClusterer(
        engine=cast(Engine, engine),
        entity_index=cast(EntityIndexPort, _UnusedEntityIndex()),
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(auto_merge_enabled=auto_merge_enabled),
    )

    clusterer.recluster_entities(deployment_id=_DEPLOYMENT_ID, entity_ids=(_ENTITY_ID,))

    # Execution 0 loads entity lemmas; execution 1 pins similarity threshold;
    # execution 2 acquires the neighborhood lock.
    statement, parameters = engine.connection.executions[2]
    assert ("pg_try_advisory_xact_lock" in statement) is try_lock_expected
    if try_lock_expected:
        assert parameters["keys"] == [f"{_DEPLOYMENT_ID}:cluster:caroline"]
    else:
        assert parameters["key"] == f"{_DEPLOYMENT_ID}:cluster"


def test_busy_proposal_neighborhood_is_coalesced_before_gather() -> None:
    """A duplicate proposal nomination exits after its nonblocking lemma lock."""
    engine = _RecordingEngine()
    engine.connection = _RecordingConnection(try_lock_acquired=False)
    clusterer = EntityClusterer(
        engine=cast(Engine, engine),
        entity_index=cast(EntityIndexPort, _UnusedEntityIndex()),
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(auto_merge_enabled=False),
    )

    reports = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(_ENTITY_ID,)
    )

    assert reports == (NeighborhoodReport(members=0),)
    # Only lemma lookup, threshold pin, and batch try-lock executed — no
    # identity-epoch lock and no neighborhood gather.
    assert len(engine.connection.executions) == 3
    assert not any(
        "identity-epoch" in str(params) or "input_lemmas" in sql
        for sql, params in engine.connection.executions
    )


def test_proposal_only_convergence_uses_shared_identity_epoch_lock() -> None:
    """Review proposal generation must not block ordinary shared identity work."""
    statement = _identity_epoch_lock(auto_merge_enabled=False)

    assert "pg_advisory_xact_lock_shared" in str(statement)


def test_automatic_merge_convergence_keeps_exclusive_identity_epoch_lock() -> None:
    """A convergence pass that may merge or split must retain exclusive authority."""
    statement = _identity_epoch_lock(auto_merge_enabled=True)

    assert "pg_advisory_xact_lock_shared" not in str(statement)
    assert "pg_advisory_xact_lock(" in str(statement)


class _ClosureConnection:
    """Script batched closure membership and record observation advisory-lock order."""

    def __init__(
        self,
        *,
        closures: dict[UUID, tuple[UUID, ...]],
        busy_member_id: UUID | None = None,
    ) -> None:
        """Bind closures and start with no recorded observation locks."""
        self._closures = closures
        self._busy_member_id = busy_member_id
        self.observation_lock_keys: list[str] = []

    def execute(self, statement: object, parameters: object) -> object:
        """Serve batched closure/entity reads and record observation locks."""
        values = cast(dict[str, object], parameters)
        sql = str(statement)
        if "members(profile_entity_id" in sql:
            requested = cast(list[UUID], values["entity_ids"])
            rows: list[tuple[object, ...]] = [
                (entity_id, member_id)
                for entity_id in requested
                for member_id in self._closures.get(entity_id, ())
            ]
            return _RowsResult(rows)
        if "pg_try_advisory_xact_lock" in sql:
            keys = cast(list[str], values["keys"])
            self.observation_lock_keys.extend(keys)
            busy_key = f"{_DEPLOYMENT_ID}:obs:{self._busy_member_id}"
            return _RowsResult([(key, key != busy_key) for key in keys])
        if "pg_advisory_xact_lock(hashtextextended(lock_key" in sql:
            keys = cast(list[str], values["keys"])
            self.observation_lock_keys.extend(keys)
            return _EmptyResult()
        if "FROM entities" in sql:
            return _EmptyResult()
        return _EmptyResult()


def test_profile_attestation_prelocks_union_of_closures_in_global_order() -> None:
    """Overlapping merged closures cannot acquire observation locks out of order."""
    first = UUID("00000000-0000-0000-0000-000000000001")
    middle = UUID("00000000-0000-0000-0000-000000000002")
    root = UUID("00000000-0000-0000-0000-000000000005")
    connection = _ClosureConnection(
        closures={middle: (middle,), root: (first, middle, root)}
    )

    attestation = attest_profile_entities_batch(
        connection=cast(Connection, connection),
        deployment_id=_DEPLOYMENT_ID,
        slot_entity_ids={0: (root, middle)},
        wait_for_locks=True,
    )

    assert attestation.surviving_slot_indices == frozenset({0})
    assert attestation.current_profile_ids == frozenset()
    assert connection.observation_lock_keys == [
        f"{_DEPLOYMENT_ID}:obs:{first}",
        f"{_DEPLOYMENT_ID}:obs:{middle}",
        f"{_DEPLOYMENT_ID}:obs:{root}",
    ]


def test_proposal_attestation_skips_busy_member_without_waiting() -> None:
    """A proposal-only pass defers only busy slots while keeping uncontended ones."""
    first = UUID("00000000-0000-0000-0000-000000000001")
    busy = UUID("00000000-0000-0000-0000-000000000002")
    later = UUID("00000000-0000-0000-0000-000000000003")
    free = UUID("00000000-0000-0000-0000-000000000004")
    connection = _ClosureConnection(
        closures={first: (first, busy, later), free: (free,)}, busy_member_id=busy
    )

    attestation = attest_profile_entities_batch(
        connection=cast(Connection, connection),
        deployment_id=_DEPLOYMENT_ID,
        slot_entity_ids={0: (first,), 1: (free,)},
        wait_for_locks=False,
    )

    assert attestation.surviving_slot_indices == frozenset({1})
    assert attestation.current_profile_ids == frozenset()
    assert connection.observation_lock_keys == [
        f"{_DEPLOYMENT_ID}:obs:{first}",
        f"{_DEPLOYMENT_ID}:obs:{busy}",
        f"{_DEPLOYMENT_ID}:obs:{later}",
        f"{_DEPLOYMENT_ID}:obs:{free}",
    ]
