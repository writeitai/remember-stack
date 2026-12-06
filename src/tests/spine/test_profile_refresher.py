"""WP-I.4 proofs for evidence-backed entity profile projection."""

from collections.abc import Iterator
from pathlib import Path
import threading
import time
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EmbeddingResponse
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.profile_refresher import ProfileRefreshContendedError
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine.profile_refresher import _acquire_profile_lock
from rememberstack.spine.profile_refresher import _locked_profile_state
from rememberstack.spine.profile_refresher import _SELECT_ENTITIES_FOR_NO_KEY_UPDATE
from rememberstack.spine.profile_refresher import profile_refresh_targets
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("b1000000-0000-0000-0000-000000000001")
_FIRST_ENTITY = UUID("b1000000-0000-0000-0000-000000000002")
_SECOND_ENTITY = UUID("b1000000-0000-0000-0000-000000000003")


class _EvidenceMutatingProvider(FakeModelProvider):
    """Add evidence during the first unlocked provider call."""

    def __init__(self, *, engine: Engine) -> None:
        """Bind the separate transaction used to simulate concurrent ingest."""
        super().__init__()
        self._engine = engine
        self._mutated = False

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        """Mutate once, after snapshot, before delegating the paid call."""
        if not self._mutated:
            self._mutated = True
            with self._engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO observations (observation_id, deployment_id,"
                        " subject_entity_id, statement, evidence_count,"
                        " normalizer_version) VALUES (:observation, :deployment,"
                        " :entity, 'Jan now lives in Brno', 9, 'profile-test')"
                    ),
                    {
                        "observation": uuid4(),
                        "deployment": _DEPLOYMENT_ID,
                        "entity": _FIRST_ENTITY,
                    },
                )
        return super().embed(request=request)


class _BatchRecordingProvider(FakeModelProvider):
    """Record request sizes while retaining deterministic fake vectors."""

    def __init__(self) -> None:
        """Start with no provider batches."""
        super().__init__()
        self.batch_sizes: list[int] = []

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        """Record one bounded batch before returning its vectors."""
        self.batch_sizes.append(len(request.texts))
        return super().embed(request=request)


class _FailingProvider(FakeModelProvider):
    """Fail profile embedding after the refresher has invalidated stale cache."""

    def embed(self, *, request: EmbeddingRequest) -> EmbeddingResponse:
        """Raise a provider outage for the fail-safe projection proof."""
        del request
        raise RuntimeError("provider unavailable")


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for profile proofs")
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
    """Create a fresh deployment and two same-name entity rows per proof."""
    with database_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="profile-test",
            name="Entity profile proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES (:first, :deployment, 'Jan', 'jan'),"
                " (:second, :deployment, 'Jan', 'jan')"
            ),
            {
                "first": _FIRST_ENTITY,
                "second": _SECOND_ENTITY,
                "deployment": _DEPLOYMENT_ID,
            },
        )


