"""WP-2.2 acceptance: order-independent neighborhood re-decision + un-merge replay."""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.model import ClusterConfig
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import MergeProposal
from rememberstack.model import UnmergeError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityClusterer
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.profile_refresher import attest_profile_entities_batch
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("c0000000-0000-0000-0000-000000000001")

# R. Klein is close enough to BOTH Kleins to bad-attach when only one is
# present (distance to Rachel ~0.327, to Robert ~0.26, cut 0.35) but closer
# to Robert — the exact greedy-attachment hazard registries §6 describes.
_VECTORS: dict[str, tuple[float, ...]] = {
    "Robert Klein": (1.0, 0.0),
    "R. Klein": (0.74, 0.673),
    "Rachel Klein": (0.0, 1.0),
}
_CUT = 0.35


class _ScriptedEntityIndex:
    """A dict-backed EntityIndexPort double with prescribed profile vectors."""

    def __init__(self) -> None:
        """Start empty; upserts register vectors by entity id."""
        self._vectors: dict[str, tuple[float, ...]] = {}
        self._names: dict[str, str] = {}

    def seed(self, *, entity_id: UUID, canonical_name: str) -> None:
        """Register one scripted vector by canonical name."""
        self._vectors[str(entity_id)] = _VECTORS[canonical_name]

    def discard(self, *, entity_id: UUID) -> None:
        """Remove one profile vector to simulate an absorbed-row cache clear."""
        self._vectors.pop(str(entity_id), None)

    def entity_vectors(
        self, *, deployment_id: str, entity_ids: tuple[str, ...]
    ) -> dict[str, tuple[float, ...]]:
        """Vectors for the requested ids (absent ids omitted)."""
        del deployment_id
        return {
            entity_id: self._vectors[entity_id]
            for entity_id in entity_ids
            if entity_id in self._vectors
        }


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL integration engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for real PostgreSQL cluster proofs"
        )
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def bootstrapped_deployment(database_engine: Engine) -> None:
    """A fresh deployment per proof."""
    with database_engine.begin() as connection:
        for table in (
            "merge_events",
            "review_queue",
            "resolution_decisions",
            "mentions",
            "aliases",
        ):
            connection.execute(statement=text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(statement=text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="cluster-test",
            name="Clustering proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def _arrive(*, engine: Engine, index: _ScriptedEntityIndex, name: str) -> UUID:
    """One mention arrives: mint its entity + alias and index its profile."""
    entity_id = uuid4()
    lemma = normalized_lemma(surface=name)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name)"
                " VALUES (:e, :d, :n, :l)"
            ),
            {"e": entity_id, "d": _DEPLOYMENT_ID, "n": name, "l": lemma},
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:a, :d, :e, :n, :l, 'llm_canonical')"
            ),
            {"a": uuid4(), "d": _DEPLOYMENT_ID, "e": entity_id, "n": name, "l": lemma},
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation, :deployment, :entity, :statement, 1,"
                " 'cluster-test')"
            ),
            {
                "observation": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "entity": entity_id,
                "statement": f"{name} profile evidence",
            },
        )
    EntityProfileRefresher(
        engine=engine,
        model_provider=FakeModelProvider(),
        embedding_model="cluster-profile-test",
    ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=entity_id)
    index.seed(entity_id=entity_id, canonical_name=name)
    return entity_id


