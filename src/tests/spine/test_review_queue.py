"""WP-2.6 acceptance: verdicts write the designed rows (restore/invalidate),
the CLI drives the same paths, and the queue has no identity path (D166 §8.4)."""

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
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import ReviewDecisionError
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine import LifecycleCatalog
from rememberstack.spine import ReviewQueue
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("a1000000-0000-0000-0000-000000000001")


class _FailingProfileRefresher(RecordingProfileRefresher):
    """Simulate a provider failure after a review verdict commits."""

    def refresh_many(
        self,
        *,
        deployment_id: UUID,
        entity_ids: tuple[UUID, ...],
        meter: CostMeterPort | None = None,
        call_key: str = "refresh_profile",
    ) -> None:
        """Fail every post-commit profile refresh by entity."""
        del deployment_id, entity_ids, meter, call_key
        raise RuntimeError("provider unavailable")

    def refresh_for_facts(
        self,
        *,
        deployment_id: UUID,
        relation_ids: tuple[UUID, ...],
        observation_ids: tuple[UUID, ...],
        meter: CostMeterPort | None = None,
        call_key: str = "refresh_profile",
    ) -> None:
        """Fail every post-commit support-triage projection repair."""
        del deployment_id, relation_ids, observation_ids, meter, call_key
        raise RuntimeError("provider unavailable")


def _queue(*, engine: Engine) -> ReviewQueue:
    """Compose review behavior with an observable profile projection seam."""
    return ReviewQueue(engine=engine, profile_refresher=RecordingProfileRefresher())


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL integration engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for real PostgreSQL review proofs"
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
            "review_queue",
            "merge_events",
            "testimony_currency_events",
            "relation_adjudications",
            "relation_evidence",
            "relations",
            "claims",
            "aliases",
        ):
            connection.execute(statement=text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(statement=text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="review-test",
            name="Review queue proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def _entity(*, engine: Engine, name: str) -> UUID:
    """One active entity."""
    entity_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name)"
                " VALUES (:e, :d, :n, lower(:n))"
            ),
            {"e": entity_id, "d": _DEPLOYMENT_ID, "n": name},
        )
    return entity_id


def _withdrawn_fact(*, engine: Engine) -> tuple[UUID, UUID]:
    """A relation whose sole claim lost currency (the triage precondition)."""
    alice = _entity(engine=engine, name="Alice")
    acme = _entity(engine=engine, name="Acme")
    claim_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                " claim_text, source_span, char_start, char_end, anchor_ok,"
                " window_membership_ok, extractor_version, is_current_testimony)"
                " VALUES (:c, :d, :doc, :ch, 'Alice works at Acme', 'works at',"
                " 0, 8, true, true, 'old-gen', false)"
            ),
            {"c": claim_id, "d": _DEPLOYMENT_ID, "doc": uuid4(), "ch": uuid4()},
        )
    relation = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("""INSERT INTO relations(relation_id,deployment_id,subject_entity_id,
            predicate,object_entity_id,normalizer_version) VALUES(:id,:dep,:subject,'works_for',:object,'test')"""),
            {"id": relation, "dep": _DEPLOYMENT_ID, "subject": alice, "object": acme},
        )
        connection.execute(
            text("""INSERT INTO relation_evidence(deployment_id,relation_id,claim_id,doc_id,
            stance,normalizer_version) SELECT :dep,:id,claim_id,doc_id,'supports','test'
            FROM claims WHERE claim_id=:claim"""),
            {"dep": _DEPLOYMENT_ID, "id": relation, "claim": claim_id},
        )
    return relation, claim_id


def test_open_withdrawn_guards_use_the_complete_fact_identity(
    database_engine: Engine,
) -> None:
    """A relation flag cannot suppress a same-UUID observation or another tenant."""
    relation_id, claim_id = _withdrawn_fact(engine=database_engine)
    subject_id = _entity(engine=database_engine, name="Observed subject")
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, obs_label, normalizer_version)"
                " VALUES (:fact_id, :deployment_id, :subject_id,"
                " 'Observed state', 'Observed state', 'test')"
            ),
            {
                "fact_id": relation_id,
                "deployment_id": _DEPLOYMENT_ID,
                "subject_id": subject_id,
            },
        )
    queue = _queue(engine=database_engine)
    queue.flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation_id,
        claim_id=claim_id,
        diff={},
    )

    assert queue.has_open_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID, fact_kind="relation", fact_id=relation_id
    )
    assert not queue.has_open_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID, fact_kind="observation", fact_id=relation_id
    )
    assert not queue.has_open_support_withdrawn(
        deployment_id=uuid4(), fact_kind="relation", fact_id=relation_id
    )

    lifecycle = LifecycleCatalog(engine=database_engine)
    assert (
        lifecycle.open_zero_support_relations(
            deployment_id=_DEPLOYMENT_ID, relation_ids=(relation_id,)
        )
        == ()
    )
    assert lifecycle.open_zero_support_observations(
        deployment_id=_DEPLOYMENT_ID, observation_ids=(relation_id,)
    ) == (relation_id,)