def test_profiles_debounce_and_separate_same_name_entities(
    database_engine: Engine,
) -> None:
    """Different evidence yields different same-name profile inputs and vectors."""
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:first_obs, :deployment, :first, 'Jan lives in Prague', 2,"
                " 'profile-test'), (:second_obs, :deployment, :second,"
                " 'Jan lives in Bristol', 1, 'profile-test')"
            ),
            {
                "first_obs": uuid4(),
                "second_obs": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "first": _FIRST_ENTITY,
                "second": _SECOND_ENTITY,
            },
        )
    provider = FakeModelProvider()
    refresher = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="profile-embed-test",
    )

    first = refresher.refresh(deployment_id=_DEPLOYMENT_ID, entity_id=_FIRST_ENTITY)
    second = refresher.refresh(deployment_id=_DEPLOYMENT_ID, entity_id=_SECOND_ENTITY)

    assert first.updated and second.updated
    assert first.salient_facts == ("Jan lives in Prague",)
    assert second.salient_facts == ("Jan lives in Bristol",)
    assert provider.embedded_texts == [
        "ENTITY: Jan\nPROFILE: Jan lives in Prague\n"
        "SALIENT FACTS:\n- Jan lives in Prague",
        "ENTITY: Jan\nPROFILE: Jan lives in Bristol\n"
        "SALIENT FACTS:\n- Jan lives in Bristol",
    ]
    with database_engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT entity_id, profile_summary, embedding::text AS vector,"
                    " embedding_input_policy_version, embedding_text_hash"
                    " FROM entities WHERE deployment_id = :deployment"
                    " ORDER BY entity_id"
                ),
                {"deployment": _DEPLOYMENT_ID},
            )
            .mappings()
            .all()
        )
    assert rows[0]["profile_summary"] == "Jan lives in Prague"
    assert rows[1]["profile_summary"] == "Jan lives in Bristol"
    assert rows[0]["vector"] != rows[1]["vector"]
    assert {row["embedding_input_policy_version"] for row in rows} == {
        ENTITY_INPUT_POLICY
    }
    assert rows[0]["embedding_text_hash"] != rows[1]["embedding_text_hash"]

    again = refresher.refresh(deployment_id=_DEPLOYMENT_ID, entity_id=_FIRST_ENTITY)
    assert not again.updated
    assert len(provider.embedded_texts) == 2


def test_refresh_discards_a_vector_when_evidence_changes_during_provider_call(
    database_engine: Engine,
) -> None:
    """Optimistic revalidation retries instead of committing a stale vector."""
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation, :deployment, :entity,"
                " 'Jan lives in Prague', 1, 'profile-test')"
            ),
            {
                "observation": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "entity": _FIRST_ENTITY,
            },
        )
    provider = _EvidenceMutatingProvider(engine=database_engine)

    result = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="profile-embed-test",
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=(_FIRST_ENTITY,))[0]

    assert result.updated
    assert result.salient_facts == ("Jan now lives in Brno", "Jan lives in Prague")
    assert len(provider.embedded_texts) == 2
    assert "Jan now lives in Brno" not in provider.embedded_texts[0]
    assert "Jan now lives in Brno" in provider.embedded_texts[1]
    with database_engine.connect() as connection:
        summary = connection.execute(
            text("SELECT profile_summary FROM entities WHERE entity_id = :entity"),
            {"entity": _FIRST_ENTITY},
        ).scalar_one()
    assert summary == "Jan now lives in Brno; Jan lives in Prague"


def test_provider_failure_leaves_changed_profile_cache_empty(
    database_engine: Engine,
) -> None:
    """A stale vector clears before provider work and cannot authorize identity."""
    observation_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation, :deployment, :entity,"
                " 'Jan lives in Prague', 1, 'profile-test')"
            ),
            {
                "observation": observation_id,
                "deployment": _DEPLOYMENT_ID,
                "entity": _FIRST_ENTITY,
            },
        )
    EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=FakeModelProvider(),
        embedding_model="profile-embed-test",
    ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=_FIRST_ENTITY)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE observations SET statement = 'Jan lives in Brno',"
                " updated_at = now() WHERE observation_id = :observation"
            ),
            {"observation": observation_id},
        )

    with pytest.raises(RuntimeError, match="provider unavailable"):
        EntityProfileRefresher(
            identity_interval_s=60.0,
            engine=database_engine,
            model_provider=_FailingProvider(),
            embedding_model="profile-embed-test",
        ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=_FIRST_ENTITY)

    with database_engine.connect() as connection:
        cached = connection.execute(
            text(
                "SELECT profile_summary, embedding, embedding_model,"
                " embedding_input_policy_version, embedding_text_hash"
                " FROM entities WHERE entity_id = :entity"
            ),
            {"entity": _FIRST_ENTITY},
        ).one()
    assert tuple(cached) == (None, None, None, None, None)