def _partition(*, engine: Engine) -> frozenset[frozenset[str]]:
    """The grouping of surfaces by survivor root (redirects followed)."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                """
                WITH RECURSIVE roots AS (
                    SELECT entity_id, canonical_name, merged_into,
                           entity_id AS root
                    FROM entities WHERE status = 'active'
                    UNION ALL
                    SELECT e.entity_id, e.canonical_name, e.merged_into, r.root
                    FROM entities e
                    JOIN roots r ON e.merged_into = r.entity_id
                    WHERE e.status = 'merged'
                )
                SELECT root, canonical_name FROM roots
                """
            )
        ).all()
    groups: dict[str, set[str]] = {}
    for root, name in rows:
        groups.setdefault(str(root), set()).add(name)
    return frozenset(frozenset(group) for group in groups.values())


def _clusterer(
    *, engine: Engine, index: _ScriptedEntityIndex, **overrides: object
) -> EntityClusterer:
    """One composed clusterer with test config."""
    return EntityClusterer(
        engine=engine,
        entity_index=index,
        profile_refresher=EntityProfileRefresher(
            engine=engine,
            model_provider=FakeModelProvider(),
            embedding_model="cluster-profile-test",
        ),
        config=ClusterConfig(auto_merge_enabled=True, **overrides),  # type: ignore[arg-type]
    )


def test_grouping_is_independent_of_arrival_order(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """The Klein scenario (registries §6): joint neighborhood re-decision
    yields the same partition no matter the arrival order."""
    partitions: list[frozenset[frozenset[str]]] = []
    for order in (
        ("Rachel Klein", "R. Klein", "Robert Klein"),
        ("Robert Klein", "R. Klein", "Rachel Klein"),
    ):
        with database_engine.begin() as connection:
            for table in (
                "merge_events",
                "resolution_decisions",
                "aliases",
                "observations",
            ):
                connection.execute(text(f"TRUNCATE TABLE {table} CASCADE"))
            connection.execute(
                text("DELETE FROM entities WHERE deployment_id = :d"),
                {"d": _DEPLOYMENT_ID},
            )
        index = _ScriptedEntityIndex()
        clusterer = _clusterer(engine=database_engine, index=index, distance_cut=_CUT)
        for step, name in enumerate(order):
            entity_id = _arrive(engine=database_engine, index=index, name=name)
            clusterer.recluster_entities(
                deployment_id=_DEPLOYMENT_ID, entity_ids=(entity_id,)
            )
            if order[0] == "Rachel Klein" and step == 1:
                # the greedy hazard is REAL in this order: with Robert absent,
                # R. Klein attaches to Rachel — the joint re-decision must
                # move it when Robert arrives (the whole point of nDR):
                with database_engine.connect() as connection:
                    merged_now = connection.execute(
                        text("SELECT count(*) FROM entities WHERE status='merged'")
                    ).scalar_one()
                assert merged_now == 1
        partitions.append(_partition(engine=database_engine))

    assert partitions[0] == partitions[1]
    assert frozenset({"Robert Klein", "R. Klein"}) in partitions[0]
    assert frozenset({"Rachel Klein"}) in partitions[0]


def test_resolution_exclusion_is_a_clustering_cannot_link(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """A resolver T4 non-match cannot be re-glued by profile-space HAC."""
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(engine=database_engine, index=index, distance_cut=_CUT)
    robert = _arrive(engine=database_engine, index=index, name="Robert Klein")
    variant = _arrive(engine=database_engine, index=index, name="R. Klein")
    low, high = sorted((robert, variant), key=lambda entity_id: entity_id.int)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                " entity_id_high, reason, created_by, basis, is_effective,"
                " source_decision_id, source_resolver_version) VALUES"
                " (:deployment, :low, :high, 't4-no-match:test', 'auto',"
                " 'supported_different', true, :decision, 'resolver-test')"
            ),
            {
                "deployment": _DEPLOYMENT_ID,
                "low": low,
                "high": high,
                "decision": uuid4(),
            },
        )

    (report,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(variant,)
    )

    assert report.members == 2
    assert report.merged == ()
    assert report.queued_for_review == 0
    assert _partition(engine=database_engine) == frozenset(
        {frozenset({"Robert Klein"}), frozenset({"R. Klein"})}
    )


def test_recluster_entities_nominates_distinct_touched_aliases(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """Profile publication reaches the bounded neighborhood entrypoint."""
    del bootstrapped_deployment
    index = _ScriptedEntityIndex()
    clusterer = EntityClusterer(
        engine=database_engine,
        entity_index=index,
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(),
    )
    entity_id = _arrive(engine=database_engine, index=index, name="Robert Klein")

    reports = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(entity_id, entity_id)
    )

    assert len(reports) == 1
    assert reports[0].members == 1


def test_legacy_binary_exclusion_does_not_block_convergence(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """D99 migration evidence has no cannot-link authority."""
    del bootstrapped_deployment
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(engine=database_engine, index=index, distance_cut=_CUT)
    robert = _arrive(engine=database_engine, index=index, name="Robert Klein")
    variant = _arrive(engine=database_engine, index=index, name="R. Klein")
    low, high = sorted((robert, variant), key=lambda entity_id: entity_id.int)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                " entity_id_high, reason, created_by, basis, is_effective) VALUES"
                " (:deployment, :low, :high, 'pre-d99', 'auto',"
                " 'legacy_binary', false)"
            ),
            {"deployment": _DEPLOYMENT_ID, "low": low, "high": high},
        )

    (report,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(variant,)
    )

    assert len(report.merged) == 1
    assert _partition(engine=database_engine) == frozenset(
        {frozenset({"Robert Klein", "R. Klein"})}
    )


def test_merge_is_reversible_by_snapshot_replay(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """Un-merge (D21): the redirect is removed, the reversal event is
    appended and linked, and a second reversal is refused."""
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(engine=database_engine, index=index, distance_cut=_CUT)
    robert = _arrive(engine=database_engine, index=index, name="Robert Klein")
    variant = _arrive(engine=database_engine, index=index, name="R. Klein")
    # Give both entities a live mention before clustering. This makes the proof
    # independent of which one the deterministic merge elects as survivor.
    doc_id = uuid4()
    mention_by_entity = {robert: uuid4(), variant: uuid4()}
    decision_by_entity = {robert: uuid4(), variant: uuid4()}
    surface_by_entity = {robert: "Robert Klein", variant: "R. Klein"}
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                " source_ref) VALUES (:doc, :deployment, 'upload', :source)"
            ),
            {
                "doc": doc_id,
                "deployment": _DEPLOYMENT_ID,
                "source": f"unmerge-{doc_id}",
            },
        )
        for entity_id, mention_id in mention_by_entity.items():
            surface = surface_by_entity[entity_id]
            connection.execute(
                text(
                    "INSERT INTO mentions (mention_id, deployment_id, surface_form,"
                    " normalized_lemma, canonical_name_form, doc_id)"
                    " VALUES (:mention, :deployment, :surface, :lemma,"
                    " :surface, :doc)"
                ),
                {
                    "mention": mention_id,
                    "deployment": _DEPLOYMENT_ID,
                    "surface": surface,
                    "lemma": normalized_lemma(surface=surface),
                    "doc": doc_id,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO resolution_decisions (decision_id, deployment_id,"
                    " mention_id, entity_id, method, confidence, resolver_version)"
                    " VALUES (:decision, :deployment, :mention, :entity,"
                    " 'T0', 1.0, 'test')"
                ),
                {
                    "decision": decision_by_entity[entity_id],
                    "deployment": _DEPLOYMENT_ID,
                    "mention": mention_id,
                    "entity": entity_id,
                },
            )
    (report,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(variant,)
    )
    (merge_id,) = report.merged
    with database_engine.connect() as connection:
        survivor, absorbed = connection.execute(
            text(
                "SELECT survivor_id, absorbed_id FROM merge_events"
                " WHERE merge_id = :merge"
            ),
            {"merge": merge_id},
        ).one()

    # Post-merge, a newer decision re-points the absorbed mention at the survivor.
    absorbed_mention = mention_by_entity[absorbed]
    supersessor = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO resolution_decisions (decision_id, deployment_id,"
                " mention_id, entity_id, method, confidence, resolver_version)"
                " VALUES (:i, :d, :m, :e, 'T0', 1.0, 'test')"
            ),
            {
                "i": supersessor,
                "d": _DEPLOYMENT_ID,
                "m": absorbed_mention,
                "e": survivor,
            },
        )
        connection.execute(
            text(
                "UPDATE resolution_decisions SET superseded_by = :s"
                " WHERE decision_id = :i"
            ),
            {"s": supersessor, "i": decision_by_entity[absorbed]},
        )

    assert absorbed in (robert, variant)

    reversal = clusterer.unmerge(deployment_id=_DEPLOYMENT_ID, merge_id=merge_id)
    with database_engine.connect() as connection:
        statuses = connection.execute(
            text(
                "SELECT count(*) FROM entities WHERE status = 'active'"
                " AND deployment_id = :d"
            ),
            {"d": _DEPLOYMENT_ID},
        ).scalar_one()
        original = (
            connection.execute(
                text(
                    "SELECT reversed_by, pre_merge_membership_snapshot"
                    " FROM merge_events WHERE merge_id = :m"
                ),
                {"m": merge_id},
            )
            .mappings()
            .one()
        )
    assert statuses == 2  # both Kleins active again
    assert original["reversed_by"] == reversal
    # snapshot REPLAY (Codex review): the mention's live decision points at
    # the restored entity again, the survivor-era decision superseded:
    with database_engine.connect() as connection:
        live_entity = connection.execute(
            text(
                "SELECT entity_id FROM resolution_decisions"
                " WHERE mention_id = :m AND superseded_by IS NULL"
            ),
            {"m": absorbed_mention},
        ).scalar_one()
        binding_entity = connection.execute(
            text(
                "SELECT entity_id FROM document_entity_bindings"
                " WHERE deployment_id = :deployment AND doc_id = :doc"
                " AND canonical_lemma = :lemma"
            ),
            {
                "deployment": _DEPLOYMENT_ID,
                "doc": doc_id,
                "lemma": normalized_lemma(surface=surface_by_entity[absorbed]),
            },
        ).scalar_one()
    assert live_entity == absorbed
    assert binding_entity == live_entity

    with pytest.raises(UnmergeError):
        clusterer.unmerge(deployment_id=_DEPLOYMENT_ID, merge_id=merge_id)


def test_high_blast_radius_routes_to_review_never_auto(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """The blast-radius rule (D24): above the cap the merge queues for human
    review ranked by expected impact — hubs never auto-merge."""
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(
        engine=database_engine, index=index, blast_radius_cap=1, distance_cut=_CUT
    )
    robert = _arrive(engine=database_engine, index=index, name="Robert Klein")
    variant = _arrive(engine=database_engine, index=index, name="R. Klein")
    with database_engine.begin() as connection:  # a hub by the CACHES
        connection.execute(
            text(
                "UPDATE entities SET mention_count = 2, graph_degree = 3"
                " WHERE entity_id = :e"
            ),
            {"e": robert},
        )
    (report,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(variant,)
    )
    assert report.merged == ()
    assert report.queued_for_review == 1
    with database_engine.connect() as connection:
        review = (
            connection.execute(
                text(
                    "SELECT item_kind, status, expected_impact, blast_radius"
                    " FROM review_queue"
                )
            )
            .mappings()
            .one()
        )
        merged = connection.execute(
            text("SELECT count(*) FROM entities WHERE status = 'merged'")
        ).scalar_one()
    assert review["item_kind"] == "merge_cluster"
    assert review["status"] == "pending"
    assert review["expected_impact"] == pytest.approx(review["blast_radius"] * 0.5)
    assert merged == 0


def test_uncalibrated_profile_space_routes_every_merge_to_review(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """The default cut is inert until a measured profile-space opt-in exists."""
    index = _ScriptedEntityIndex()
    profile_refresher = RecordingProfileRefresher()
    clusterer = EntityClusterer(
        engine=database_engine,
        entity_index=index,
        profile_refresher=profile_refresher,
        config=ClusterConfig(distance_cut=_CUT),
    )
    _arrive(engine=database_engine, index=index, name="Robert Klein")
    variant = _arrive(engine=database_engine, index=index, name="R. Klein")

    (report,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(variant,)
    )

    assert report.merged == ()
    assert report.queued_for_review == 1
    assert profile_refresher.entity_ids == []


def test_merge_review_replay_is_deterministically_deduplicated(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """D99: the same live roots and config produce one pending proposal."""
    index = _ScriptedEntityIndex()
    clusterer = EntityClusterer(
        engine=database_engine,
        entity_index=index,
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(distance_cut=_CUT),
    )
    _arrive(engine=database_engine, index=index, name="Robert Klein")
    variant = _arrive(engine=database_engine, index=index, name="R. Klein")

    (first,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(variant,)
    )
    (second,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(variant,)
    )

    assert first.queued_for_review == 1
    assert second.queued_for_review == 0
    with database_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT review_id, candidate FROM review_queue"
                " WHERE item_kind = 'merge_cluster' AND status = 'pending'"
            )
        ).all()
    assert len(rows) == 1
    assert len(rows[0][1]["cluster_config_fingerprint"]) == 64


def test_superseded_review_reopens_when_its_member_set_returns(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """A changed pocket never cancels its only live replacement proposal."""
    del bootstrapped_deployment
    clusterer = EntityClusterer(
        engine=database_engine,
        entity_index=_ScriptedEntityIndex(),
        profile_refresher=RecordingProfileRefresher(),
        config=ClusterConfig(),
    )
    first, second, third = uuid4(), uuid4(), uuid4()
    pair = MergeProposal(
        survivor_id=first, absorbed_ids=(second,), blast_radius=2, mean_distance=0.1
    )
    expanded = MergeProposal(
        survivor_id=first,
        absorbed_ids=(second, third),
        blast_radius=3,
        mean_distance=0.1,
    )

    with database_engine.begin() as connection:
        assert clusterer._queue_for_review(  # noqa: SLF001 - transaction proof
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            proposal=pair,
            trigger_lemma="caroline",
        )
        assert clusterer._queue_for_review(  # noqa: SLF001 - transaction proof
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            proposal=expanded,
            trigger_lemma="caroline",
        )
        assert clusterer._queue_for_review(  # noqa: SLF001 - transaction proof
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            proposal=pair,
            trigger_lemma="caroline",
        )

    with database_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT status::text, candidate FROM review_queue"
                " ORDER BY created_at, review_id"
            )
        ).all()
    pending = [candidate for status, candidate in rows if status == "pending"]
    assert len(pending) == 1
    assert set(pending[0]["absorbed_ids"]) == {str(second)}


def test_missing_absorbed_profile_never_authorizes_an_automatic_unmerge(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """A cleared absorbed-row vector is ambiguity, not split evidence."""
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(engine=database_engine, index=index, distance_cut=_CUT)
    survivor = _arrive(engine=database_engine, index=index, name="Robert Klein")
    absorbed = _arrive(engine=database_engine, index=index, name="R. Klein")
    (first,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(absorbed,)
    )
    assert first.merged
    index.discard(entity_id=absorbed)

    (second,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(absorbed,)
    )

    assert second.merged == ()
    with database_engine.connect() as connection:
        states = {
            entity_id: (str(status), merged_into)
            for entity_id, status, merged_into in connection.execute(
                text(
                    "SELECT entity_id, status::text, merged_into FROM entities"
                    " WHERE entity_id = ANY(:entity_ids)"
                ),
                {"entity_ids": [survivor, absorbed]},
            )
        }
    assert states[survivor] == ("active", None)
    assert states[absorbed] == ("merged", survivor)


def test_missing_survivor_profile_never_authorizes_an_automatic_unmerge(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """A member vector cannot split when its live root vector is unavailable."""
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(engine=database_engine, index=index, distance_cut=_CUT)
    survivor = _arrive(engine=database_engine, index=index, name="Robert Klein")
    absorbed = _arrive(engine=database_engine, index=index, name="R. Klein")
    (first,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(absorbed,)
    )
    assert first.merged
    index.discard(entity_id=survivor)

    (second,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(absorbed,)
    )

    assert second.merged == ()
    with database_engine.connect() as connection:
        status, merged_into = connection.execute(
            text(
                "SELECT status::text, merged_into FROM entities"
                " WHERE entity_id = :entity"
            ),
            {"entity": absorbed},
        ).one()
    assert (status, merged_into) == ("merged", survivor)


def test_stale_profile_never_authorizes_clustering(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """Exact current-input attestation excludes a stale indexed vector."""
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(engine=database_engine, index=index, distance_cut=_CUT)
    _arrive(engine=database_engine, index=index, name="Robert Klein")
    stale = _arrive(engine=database_engine, index=index, name="R. Klein")
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE observations SET statement = 'R. Klein changed profile',"
                " updated_at = now() WHERE subject_entity_id = :entity"
            ),
            {"entity": stale},
        )

    (report,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(stale,)
    )

    assert report.merged == ()
    assert report.queued_for_review == 0


def test_clustering_redirect_walks_are_anchored() -> None:
    """Hot identity paths never materialize the deployment-wide survivor view."""
    from rememberstack.spine import clustering

    for statement in (
        clustering._GATHER_NEIGHBORHOOD_MANY,
        clustering._SELECT_PIECE_ROOTS,
        clustering._SELECT_SURVIVOR_ROOT,
        clustering._SELECT_ENTITY_ROOT_AND_STATUS,
    ):
        sql = str(statement)
        assert "WITH RECURSIVE" in sql
        assert "v_memory_entity_survivor" not in sql


def test_clustering_attestation_preserves_caller_timeouts(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """The borrowed clustering transaction keeps its own timeout policy."""
    index = _ScriptedEntityIndex()
    entity_id = _arrive(engine=database_engine, index=index, name="Robert Klein")
    with database_engine.begin() as connection:
        connection.execute(text("SET LOCAL statement_timeout = '2min'"))
        connection.execute(
            text("SET LOCAL idle_in_transaction_session_timeout = '3min'")
        )
        attestation = attest_profile_entities_batch(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            slot_entity_ids={0: (entity_id,)},
            wait_for_locks=True,
        )
        assert attestation.surviving_slot_indices == frozenset({0})
        assert attestation.current_profile_ids == frozenset({entity_id})
        statement_timeout = connection.execute(
            text("SHOW statement_timeout")
        ).scalar_one()
        idle_timeout = connection.execute(
            text("SHOW idle_in_transaction_session_timeout")
        ).scalar_one()
    assert statement_timeout == "2min"
    assert idle_timeout == "3min"


def test_proposal_attestation_does_not_wait_for_busy_evidence_lock(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """A real PostgreSQL try-lock reports contention without blocking."""
    index = _ScriptedEntityIndex()
    entity_id = _arrive(engine=database_engine, index=index, name="Robert Klein")
    lock_key = f"{_DEPLOYMENT_ID}:obs:{entity_id}"

    with database_engine.begin() as holder:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": lock_key},
        )
        with database_engine.begin() as contender:
            contender.execute(text("SET LOCAL lock_timeout = '2s'"))
            attestation = attest_profile_entities_batch(
                connection=contender,
                deployment_id=_DEPLOYMENT_ID,
                slot_entity_ids={0: (entity_id,)},
                wait_for_locks=False,
            )
            assert attestation.surviving_slot_indices == frozenset()
            assert attestation.current_profile_ids == frozenset()


def test_black_hole_guard_tightens_the_cut(
    database_engine: Engine, bootstrapped_deployment: None
) -> None:
    """A blob over the cap raises the matching bar instead of swallowing."""
    index = _ScriptedEntityIndex()
    clusterer = _clusterer(
        engine=database_engine, index=index, blob_cap=2, distance_cut=_CUT
    )
    arrived = {
        name: _arrive(engine=database_engine, index=index, name=name)
        for name in ("Robert Klein", "R. Klein", "Rachel Klein")
    }
    (report,) = clusterer.recluster_entities(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(arrived["R. Klein"],)
    )
    assert report.black_hole_tightened
    # the tightened cut (0.175) is now ABOVE none of the pair distances
    # (~0.26 and ~0.33): the runaway blob merges nothing — the bar was
    # raised instead of swallowing the monster.
    assert report.merged == ()