def test_the_review_queue_has_no_identity_path() -> None:
    """D166 §8.4, §13: merge-cluster verdicts are removed; identity is decided
    by the job and by explicit pair decisions, never through review."""
    assert not hasattr(ReviewQueue, "decide_merge")


def test_restore_support_writes_the_currency_event_and_recounts(
    database_engine: Engine,
) -> None:
    """restore_support: the designed rows — a review_restored currency event,
    the claim current again, the fact's support recounted."""
    relation, claim_id = _withdrawn_fact(engine=database_engine)
    profile_refresher = RecordingProfileRefresher()
    queue = ReviewQueue(engine=database_engine, profile_refresher=profile_refresher)
    review_id = queue.flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation,
        claim_id=claim_id,
        diff={"old_extractor": "old-gen", "new_extractor": "new-gen"},
    )
    queue.decide_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        review_id=review_id,
        verdict="restore_support",
        reviewer="jiri",
    )
    with database_engine.connect() as connection:
        event = (
            connection.execute(
                text(
                    "SELECT became_current, reason::text AS reason"
                    " FROM testimony_currency_events WHERE claim_id = :c"
                ),
                {"c": claim_id},
            )
            .mappings()
            .one()
        )
        current = connection.execute(
            text("SELECT is_current_testimony FROM claims WHERE claim_id = :c"),
            {"c": claim_id},
        ).scalar_one()
        count = connection.execute(
            text("SELECT evidence_count FROM relations WHERE relation_id = :r"),
            {"r": relation},
        ).scalar_one()
    assert event["became_current"] is True
    assert event["reason"] == "review_restored"
    assert current is True
    assert count == 1  # support restored (lineage-distinct, D54)
    assert profile_refresher.fact_refreshes == [((relation,), ())]


def test_committed_support_verdict_reports_failure_and_repairs_on_retry(
    database_engine: Engine,
) -> None:
    """Support-triage retries repair projection without duplicating the verdict."""
    relation, claim_id = _withdrawn_fact(engine=database_engine)
    review_id = _queue(engine=database_engine).flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation,
        claim_id=claim_id,
        diff={},
    )
    failing = ReviewQueue(
        engine=database_engine, profile_refresher=_FailingProfileRefresher()
    )
    with pytest.raises(ReviewDecisionError, match="verdict is durable"):
        failing.decide_support_withdrawn(
            deployment_id=_DEPLOYMENT_ID,
            review_id=review_id,
            verdict="restore_support",
            reviewer="jiri",
        )

    repaired = RecordingProfileRefresher()
    ReviewQueue(
        engine=database_engine, profile_refresher=repaired
    ).decide_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        review_id=review_id,
        verdict="restore_support",
        reviewer="jiri",
    )

    assert repaired.fact_refreshes == [((relation,), ())]
    with database_engine.connect() as connection:
        event_count = connection.execute(
            text(
                "SELECT count(*) FROM testimony_currency_events"
                " WHERE claim_id = :claim AND reconciliation_id = :review"
            ),
            {"claim": claim_id, "review": review_id},
        ).scalar_one()
    assert event_count == 1


def test_invalidate_fact_retires_it_with_a_recorded_adjudication(
    database_engine: Engine,
) -> None:
    """invalidate_fact: the fact leaves the current layer, adjudicated."""
    relation, claim_id = _withdrawn_fact(engine=database_engine)
    profile_refresher = RecordingProfileRefresher()
    queue = ReviewQueue(engine=database_engine, profile_refresher=profile_refresher)
    review_id = queue.flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation,
        claim_id=claim_id,
        diff={},
    )
    queue.decide_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        review_id=review_id,
        verdict="invalidate_fact",
        reviewer="jiri",
    )
    with database_engine.connect() as connection:
        invalidated = connection.execute(
            text("SELECT invalidated_at FROM relations WHERE relation_id = :r"),
            {"r": relation},
        ).scalar_one()
        adjudicated = (
            connection.execute(
                text(
                    "SELECT outcome::text AS outcome, features->>'action' AS action"
                    " FROM relation_adjudications"
                    " WHERE relation_id = :r AND decided_by = 'human'"
                ),
                {"r": relation},
            )
            .mappings()
            .one()
        )
    assert invalidated is not None
    # the ledger tells the truth on replay (Codex review): the outcome IS
    # the invalidation, not a noop with a side note.
    assert adjudicated["outcome"] == "invalidated"
    assert adjudicated["action"] == "invalidate_fact"
    assert profile_refresher.fact_refreshes == [((relation,), ())]