def test_empty_profile_clears_name_only_vector_without_embedding(
    database_engine: Engine,
) -> None:
    """No current supported fact means no profile summary and no T3 vector."""
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET profile_summary = 'stale is a bank',"
                " embedding = array_fill(0.5::real, ARRAY[1536])::vector,"
                " embedding_model = 'old',"
                " embedding_input_policy_version = 'entity-canonical-name-v1',"
                " embedding_text_hash = 'old-name-hash'"
                " WHERE entity_id = :entity"
            ),
            {"entity": _FIRST_ENTITY},
        )
    provider = FakeModelProvider()
    result = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="profile-embed-test",
    ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=_FIRST_ENTITY)

    assert result.updated
    assert not result.has_evidence
    assert provider.embedded_texts == []
    with database_engine.connect() as connection:
        cleared = connection.execute(
            text(
                "SELECT profile_summary, embedding, embedding_model,"
                " embedding_input_policy_version, embedding_text_hash"
                " FROM entities WHERE entity_id = :entity"
            ),
            {"entity": _FIRST_ENTITY},
        ).one()
    assert tuple(cleared) == (None, None, None, None, None)


def test_relation_prose_is_salient_for_both_endpoints(database_engine: Engine) -> None:
    """A supported relation contributes readable profile evidence to both ids."""
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:relation, :deployment, :first,"
                " 'works_for', :second, 3, 'profile-test')"
            ),
            {
                "relation": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "first": _FIRST_ENTITY,
                "second": _SECOND_ENTITY,
            },
        )
    provider = FakeModelProvider()
    results = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="profile-embed-test",
    ).refresh_many(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(_SECOND_ENTITY, _FIRST_ENTITY)
    )

    assert all(result.salient_facts == ("Jan works for Jan",) for result in results)
    assert len(provider.embedded_texts) == 2


def test_merged_member_relation_profile_keeps_its_local_name(
    database_engine: Engine,
) -> None:
    """nDR member prose does not rewrite its endpoint to the active survivor."""
    employer = uuid4()
    relation_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET canonical_name = 'Robert Klein'"
                " WHERE entity_id = :survivor"
            ),
            {"survivor": _FIRST_ENTITY},
        )
        connection.execute(
            text(
                " UPDATE entities SET canonical_name = 'R. Klein',"
                " status = 'merged', merged_into = :survivor"
                " WHERE entity_id = :member"
            ),
            {"survivor": _FIRST_ENTITY, "member": _SECOND_ENTITY},
        )
        connection.execute(
            text(
                " INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES (:employer, :deployment, 'Acme', 'acme')"
            ),
            {"employer": employer, "deployment": _DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                " INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:relation, :deployment, :member,"
                " 'works_for', :employer, 1, 'profile-test')"
            ),
            {
                "member": _SECOND_ENTITY,
                "employer": employer,
                "relation": relation_id,
                "deployment": _DEPLOYMENT_ID,
            },
        )

    results = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=FakeModelProvider(),
        embedding_model="profile-embed-test",
    ).refresh_many(
        deployment_id=_DEPLOYMENT_ID, entity_ids=(_FIRST_ENTITY, _SECOND_ENTITY)
    )

    facts = {result.entity_id: result.salient_facts for result in results}
    assert facts[_FIRST_ENTITY] == ("Robert Klein works for Acme",)
    assert facts[_SECOND_ENTITY] == ("R. Klein works for Acme",)


def test_merged_sibling_relation_profiles_keep_both_local_names(
    database_engine: Engine,
) -> None:
    """A sibling endpoint never renders as the shared outer survivor."""
    sibling = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET canonical_name = 'Survivor'"
                " WHERE entity_id = :survivor"
            ),
            {"survivor": _FIRST_ENTITY},
        )
        connection.execute(
            text(
                "UPDATE entities SET canonical_name = 'Alice', status = 'merged',"
                " merged_into = :survivor WHERE entity_id = :member"
            ),
            {"survivor": _FIRST_ENTITY, "member": _SECOND_ENTITY},
        )
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name, status, merged_into) VALUES (:sibling,"
                " :deployment, 'Bob', 'bob', 'merged', :survivor)"
            ),
            {
                "sibling": sibling,
                "deployment": _DEPLOYMENT_ID,
                "survivor": _FIRST_ENTITY,
            },
        )
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id, evidence_count,"
                " normalizer_version) VALUES (:relation, :deployment, :member,"
                " 'works_for', :sibling, 1, 'profile-test')"
            ),
            {
                "relation": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "member": _SECOND_ENTITY,
                "sibling": sibling,
            },
        )

    results = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=FakeModelProvider(),
        embedding_model="profile-embed-test",
    ).refresh_many(deployment_id=_DEPLOYMENT_ID, entity_ids=(_SECOND_ENTITY, sibling))

    facts = {result.entity_id: result.salient_facts for result in results}
    assert facts[_SECOND_ENTITY] == ("Alice works for Bob",)
    assert facts[sibling] == ("Alice works for Bob",)
    assert all(
        "Survivor" not in fact
        for entity_id in (_SECOND_ENTITY, sibling)
        for member_facts in (facts[entity_id],)
        for fact in member_facts
    )


def test_refresh_targets_include_nested_redirect_intermediates(
    database_engine: Engine,
) -> None:
    """Raw fact repair fans out through every retained merged profile to root."""
    root = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :middle"
                " WHERE entity_id = :leaf"
            ),
            {"leaf": _FIRST_ENTITY, "middle": _SECOND_ENTITY},
        )
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES (:root, :deployment, 'Root', 'root')"
            ),
            {"root": root, "deployment": _DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :root"
                " WHERE entity_id = :middle"
            ),
            {"middle": _SECOND_ENTITY, "root": root},
        )
        targets = profile_refresh_targets(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            entity_ids=(_FIRST_ENTITY,),
        )

    assert set(targets) == {_FIRST_ENTITY, _SECOND_ENTITY, root}


def test_profile_keeps_dated_history_beside_an_open_fact(
    database_engine: Engine,
) -> None:
    """A profile is a dated history summary, so a completed job remains visible."""
    from tests.fact_application_support import WriterCase

    case = WriterCase(engine=database_engine)
    _, first = case.stage(day=10, kind="relation", predicate="works_for")
    case.decide(
        decision={
            "target": {"new_handle": "old"},
            "new_facts": [{"handle": "old", "assertion_application_id": str(first)}],
        }
    )
    case.apply(app=first)
    claim, app = case.stage(day=12, kind="relation", predicate="works_for")
    case.decide(
        decision={
            "target": {"new_handle": "current"},
            "new_facts": [{"handle": "current", "assertion_application_id": str(app)}],
            "window": {
                "window": {
                    "valid_from": "2022-05-12T00:00:00Z",
                    "valid_precision": "open",
                },
                "supporting_claim_ids": [str(claim)],
            },
        }
    )
    case.apply(app=app)
    provider = FakeModelProvider()
    result = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="profile-embed-test",
    ).refresh(deployment_id=case.dep, entity_id=case.subject)
    assert len(result.salient_facts) == 2
    assert any("2022-05-10" in fact for fact in result.salient_facts)
    assert any("since 2022-05-12" in fact for fact in result.salient_facts)
    assert all("(valid:" in fact for fact in result.salient_facts)