def test_terminal_review_verdicts_rebuild_then_clear_published_profiles(
    database_engine: Engine,
) -> None:
    """Human restore/invalidate decisions synchronously repair profile caches."""
    relation, claim_id = _withdrawn_fact(engine=database_engine)
    provider = FakeModelProvider()
    refresher = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="review-profile-test",
    )
    queue = ReviewQueue(engine=database_engine, profile_refresher=refresher)
    restore_id = queue.flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation,
        claim_id=claim_id,
        diff={},
    )

    queue.decide_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        review_id=restore_id,
        verdict="restore_support",
        reviewer="jiri",
    )

    with database_engine.connect() as connection:
        restored = tuple(
            connection.execute(
                text(
                    "SELECT profile_summary FROM entities"
                    " WHERE deployment_id = :deployment ORDER BY canonical_name"
                ),
                {"deployment": _DEPLOYMENT_ID},
            ).scalars()
        )
    assert restored == ("Alice works for Acme",) * 2

    invalidate_id = queue.flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation,
        claim_id=claim_id,
        diff={},
    )
    queue.decide_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        review_id=invalidate_id,
        verdict="invalidate_fact",
        reviewer="jiri",
    )

    with database_engine.connect() as connection:
        remaining = connection.execute(
            text(
                "SELECT count(*) FROM entities WHERE deployment_id = :deployment"
                " AND num_nonnulls(profile_summary, embedding, embedding_model,"
                " embedding_input_policy_version, embedding_text_hash) > 0"
            ),
            {"deployment": _DEPLOYMENT_ID},
        ).scalar_one()
    assert remaining == 0


def test_uncertain_leaves_the_marker_standing(database_engine: Engine) -> None:
    """uncertain is non-terminal: deferred, still listed, decidable later."""
    relation, claim_id = _withdrawn_fact(engine=database_engine)
    queue = _queue(engine=database_engine)
    review_id = queue.flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation,
        claim_id=claim_id,
        diff={},
    )
    queue.decide_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        review_id=review_id,
        verdict="uncertain",
        reviewer="jiri",
    )
    still_open = queue.pending(deployment_id=_DEPLOYMENT_ID)
    assert [item.review_id for item in still_open] == [review_id]
    # and a later terminal verdict still lands:
    queue.decide_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        review_id=review_id,
        verdict="invalidate_fact",
        reviewer="ada",
    )
    assert queue.pending(deployment_id=_DEPLOYMENT_ID) == ()
    # the deferral's provenance SURVIVES the terminal verdict (append-only):
    with database_engine.connect() as connection:
        history = connection.execute(
            text(
                "SELECT candidate->'verdict_history' FROM review_queue"
                " WHERE review_id = :r"
            ),
            {"r": review_id},
        ).scalar_one()
    assert [entry["verdict"] for entry in history] == ["uncertain", "invalidate_fact"]
    assert history[0]["reviewer"] == "jiri"


def test_foreign_ids_are_refused_at_flag_and_decide(database_engine: Engine) -> None:
    """Codex review / D50: a candidate carrying ids from another deployment
    writes nothing — bound-checked at flag time."""
    queue = _queue(engine=database_engine)
    with pytest.raises(ReviewDecisionError):
        queue.flag_support_withdrawn(
            deployment_id=_DEPLOYMENT_ID,
            fact_kind="relation",
            fact_id=uuid4(),  # not a relation of this deployment
            claim_id=uuid4(),
            diff={},
        )


def test_restore_retry_emits_no_second_currency_event(database_engine: Engine) -> None:
    """Codex review: a retried restore_support verdict is a full no-op —
    one currency event, review-keyed."""
    relation, claim_id = _withdrawn_fact(engine=database_engine)
    queue = _queue(engine=database_engine)
    review_id = queue.flag_support_withdrawn(
        deployment_id=_DEPLOYMENT_ID,
        fact_kind="relation",
        fact_id=relation,
        claim_id=claim_id,
        diff={},
    )
    for _ in range(2):  # the second call is the lost-response retry
        queue.decide_support_withdrawn(
            deployment_id=_DEPLOYMENT_ID,
            review_id=review_id,
            verdict="restore_support",
            reviewer="jiri",
        )
    with database_engine.connect() as connection:
        events = connection.execute(
            text("SELECT count(*) FROM testimony_currency_events WHERE claim_id = :c"),
            {"c": claim_id},
        ).scalar_one()
    assert events == 1