def test_backfill_batches_active_entities_and_debounces_on_retry(
    database_engine: Engine,
) -> None:
    """Setup can repopulate vacated profiles through bounded resumable pages."""
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:first_observation, :deployment, :first_entity,"
                " 'Jan is a bank', 1, 'profile-test'),"
                " (:second_observation, :deployment, :second_entity,"
                " 'Jan is an engineer', 1, 'profile-test')"
            ),
            {
                "first_observation": uuid4(),
                "second_observation": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "first_entity": _FIRST_ENTITY,
                "second_entity": _SECOND_ENTITY,
            },
        )
    provider = _BatchRecordingProvider()
    refresher = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="profile-embed-test",
    )

    first = refresher.backfill(deployment_id=_DEPLOYMENT_ID, batch_size=100)
    second = refresher.backfill(deployment_id=_DEPLOYMENT_ID, batch_size=100)

    assert first.scanned == 2
    assert first.updated == 2
    assert first.with_evidence == 2
    assert second.scanned == 2
    assert second.updated == 0
    assert second.with_evidence == 2
    assert provider.batch_sizes == [2]
    assert provider.embedded_texts == [
        "ENTITY: Jan\nPROFILE: Jan is a bank\nSALIENT FACTS:\n- Jan is a bank",
        "ENTITY: Jan\nPROFILE: Jan is an engineer\n"
        "SALIENT FACTS:\n- Jan is an engineer",
    ]


def test_backfill_keyset_pages_every_clusterable_entity(
    database_engine: Engine,
) -> None:
    """A one-row cursor advances through active and merged ids, then terminates."""
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :survivor"
                " WHERE entity_id = :absorbed"
            ),
            {"survivor": _FIRST_ENTITY, "absorbed": _SECOND_ENTITY},
        )
    provider = FakeModelProvider()

    result = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="profile-embed-test",
    ).backfill(deployment_id=_DEPLOYMENT_ID, batch_size=1)

    assert result.scanned == 2
    assert result.updated == 0
    assert result.with_evidence == 0
    assert provider.embedded_texts == []


@pytest.mark.parametrize(
    "lock_key",
    (f"{_DEPLOYMENT_ID}:identity-epoch", f"{_DEPLOYMENT_ID}:obs:{_FIRST_ENTITY}"),
)
def test_busy_profile_lock_is_typed_contention(
    database_engine: Engine, lock_key: str
) -> None:
    """Real identity and evidence lock timeouts become typed contention."""
    with database_engine.begin() as holder:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": lock_key},
        )
        with pytest.raises(
            ProfileRefreshContendedError, match="profile lock remained busy"
        ):
            with database_engine.begin() as contender:
                contender.execute(text("SET LOCAL statement_timeout = '100ms'"))
                _locked_profile_state(
                    connection=contender,
                    deployment_id=_DEPLOYMENT_ID,
                    entity_id=_FIRST_ENTITY,
                    configure_timeouts=False,
                )


def test_non_lock_statement_timeout_remains_database_failure(
    database_engine: Engine,
) -> None:
    """A slow non-lock statement must retain its generic database failure."""
    with pytest.raises(OperationalError):
        with database_engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '100ms'"))
            _acquire_profile_lock(
                connection=connection,
                statement=text(
                    "SELECT pg_sleep(1) WHERE CAST(:key AS text) IS NOT NULL"
                ),
                key="negative-timeout-proof",
            )


_INSERT_OBSERVATION = text(
    "INSERT INTO observations (observation_id, deployment_id, subject_entity_id,"
    " statement, evidence_count, normalizer_version) VALUES (:observation,"
    " :deployment, :entity, :statement, 1, 'profile-test')"
)


def _insert_observation(
    *, connection: Connection, entity_id: UUID, statement: str
) -> None:
    """Insert one fact row whose foreign key takes FOR KEY SHARE on the entity."""
    connection.execute(
        _INSERT_OBSERVATION,
        {
            "observation": uuid4(),
            "deployment": _DEPLOYMENT_ID,
            "entity": entity_id,
            "statement": statement,
        },
    )


def test_entity_row_lock_is_compatible_with_foreign_key_inserts(
    database_engine: Engine,
) -> None:
    """The refresher's ordered entity lock neither waits for nor blocks FK inserts.

    A fact-row insert takes FOR KEY SHARE on the referenced entity. FOR UPDATE
    would wait for it (and block the next insert); FOR NO KEY UPDATE must not.
    """
    with database_engine.begin() as writer:
        _insert_observation(
            connection=writer, entity_id=_SECOND_ENTITY, statement="Jan lives in Brno"
        )
        with database_engine.begin() as refresher:
            refresher.execute(text("SET LOCAL lock_timeout = '500ms'"))
            locked = refresher.execute(
                _SELECT_ENTITIES_FOR_NO_KEY_UPDATE,
                {
                    "deployment_id": _DEPLOYMENT_ID,
                    "entity_ids": [_FIRST_ENTITY, _SECOND_ENTITY],
                },
            ).all()
            assert len(locked) == 2
            with database_engine.begin() as second_writer:
                second_writer.execute(text("SET LOCAL lock_timeout = '500ms'"))
                _insert_observation(
                    connection=second_writer,
                    entity_id=_FIRST_ENTITY,
                    statement="Jan lives in Prague",
                )


def test_refresh_does_not_deadlock_with_a_multi_entity_fact_writer(
    database_engine: Engine,
) -> None:
    """Reproduce the D166 fixture shape against the real refresher.

    Both entities have committed evidence, so the refresh runs its prepare and
    commit transactions, including the profile UPDATEs. The writer inserts a
    fact row for the higher entity id, the refresher then locks both entities
    in ascending order, and the writer inserts a fact row for the lower id
    before committing. With a FOR UPDATE entity lock the refresher holds the
    lower row while waiting for the higher one, the writer waits for the lower
    one, and PostgreSQL aborts one side with 40P01.
    """
    assert _FIRST_ENTITY < _SECOND_ENTITY
    with database_engine.begin() as seed:
        _insert_observation(
            connection=seed, entity_id=_FIRST_ENTITY, statement="Jan plays chess"
        )
        _insert_observation(
            connection=seed, entity_id=_SECOND_ENTITY, statement="Jan rides a bike"
        )
    refresher = EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=FakeModelProvider(),
        embedding_model="profile-embed-test",
    )
    errors: list[BaseException] = []
    results: list[tuple[bool, ...]] = []

    def refresh() -> None:
        try:
            refreshed = refresher.refresh_many(
                deployment_id=_DEPLOYMENT_ID, entity_ids=(_FIRST_ENTITY, _SECOND_ENTITY)
            )
            results.append(tuple(result.updated for result in refreshed))
        except BaseException as error:  # noqa: BLE001 - reported by the assertion
            errors.append(error)

    thread = threading.Thread(target=refresh)
    try:
        with database_engine.begin() as writer:
            writer_pid = writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
            _insert_observation(
                connection=writer,
                entity_id=_SECOND_ENTITY,
                statement="Jan lives in Brno",
            )
            thread.start()
            # Proceed once the refresher has either finished or is blocked by
            # this writer; anything else within the deadline fails the proof.
            deadline = time.monotonic() + 15.0
            blocked_by_writer = False
            with database_engine.connect() as monitor:
                while thread.is_alive():
                    blocked_by_writer = bool(
                        monitor.execute(
                            text(
                                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity"
                                " WHERE datname = current_database()"
                                " AND :writer = ANY(pg_blocking_pids(pid)))"
                            ),
                            {"writer": writer_pid},
                        ).scalar_one()
                    )
                    monitor.commit()
                    if blocked_by_writer:
                        break
                    assert time.monotonic() < deadline, (
                        "refresher neither ran nor waited"
                    )
                    time.sleep(0.05)
            try:
                _insert_observation(
                    connection=writer,
                    entity_id=_FIRST_ENTITY,
                    statement="Jan lives in Prague",
                )
            except BaseException as error:  # noqa: BLE001 - reported by the assertion
                errors.append(error)
                raise
    finally:
        if thread.ident is not None:
            thread.join(timeout=30.0)
    assert not thread.is_alive()
    assert errors == []
    assert not blocked_by_writer
    assert results == [(True, True)]
