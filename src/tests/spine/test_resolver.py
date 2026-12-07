"""WP-2.1 acceptance: the T0-T4 cascade, verdicts, and the golden-set curves."""

from collections.abc import Iterator
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from threading import Event
from typing import Any
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.recognition_cases import TRIGRAM_FLOOR
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import NoopCostMeter
from rememberstack.adapters.testing import RecordingSystemOne
from rememberstack.adapters.testing.systemone import recognition_answer
from rememberstack.eval import PRECISION_FLOOR
from rememberstack.eval import ResolutionSuiteRecordError
from rememberstack.eval import run_resolution_suite
from rememberstack.eval import seed_synthetic_golden_pairs
from rememberstack.eval.resolution import ResolutionSuiteReport
from rememberstack.model import ClaimForNormalization
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import EntityRef
from rememberstack.model import ResolutionThresholds
from rememberstack.model import ResolverConfig
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.spine import CascadeResolver
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine import ResolutionContendedError
from rememberstack.spine import RESOLVER_VERSION
from rememberstack.spine import seed_resolver_version
from rememberstack.spine.document_bindings import DocumentBindingRebuilder
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.identity_merges import apply_merge
from rememberstack.spine.resolver import _CandidateSnapshot
from rememberstack.spine.resolver import _DecisionOutcome
from rememberstack.spine.resolver import _PAIR_REACHABLE
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers.e3 import NormalizeRelationsHandler
from tests.database_reset import reset_database
from tests.t4_test_doubles import match_first_t4_candidate as _match_first_router
from tests.t4_test_doubles import t4_candidates as _t4_candidates
from tests.workers.e3_test_doubles import _handler
from tests.workers.e3_test_doubles import _payload
from tests.workers.e3_test_doubles import RecordingFacts

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("b0000000-0000-0000-0000-000000000001")
_DOC_ID = UUID("b0000000-0000-0000-0000-000000000002")

_ALWAYS_ESCALATE = ResolutionThresholds(t3_accept=1.0, t3_reject=-1.0)
_SERVED = "typesafe/jev-1.14.0"  # what the direct route records for jev-1.14.0
"""Bands that route every blocked candidate through T4 (deterministic tests)."""


def _new_entity_router(_prompt: str, type_name: str) -> dict[str, object]:
    """Select a new entity from one T4 call."""
    if type_name != "T4Selection":
        raise AssertionError(f"unexpected generate call: {type_name}")
    return {"decision": "new", "candidate_id": None, "confidence": 0.9}


def _first_token_router(prompt: str, type_name: str) -> dict[str, object]:
    """A deterministic T4 stand-in: match iff the unaccented first tokens of
    MENTION and CANDIDATE agree (enough to grade the synthetic golden set)."""
    if type_name != "T4Selection":
        raise AssertionError(f"unexpected generate call: {type_name}")
    import unicodedata

    def first_token(surface: str) -> str:
        folded = unicodedata.normalize("NFKD", surface)
        stripped = "".join(c for c in folded if not unicodedata.combining(c))
        return stripped.lower().split()[0]

    mention = next(
        line.split("'")[1]
        for line in prompt.splitlines()
        if line.startswith("MENTION:")
    )
    candidate = _t4_candidates(prompt)[0]
    candidate_name = str(candidate["canonical_name"])
    is_same = mention != candidate_name and first_token(mention) == first_token(
        candidate_name
    )
    return {
        "decision": "match" if is_same else "new",
        "candidate_id": candidate["candidate_id"] if is_same else None,
        "confidence": 0.9,
    }


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL integration engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for real PostgreSQL cascade proofs"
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
        for table in ("mentions", "resolution_decisions", "aliases"):
            connection.execute(statement=text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(statement=text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="resolver-test",
            name="Cascade resolver proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (doc_id, deployment_id, source_kind, source_ref)"
                " VALUES (:doc_id, :deployment_id, 'test', 'resolver-test')"
            ),
            {"doc_id": _DOC_ID, "deployment_id": _DEPLOYMENT_ID},
        )


def _resolver(
    *,
    engine: Engine,
    provider: FakeModelProvider,
    thresholds: ResolutionThresholds | None = None,
) -> CascadeResolver:
    """One composed cascade with test bands."""
    config = ResolverConfig(
        resolver_version=RESOLVER_VERSION, thresholds=thresholds or _ALWAYS_ESCALATE
    )
    return CascadeResolver(
        engine=engine,
        model_provider=provider,
        config=config,
        embedding_model="qwen/qwen3-embedding-8b",
        small_model="openai/gpt-5.6-luna",
    )


def _claim(
    *, claim_text: str | None = None, doc_id: UUID = _DOC_ID
) -> ClaimForNormalization:
    """A synthetic claim context for resolutions."""
    return ClaimForNormalization(
        claim_id=uuid4(),
        deployment_id=uuid4(),
        doc_id=doc_id,
        chunk_id=uuid4(),
        claim_text=claim_text or "Karel Dvorzak from sales joined the Atlas project.",
        is_attributed=False,
        extractor_version="e2-test",
    )


def _insert_document(*, engine: Engine, doc_id: UUID, source_ref: str) -> None:
    """Insert one additional real document lineage for cross-document proofs."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (doc_id, deployment_id, source_kind, source_ref)"
                " VALUES (:doc_id, :deployment_id, 'test', :source_ref)"
            ),
            {
                "doc_id": doc_id,
                "deployment_id": _DEPLOYMENT_ID,
                "source_ref": source_ref,
            },
        )


def _seed_profiled_entity(
    *, engine: Engine, provider: FakeModelProvider, name: str, statement: str
) -> UUID:
    """Insert one active alias plus fact and build its current profile."""
    entity_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                " normalized_name) VALUES (:entity, :deployment, :name, :lemma)"
            ),
            {
                "entity": entity_id,
                "deployment": _DEPLOYMENT_ID,
                "name": name,
                "lemma": normalized_lemma(surface=name),
            },
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance) VALUES"
                " (:alias, :deployment, :entity, :name, :lemma, 'llm_canonical')"
            ),
            {
                "alias": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "entity": entity_id,
                "name": name,
                "lemma": normalized_lemma(surface=name),
            },
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation, :deployment, :entity, :statement, 1,"
                " 'resolver-profile-test')"
            ),
            {
                "observation": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "entity": entity_id,
                "statement": statement,
            },
        )
    EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=engine,
        model_provider=provider,
        embedding_model="qwen/qwen3-embedding-8b",
    ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=entity_id)
    return entity_id


def test_cascade_mints_then_exact_and_fuzzy_candidates_reach_t4(
    database_engine: Engine,
) -> None:
    """T0/T1/T2 only generate candidates; T4 records both accepted paths."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)

    minted = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Karel Dvořák"),
        claim=_claim(),
    )
    assert minted.created

    exact = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Karel Dvořák"),
        claim=_claim(),
    )
    assert not exact.created
    assert exact.entity_id == minted.entity_id

    # phonetic/trigram drift: blocked, escalated to T4, matched:
    drifted = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Karel Dvorzak"),
        claim=_claim(),
    )
    assert not drifted.created
    assert drifted.entity_id == minted.entity_id

    with database_engine.connect() as connection:
        decisions = (
            connection.execute(
                text(
                    "SELECT method, is_new_entity, features, resolver_version"
                    " FROM resolution_decisions ORDER BY decided_at"
                )
            )
            .mappings()
            .all()
        )
    assert [d["method"] for d in decisions] == ["T0", "T4_small", "T4_small"]
    assert [d["is_new_entity"] for d in decisions] == [True, False, False]
    # the mint verdict on an EMPTY registry records T0 (nothing blocked):
    assert decisions[0]["features"]["novelty"] is True
    assert decisions[1]["features"]["blocking_tier"] == "T0"
    assert decisions[2]["features"]["blocking_tier"] in ("T1", "T2")
    assert all(d["resolver_version"] == RESOLVER_VERSION for d in decisions)


def test_exact_same_document_replays_t4_anchor_without_provider(
    database_engine: Engine,
) -> None:
    """One T4 match anchors only the exact canonical lemma in its document."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)

    minted = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined the group."),
    )
    anchored = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline planned the trip."),
    )
    prompts_after_anchor = len(provider.generated_prompts)
    embeddings_after_anchor = len(provider.embedded_texts)
    replayed = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline bought tickets."),
    )

    assert minted.created
    assert anchored.entity_id == replayed.entity_id == minted.entity_id
    assert len(provider.generated_prompts) == prompts_after_anchor == 1
    assert len(provider.embedded_texts) == embeddings_after_anchor
    with database_engine.connect() as connection:
        decisions = tuple(
            connection.execute(
                text(
                    "SELECT decision_id, method::text AS method, features"
                    " FROM resolution_decisions ORDER BY decided_at, decision_id"
                )
            ).mappings()
        )
        binding = (
            connection.execute(
                text(
                    "SELECT entity_id, anchor_decision_id FROM document_entity_bindings"
                    " WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
                    " AND canonical_lemma = 'caroline'"
                ),
                {"deployment_id": _DEPLOYMENT_ID, "doc_id": _DOC_ID},
            )
            .mappings()
            .one()
        )
    assert [row["method"] for row in decisions] == ["T0", "T4_small", "T0"]
    assert decisions[2]["features"]["source_t4_decision_id"] == str(
        binding["anchor_decision_id"]
    )
    assert decisions[2]["features"]["document_t0"] == {
        "contract": "document-t0-v1",
        "doc_id": str(_DOC_ID),
        "canonical_lemma": "caroline",
    }


def test_document_anchor_does_not_enable_cross_document_or_fuzzy_t0(
    database_engine: Engine,
) -> None:
    """D102 does not widen exact T0 to other documents or T1/T2 spellings."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    other_doc_id = uuid4()
    _insert_document(
        engine=database_engine, doc_id=other_doc_id, source_ref="resolver-other-doc"
    )

    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined the group."),
    )
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline planned the trip."),
    )
    prompts_after_anchor = len(provider.generated_prompts)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(
            doc_id=other_doc_id, claim_text="Caroline wrote from another document."
        ),
    )
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Carolinne"),
        claim=_claim(claim_text="Carolinne was a misspelling."),
    )

    assert len(provider.generated_prompts) == prompts_after_anchor + 2


def test_same_document_conflict_disables_t0_replay(database_engine: Engine) -> None:
    """A T4-new split leaves two durable memberships and fails closed."""
    new_provider = FakeModelProvider(generate_router=_new_entity_router)
    new_resolver = _resolver(engine=database_engine, provider=new_provider)
    first = new_resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Alex"),
        claim=_claim(claim_text="Alex arrived."),
    )
    second = new_resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Alex"),
        claim=_claim(claim_text="A different Alex arrived."),
    )
    assert first.entity_id != second.entity_id

    match_provider = FakeModelProvider(generate_router=_match_first_router)
    match_resolver = _resolver(engine=database_engine, provider=match_provider)
    match_resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Alex"),
        claim=_claim(claim_text="Alex spoke again."),
    )

    assert len(match_provider.generated_prompts) == 1
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM document_entity_bindings"
                    " WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
                    " AND canonical_lemma = 'alex'"
                ),
                {"deployment_id": _DEPLOYMENT_ID, "doc_id": _DOC_ID},
            ).scalar_one()
            == 2
        )


def test_stale_anchor_or_disabled_generation_falls_back_to_cascade(
    database_engine: Engine,
) -> None:
    """A superseded source or unset readiness gate can never authorize T0."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Morgan"),
        claim=_claim(claim_text="Morgan arrived."),
    )
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Morgan"),
        claim=_claim(claim_text="Morgan stayed."),
    )
    with database_engine.begin() as connection:
        anchor_id = connection.execute(
            text(
                "SELECT anchor_decision_id FROM document_entity_bindings"
                " WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
                " AND canonical_lemma = 'morgan'"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "doc_id": _DOC_ID},
        ).scalar_one()
        connection.execute(
            text(
                "UPDATE resolution_decisions SET superseded_by = :replacement"
                " WHERE deployment_id = :deployment_id AND decision_id = :anchor_id"
            ),
            {
                "replacement": uuid4(),
                "deployment_id": _DEPLOYMENT_ID,
                "anchor_id": anchor_id,
            },
        )
    prompts_before = len(provider.generated_prompts)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Morgan"),
        claim=_claim(claim_text="Morgan returned."),
    )
    assert len(provider.generated_prompts) == prompts_before + 1

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE deployments SET document_binding_generation = NULL"
                " WHERE deployment_id = :deployment_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID},
        )
    prompts_before = len(provider.generated_prompts)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Morgan"),
        claim=_claim(claim_text="Morgan left again."),
    )
    assert len(provider.generated_prompts) == prompts_before + 1


def test_setup_rebuild_restores_exact_anchors_and_conservative_legacy_aliases(
    database_engine: Engine,
) -> None:
    """Setup pages history, restores D102 exactly, then enables readiness."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    entity = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline arrived."),
    )
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline stayed."),
    )
    with database_engine.begin() as connection:
        mint_decision_id = connection.execute(
            text(
                "SELECT decision_id FROM resolution_decisions"
                " WHERE is_new_entity ORDER BY decided_at LIMIT 1"
            )
        ).scalar_one()
        connection.execute(
            text(
                "UPDATE resolution_decisions"
                " SET features = features - 'document_t0'"
                " WHERE decision_id = :decision_id"
            ),
            {"decision_id": mint_decision_id},
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id, alias_text,"
                " normalized_lemma, provenance) VALUES"
                " (:alias_id, :deployment_id, :entity_id, 'Caro', 'caro',"
                " 'llm_canonical')"
            ),
            {
                "alias_id": uuid4(),
                "deployment_id": _DEPLOYMENT_ID,
                "entity_id": entity.entity_id,
            },
        )
        connection.execute(
            text(
                "DELETE FROM document_entity_bindings WHERE deployment_id=:deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                "UPDATE deployments SET document_binding_generation=NULL"
                " WHERE deployment_id=:deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )

    rebuilder = DocumentBindingRebuilder(engine=database_engine)
    assert rebuilder.rebuild_if_needed(deployment_id=_DEPLOYMENT_ID) is True
    assert rebuilder.rebuild_if_needed(deployment_id=_DEPLOYMENT_ID) is False
    with database_engine.connect() as connection:
        generation = connection.execute(
            text(
                "SELECT document_binding_generation FROM deployments"
                " WHERE deployment_id=:deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        ).scalar_one()
        rows = tuple(
            connection.execute(
                text(
                    "SELECT canonical_lemma, anchor_decision_id"
                    " FROM document_entity_bindings"
                    " WHERE deployment_id=:deployment ORDER BY canonical_lemma"
                ),
                {"deployment": _DEPLOYMENT_ID},
            ).mappings()
        )
    assert generation == "document-t0-v1"
    assert [row["canonical_lemma"] for row in rows] == ["caro", "caroline"]
    assert rows[0]["anchor_decision_id"] is None
    assert rows[1]["anchor_decision_id"] is not None


def test_t4_no_match_mints_same_lemma_and_records_exclusion(
    database_engine: Engine,
) -> None:
    """D95: father and son may share a name without T0 or clustering glue."""
    provider = FakeModelProvider(generate_router=_new_entity_router)
    resolver = _resolver(engine=database_engine, provider=provider)

    father = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="John Smith"),
        claim=_claim(claim_text="John Smith is the retired father in Bristol."),
    )
    son = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="John Smith"),
        claim=_claim(claim_text="John Smith is his engineer son in Leeds."),
    )

    assert father.created
    assert son.created
    assert son.entity_id != father.entity_id
    with database_engine.connect() as connection:
        decision = (
            connection.execute(
                text(
                    "SELECT decision_id, method, features FROM resolution_decisions"
                    " WHERE entity_id = :entity_id"
                ),
                {"entity_id": son.entity_id},
            )
            .mappings()
            .one()
        )
        exclusion = connection.execute(
            text(
                "SELECT entity_id_low, entity_id_high, reason, created_by::text,"
                " basis::text, is_effective, source_decision_id,"
                " source_resolver_version"
                " FROM resolution_exclusions"
            )
        ).one()
    assert decision["method"] == "T4_small"
    assert decision["features"]["candidates"][0]["blocking_tier"] == "T0"
    assert {exclusion[0], exclusion[1]} == {father.entity_id, son.entity_id}
    assert exclusion[2] == f"t4-new:{RESOLVER_VERSION}"
    assert exclusion[3] == "auto"
    assert exclusion[4:] == (
        "supported_different",
        True,
        decision["decision_id"],
        RESOLVER_VERSION,
    )
    assert decision["features"]["identity_authority"] == "authoritative"
    assert decision["features"]["t3_outcome"] == "profile_missing"


def test_t4_no_match_mints_a_distinct_entity(database_engine: Engine) -> None:
    """A blocked near-miss the adjudicator rejects becomes a NEW entity —
    over-rejection is minting, never silent identity collapse."""
    provider = FakeModelProvider(generate_router=_first_token_router)
    resolver = _resolver(engine=database_engine, provider=provider)

    jan = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Jan Novák"),
        claim=_claim(),
    )
    jana = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Jana Nováková"),
        claim=_claim(),
    )
    assert jana.created
    assert jana.entity_id != jan.entity_id
    # the mint verdict records the REJECTING tier, not a fake T0 (Codex
    # review): Jana blocked onto Jan and T4 said no — the audit keeps that.
    with database_engine.connect() as connection:
        mint = (
            connection.execute(
                text(
                    "SELECT method, confidence, features FROM resolution_decisions"
                    " WHERE is_new_entity ORDER BY decided_at DESC LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
    assert mint["method"] == "T4_small"
    assert mint["features"]["novelty"] is True
    del jan


def test_compatible_thin_evidence_matches_instead_of_minting_fragment(
    database_engine: Engine,
) -> None:
    """D100: compatible ambiguity reuses the existing identity."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    first = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined the conversation."),
    )

    repeat = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline discussed a different session."),
    )

    assert repeat.entity_id == first.entity_id
    assert not repeat.created
    with database_engine.connect() as connection:
        features = connection.execute(
            text(
                "SELECT features FROM resolution_decisions"
                " WHERE entity_id = :entity ORDER BY decided_at DESC LIMIT 1"
            ),
            {"entity": repeat.entity_id},
        ).scalar_one()
        exclusion_count = connection.execute(
            text("SELECT count(*) FROM resolution_exclusions")
        ).scalar_one()
    assert features["identity_authority"] == "authoritative"
    assert features["search_complete"] is True
    assert features["adjudicated_count"] == 1
    assert features["t4_selection"]["decision"] == "match"
    assert exclusion_count == 0


def test_truncated_candidate_snapshot_still_makes_one_binary_decision(
    database_engine: Engine,
) -> None:
    """D100 records incomplete search without a third authority state."""
    provider = FakeModelProvider(generate_router=_new_entity_router)
    seeded = [
        _seed_profiled_entity(
            engine=database_engine,
            provider=provider,
            name="John Smith",
            statement=statement,
        )
        for statement in ("Lives in Bristol.", "Lives in Leeds.")
    ]
    resolver = CascadeResolver(
        engine=database_engine,
        model_provider=provider,
        config=ResolverConfig(
            resolver_version=RESOLVER_VERSION,
            blocking_limit=1,
            thresholds=_ALWAYS_ESCALATE,
        ),
        embedding_model="qwen/qwen3-embedding-8b",
        small_model="openai/gpt-5.6-luna",
    )

    fragment = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="John Smith"),
        claim=_claim(claim_text="John Smith moved to Prague."),
    )

    with database_engine.connect() as connection:
        features = connection.execute(
            text(
                "SELECT features FROM resolution_decisions"
                " WHERE entity_id = :entity ORDER BY decided_at DESC LIMIT 1"
            ),
            {"entity": fragment.entity_id},
        ).scalar_one()
        exclusions = connection.execute(
            text("SELECT entity_id_low, entity_id_high FROM resolution_exclusions")
        ).all()
    assert features["identity_authority"] == "authoritative"
    assert features["search_complete"] is False
    assert features["candidate_count"] == 1
    assert features["adjudicated_count"] == 1
    assert features["t4_selection"]["decision"] == "new"
    assert len(provider.generated_prompts) == 1
    prompted_id = UUID(
        str(_t4_candidates(provider.generated_prompts[0])[0]["candidate_id"])
    )
    assert prompted_id in seeded
    assert [tuple(row) for row in exclusions] == [
        tuple(
            sorted(
                (fragment.entity_id, prompted_id), key=lambda entity_id: entity_id.int
            )
        )
    ]


def test_t4_provider_call_does_not_hold_the_lemma_lock(database_engine: Engine) -> None:
    """Provider latency is outside the transaction-scoped advisory lock."""
    lock_was_free = False

    def inspect_lock(_prompt: str, type_name: str) -> dict[str, object]:
        nonlocal lock_was_free
        assert type_name == "T4Selection"
        with database_engine.begin() as connection:
            lock_was_free = bool(
                connection.execute(
                    text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {"key": f"{_DEPLOYMENT_ID}:lemma:caroline"},
                ).scalar_one()
            )
        return _match_first_router(_prompt, type_name)

    provider = FakeModelProvider(generate_router=inspect_lock)
    resolver = _resolver(engine=database_engine, provider=provider)
    first = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined."),
    )
    second = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline returned."),
    )

    assert second.entity_id == first.entity_id
    assert lock_was_free is True


def test_document_anchor_arriving_during_t4_preserves_completed_match(
    database_engine: Engine,
) -> None:
    """D151: a peer anchor does not erase an independently completed T4 match."""
    peer_provider = FakeModelProvider(generate_router=_match_first_router)
    peer_resolver = _resolver(engine=database_engine, provider=peer_provider)
    outer_calls = 0

    def anchor_during_provider(prompt: str, type_name: str) -> dict[str, object]:
        nonlocal outer_calls
        outer_calls += 1
        if outer_calls == 1:
            peer_resolver.resolve(
                deployment_id=_DEPLOYMENT_ID,
                reference=EntityRef(name="Caroline"),
                claim=_claim(claim_text="Caroline established the peer anchor."),
            )
        return _match_first_router(prompt, type_name)

    outer_provider = FakeModelProvider(generate_router=anchor_during_provider)
    outer_resolver = _resolver(engine=database_engine, provider=outer_provider)
    minted = outer_resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline arrived."),
    )
    resolved = outer_resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline triggered concurrent work."),
    )

    assert resolved.entity_id == minted.entity_id
    assert outer_calls == 1
    assert len(peer_provider.generated_prompts) == 1
    with database_engine.connect() as connection:
        methods = tuple(
            connection.execute(
                text(
                    "SELECT method::text FROM resolution_decisions"
                    " ORDER BY decided_at, decision_id"
                )
            ).scalars()
        )
    assert methods == ("T0", "T4_small", "T4_small")


def test_t4_rejects_candidate_id_outside_snapshot(database_engine: Engine) -> None:
    """A model cannot redirect a mention to an entity it was not shown."""

    def select_unknown(_prompt: str, type_name: str) -> dict[str, object]:
        assert type_name == "T4Selection"
        return {"decision": "match", "candidate_id": str(uuid4()), "confidence": 0.9}

    provider = FakeModelProvider(generate_router=select_unknown)
    resolver = _resolver(engine=database_engine, provider=provider)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined."),
    )

    with pytest.raises(ValueError, match="outside the supplied snapshot"):
        resolver.resolve(
            deployment_id=_DEPLOYMENT_ID,
            reference=EntityRef(name="Caroline"),
            claim=_claim(claim_text="Caroline returned."),
        )
    with database_engine.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM mentions")).scalar_one() == 1
        )


def test_new_candidate_does_not_repeat_completed_existing_match(
    database_engine: Engine,
) -> None:
    """D151: a match is audited against its original supplied candidate set."""
    inserted_candidate = uuid4()
    provider_calls = 0

    def mutate_candidates(_prompt: str, type_name: str) -> dict[str, object]:
        nonlocal provider_calls
        assert type_name == "T4Selection"
        provider_calls += 1
        if provider_calls == 1:
            with database_engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO entities (entity_id, deployment_id,"
                        " canonical_name, normalized_name) VALUES"
                        " (:entity, :deployment, 'Caroline', 'caroline')"
                    ),
                    {"entity": inserted_candidate, "deployment": _DEPLOYMENT_ID},
                )
                connection.execute(
                    text(
                        "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                        " alias_text, normalized_lemma, provenance) VALUES"
                        " (:alias, :deployment, :entity, 'Caroline', 'caroline',"
                        " 'llm_canonical')"
                    ),
                    {
                        "alias": uuid4(),
                        "deployment": _DEPLOYMENT_ID,
                        "entity": inserted_candidate,
                    },
                )
        return _match_first_router(_prompt, type_name)

    provider = FakeModelProvider(generate_router=mutate_candidates)
    resolver = _resolver(engine=database_engine, provider=provider)
    first = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined."),
    )

    resolved = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline returned."),
    )

    with database_engine.connect() as connection:
        features = connection.execute(
            text(
                "SELECT features FROM resolution_decisions"
                " WHERE entity_id = :entity ORDER BY decided_at DESC LIMIT 1"
            ),
            {"entity": resolved.entity_id},
        ).scalar_one()
        mention_count = connection.execute(
            text("SELECT count(*) FROM mentions")
        ).scalar_one()
    assert resolved.entity_id == first.entity_id
    assert provider_calls == 1
    assert features["candidate_count"] == 1
    assert features["selected_entity_id"] == str(first.entity_id)
    assert features["commit_policy"] == "snapshot-match-membership-mint-v1"
    assert len(features["input_snapshot_sha256"]) == 64
    assert mention_count == 2


def test_repeated_candidate_changes_exhaust_without_stale_commit(
    database_engine: Engine,
) -> None:
    """New-entity decisions still fail visibly after bounded membership races."""
    provider_calls = 0

    def keep_mutating(_prompt: str, type_name: str) -> dict[str, object]:
        nonlocal provider_calls
        assert type_name == "T4Selection"
        provider_calls += 1
        entity_id = uuid4()
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name) VALUES"
                    " (:entity, :deployment, 'Caroline', 'caroline')"
                ),
                {"entity": entity_id, "deployment": _DEPLOYMENT_ID},
            )
            connection.execute(
                text(
                    "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                    " alias_text, normalized_lemma, provenance) VALUES"
                    " (:alias, :deployment, :entity, 'Caroline', 'caroline',"
                    " 'llm_canonical')"
                ),
                {"alias": uuid4(), "deployment": _DEPLOYMENT_ID, "entity": entity_id},
            )
        return _new_entity_router(_prompt, type_name)

    provider = FakeModelProvider(generate_router=keep_mutating)
    resolver = _resolver(engine=database_engine, provider=provider)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined."),
    )

    with pytest.raises(ResolutionContendedError):
        resolver.resolve(
            deployment_id=_DEPLOYMENT_ID,
            reference=EntityRef(name="Caroline"),
            claim=_claim(claim_text="Caroline returned."),
        )

    with database_engine.connect() as connection:
        mention_count = connection.execute(
            text("SELECT count(*) FROM mentions")
        ).scalar_one()
        decision_count = connection.execute(
            text("SELECT count(*) FROM resolution_decisions")
        ).scalar_one()
    assert provider_calls == 3
    assert mention_count == 1
    assert decision_count == 1


def test_twenty_parallel_matches_survive_profile_and_alias_enrichment(
    database_engine: Engine,
) -> None:
    """All twenty calls overlap and each completed match uses one T4 response."""
    seed_provider = FakeModelProvider(generate_router=_match_first_router)
    seed = _resolver(engine=database_engine, provider=seed_provider).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline joined."),
    )
    documents = tuple(uuid4() for _ in range(20))
    for index, doc_id in enumerate(documents):
        _insert_document(
            engine=database_engine, doc_id=doc_id, source_ref=f"parallel-{index}"
        )
    prepared = Barrier(21)
    release = Event()

    def overlapping_match(prompt: str, type_name: str) -> dict[str, object]:
        """Hold inference until all peers prepared and the profile changed."""
        prepared.wait(timeout=20)
        assert release.wait(timeout=20)
        return _match_first_router(prompt, type_name)

    provider = FakeModelProvider(generate_router=overlapping_match)
    resolver = _resolver(engine=database_engine, provider=provider)
    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [
            pool.submit(
                resolver.resolve,
                deployment_id=_DEPLOYMENT_ID,
                reference=EntityRef(name="Caroline"),
                claim=_claim(claim_text="Caroline returned.", doc_id=doc_id),
            )
            for doc_id in documents
        ]
        try:
            prepared.wait(timeout=20)
            with database_engine.begin() as connection:
                connection.execute(
                    text("""
                    INSERT INTO observations(observation_id,deployment_id,
                      subject_entity_id,statement,evidence_count,normalizer_version)
                    VALUES (:id,:deployment,:entity,'Caroline works in Berlin',1,'test')
                    """),
                    {
                        "id": uuid4(),
                        "deployment": _DEPLOYMENT_ID,
                        "entity": seed.entity_id,
                    },
                )
                connection.execute(
                    text("""
                    INSERT INTO aliases(alias_id,deployment_id,entity_id,alias_text,
                      normalized_lemma,provenance)
                    VALUES (:id,:deployment,:entity,'Caro','caro','source')
                    """),
                    {
                        "id": uuid4(),
                        "deployment": _DEPLOYMENT_ID,
                        "entity": seed.entity_id,
                    },
                )
            EntityProfileRefresher(
                identity_interval_s=60.0,
                engine=database_engine,
                model_provider=seed_provider,
                embedding_model="qwen/qwen3-embedding-8b",
            ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=seed.entity_id)
        finally:
            release.set()
        results = [future.result(timeout=20) for future in futures]
    assert len(provider.generated_prompts) == 20
    assert all(result.entity_id == seed.entity_id for result in results)
    assert all(not result.created for result in results)
    with database_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM entities")).scalar() == 1
        assert connection.execute(text("SELECT count(*) FROM mentions")).scalar() == 21


def test_parallel_new_decisions_reconsider_concurrently_created_identity(
    database_engine: Engine,
) -> None:
    """One new identity commits; its racing peer reuses it after one fresh call."""
    original = _resolver(
        engine=database_engine,
        provider=FakeModelProvider(generate_router=_match_first_router),
    ).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline is the original person."),
    )
    documents = (uuid4(), uuid4())
    for index, doc_id in enumerate(documents):
        _insert_document(
            engine=database_engine, doc_id=doc_id, source_ref=f"new-race-{index}"
        )
    both_deciding = Barrier(2)

    def new_or_racing_identity(prompt: str, type_name: str) -> dict[str, object]:
        """Distinguish the original person and match a peer's new identity."""
        candidates = _t4_candidates(prompt)
        if len(candidates) == 1:
            both_deciding.wait(timeout=20)
            return _new_entity_router(prompt, type_name)
        candidate = next(
            item
            for item in candidates
            if item["candidate_id"] != str(original.entity_id)
        )
        return {
            "decision": "match",
            "candidate_id": candidate["candidate_id"],
            "confidence": 0.9,
        }

    provider = FakeModelProvider(generate_router=new_or_racing_identity)
    resolver = _resolver(engine=database_engine, provider=provider)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                resolver.resolve,
                deployment_id=_DEPLOYMENT_ID,
                reference=EntityRef(name="Caroline"),
                claim=_claim(
                    claim_text="Caroline is a different person from the original.",
                    doc_id=doc_id,
                ),
            )
            for doc_id in documents
        ]
        results = [future.result(timeout=20) for future in futures]
    assert len(provider.generated_prompts) == 3
    assert results[0].entity_id == results[1].entity_id != original.entity_id
    assert sorted(result.created for result in results) == [False, True]
    with database_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM entities")).scalar() == 2


def test_parallel_empty_registry_mints_only_one_entity(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two empty snapshots cannot both mint without seeing the racing identity."""
    documents = (uuid4(), uuid4())
    for index, doc_id in enumerate(documents):
        _insert_document(
            engine=database_engine, doc_id=doc_id, source_ref=f"empty-race-{index}"
        )
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    decide = resolver._decide
    both_empty = Barrier(2)

    def overlap_empty_snapshots(
        *,
        deployment_id: UUID,
        reference: EntityRef,
        claim: ClaimForNormalization,
        snapshot: _CandidateSnapshot,
        meter: CostMeterPort | None,
        call_key: str,
    ) -> _DecisionOutcome:
        """Force both real transactions to observe an empty candidate registry."""
        if not snapshot.candidates:
            both_empty.wait(timeout=20)
        return decide(
            deployment_id=deployment_id,
            reference=reference,
            claim=claim,
            snapshot=snapshot,
            meter=meter,
            call_key=call_key,
        )

    monkeypatch.setattr(resolver, "_decide", overlap_empty_snapshots)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                resolver.resolve,
                deployment_id=_DEPLOYMENT_ID,
                reference=EntityRef(name="Caroline"),
                claim=_claim(doc_id=doc_id),
            )
            for doc_id in documents
        ]
        results = [future.result(timeout=20) for future in futures]
    assert results[0].entity_id == results[1].entity_id
    assert sorted(result.created for result in results) == [False, True]
    assert len(provider.generated_prompts) == 1
    with database_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM entities")).scalar() == 1


def test_profile_change_does_not_repeat_new_entity_decision(
    database_engine: Engine,
) -> None:
    """Creation rechecks membership, not the older candidates' changing prose."""
    original = _resolver(
        engine=database_engine,
        provider=FakeModelProvider(generate_router=_match_first_router),
    ).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(),
    )

    def enrich_and_distinguish(prompt: str, type_name: str) -> dict[str, object]:
        """Change an existing profile while still distinguishing another person."""
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE entities SET profile_summary='More facts' WHERE entity_id=:id"
                ),
                {"id": original.entity_id},
            )
        return _new_entity_router(prompt, type_name)

    provider = FakeModelProvider(generate_router=enrich_and_distinguish)
    result = _resolver(engine=database_engine, provider=provider).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Another person is also called Caroline."),
    )
    assert result.created and result.entity_id != original.entity_id
    assert len(provider.generated_prompts) == 1


def test_match_follows_merge_completed_during_inference(
    database_engine: Engine,
) -> None:
    """A completed match follows its selected member to the live merge root."""
    seed_provider = FakeModelProvider(generate_router=_match_first_router)
    selected = _seed_profiled_entity(
        engine=database_engine,
        provider=seed_provider,
        name="Caroline",
        statement="Caroline lives in Berlin",
    )
    survivor = _seed_profiled_entity(
        engine=database_engine,
        provider=seed_provider,
        name="Caro Smith",
        statement="Caro Smith lives in Berlin",
    )

    def merge_during_inference(prompt: str, type_name: str) -> dict[str, object]:
        """Use the real merge writer while the provider holds no DB locks."""
        with database_engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '3s'"))
            apply_merge(
                connection=connection,
                deployment_id=_DEPLOYMENT_ID,
                survivor_id=survivor,
                absorbed_id=selected,
                trigger_lemmas=["caroline"],
                evidence={"test": "concurrent merge"},
                blast_radius=2,
                decided_by="human",
            )
        return _match_first_router(prompt, type_name)

    provider = FakeModelProvider(generate_router=merge_during_inference)
    result = _resolver(engine=database_engine, provider=provider).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(claim_text="Caroline returned to Berlin."),
    )
    assert result.entity_id == survivor and not result.created
    assert len(provider.generated_prompts) == 1
    with database_engine.connect() as connection:
        features = connection.execute(
            text("SELECT features FROM resolution_decisions WHERE decision_id=:id"),
            {"id": result.decision_id},
        ).scalar_one()
    assert features["selected_entity_id"] == str(selected)
    assert features["committed_entity_id"] == str(survivor)


def test_retired_match_target_requires_fresh_resolution(
    database_engine: Engine,
) -> None:
    """A valid model ID cannot publish a new mention to a retired target."""
    original = _resolver(
        engine=database_engine,
        provider=FakeModelProvider(generate_router=_match_first_router),
    ).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(),
    )

    def retire_during_inference(prompt: str, type_name: str) -> dict[str, object]:
        """Retire the selected ID before its in-flight response is published."""
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE entities SET status='retired' WHERE entity_id=:id"),
                {"id": original.entity_id},
            )
        return _match_first_router(prompt, type_name)

    provider = FakeModelProvider(generate_router=retire_during_inference)
    result = _resolver(engine=database_engine, provider=provider).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(),
    )
    assert result.entity_id != original.entity_id and result.created
    assert len(provider.generated_prompts) == 1
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM resolution_decisions WHERE entity_id=:id"),
                {"id": original.entity_id},
            ).scalar_one()
            == 1
        )


def test_deleted_source_cannot_publish_completed_resolution(
    database_engine: Engine,
) -> None:
    """A source deletion during inference prevents late mentions and bindings."""
    _resolver(
        engine=database_engine,
        provider=FakeModelProvider(generate_router=_match_first_router),
    ).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(),
    )

    def delete_during_inference(prompt: str, type_name: str) -> dict[str, object]:
        """Tombstone the source in a separate transaction during provider work."""
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE documents SET deleted_at=now() WHERE doc_id=:doc"),
                {"doc": _DOC_ID},
            )
        return _match_first_router(prompt, type_name)

    provider = FakeModelProvider(generate_router=delete_during_inference)
    with pytest.raises(LookupError, match="source is deleted or missing"):
        _resolver(engine=database_engine, provider=provider).resolve(
            deployment_id=_DEPLOYMENT_ID,
            reference=EntityRef(name="Caroline"),
            claim=_claim(),
        )
    with database_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM mentions")).scalar() == 1


def test_a_hide_during_inference_stops_inflight_resolution(
    database_engine: Engine,
) -> None:
    """D159: a forget's hide (the tombstone) lands while the model answers."""
    _resolver(
        engine=database_engine,
        provider=FakeModelProvider(generate_router=_match_first_router),
    ).resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Caroline"),
        claim=_claim(),
    )

    def hide(prompt: str, type_name: str) -> dict[str, object]:
        """Tombstone the source after the inference input was read."""
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE documents SET deleted_at = now() WHERE doc_id = :doc"),
                {"doc": _DOC_ID},
            )
        return _match_first_router(prompt, type_name)

    provider = FakeModelProvider(generate_router=hide)
    with pytest.raises(LookupError, match="deleted or missing"):
        _resolver(engine=database_engine, provider=provider).resolve(
            deployment_id=_DEPLOYMENT_ID,
            reference=EntityRef(name="Caroline"),
            claim=_claim(),
        )
    with database_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM mentions")).scalar() == 1


def test_low_confidence_selection_is_audited_without_frontier_routing(
    database_engine: Engine,
) -> None:
    """D100 confidence is audit evidence and never adds a second model call."""

    def low_confidence_router(prompt: str, type_name: str) -> dict[str, object]:
        result = _match_first_router(prompt, type_name)
        return {**result, "confidence": 0.5}

    provider = FakeModelProvider(generate_router=low_confidence_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Acme Corporation"),
        claim=_claim(),
    )
    calls_before = len(provider.generated_prompts)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Acme Corp"),
        claim=_claim(),
    )
    assert len(provider.generated_prompts) == calls_before + 1
    with database_engine.connect() as connection:
        method = connection.execute(
            text(
                "SELECT method FROM resolution_decisions"
                " WHERE NOT is_new_entity ORDER BY decided_at DESC LIMIT 1"
            )
        ).scalar_one()
    assert method == "T4_small"


def _first_token_jev(state: Mapping[str, Any]) -> dict[str, Any]:
    """A deterministic Jev T4 stand-in for the golden pairs: choose ``C1`` iff
    the unaccented first tokens of mention and candidate agree and the names
    differ (enough to grade the synthetic golden set), else ``NEW``."""
    import unicodedata

    def first_token(surface: str) -> str:
        folded = unicodedata.normalize("NFKD", surface)
        stripped = "".join(c for c in folded if not unicodedata.combining(c))
        return stripped.lower().split()[0]

    mention = str(state["mention"]["name"])
    candidate = str(state["candidates"][0]["name"])
    if mention != candidate and first_token(mention) == first_token(candidate):
        return recognition_answer(
            choice="C1", probabilities={"C1": 0.95, "NEW": 0.03, "UNSURE": 0.02}
        )
    return recognition_answer(
        choice="NEW", probabilities={"C1": 0.05, "NEW": 0.9, "UNSURE": 0.05}
    )


def _always_match_jev(state: Mapping[str, Any]) -> dict[str, Any]:
    """Regress T4 to match every candidate, same-name non-matches included."""
    del state
    return recognition_answer(
        choice="C1", probabilities={"C1": 0.95, "NEW": 0.03, "UNSURE": 0.02}
    )


def _suite(
    *,
    engine: Engine,
    resolver: CascadeResolver,
    jev: RecordingSystemOne | None = None,
    component_version: str = RESOLVER_VERSION,
) -> ResolutionSuiteReport:
    """Run the golden-pair suite with a scripted Jev at a 0.90 T4 bar."""
    return run_resolution_suite(
        engine=engine,
        resolver=resolver,
        system_one=jev
        or RecordingSystemOne(script=_first_token_jev, served_model=_SERVED),
        t4_model="jev-1.14.0",
        t4_match_accept=0.9,
        deployment_id=_DEPLOYMENT_ID,
        component_version=component_version,
    )


def test_resolution_suite_records_curves_and_blocks_on_regression(
    database_engine: Engine,
) -> None:
    """Precision and the canary gate, recall is reported, tiers retain blame."""
    provider = FakeModelProvider()
    resolver = _resolver(engine=database_engine, provider=provider)
    # the judge's own config registers itself (immutable per version):
    seed_resolver_version(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        config=ResolverConfig(
            resolver_version=RESOLVER_VERSION, thresholds=_ALWAYS_ESCALATE
        ),
    )
    seed_synthetic_golden_pairs(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    jev = RecordingSystemOne(script=_first_token_jev, served_model=_SERVED)
    report = _suite(engine=database_engine, resolver=resolver, jev=jev)
    assert report["passed"], report["curve"]
    assert report["t4_match_accept"] == 0.9
    assert report["curve"] == {
        "precision": 1.0,
        "recall": 1.0,
        "pairs": 8,
        "false_merges": 0,
        "false_splits": 0,
    }
    diagnostics = report["tier_diagnostics"]
    assert diagnostics["blocking"]["T0"] == {
        "pairs": 3,
        "correct": 3,
        "false_merges": 0,
        "false_splits": 0,
    }
    # names-only pairs mint with no provider call; every other pair is one T4
    assert diagnostics["deciding"]["T4_small"]["pairs"] == 6
    assert diagnostics["deciding"]["names_only"]["pairs"] >= 1
    assert len(jev.calls) == 6
    assert {call.model for call in jev.calls} == {"jev-1.14.0"}
    assert report["gate_guards"] == {
        "positive_labels_measured": True,
        "negative_labels_measured": True,
        "t0_negative_canary_measured": True,
        "t0_false_merge_free": True,
        "numbered_false_merge_free": True,
        "served_as_requested": True,
    }
    assert report["served_models"] == [_SERVED]

    # Recall is reported, never gated: with only one of three positives
    # clearing the bar, recall is a third and the run still passes.
    def partial_jev(state: Mapping[str, Any]) -> dict[str, Any]:
        answer = _first_token_jev(state)
        if answer["recognition"]["choice"] == "C1" and not str(
            state["mention"]["name"]
        ).startswith("Acme"):
            return recognition_answer(
                choice="C1", probabilities={"C1": 0.6, "NEW": 0.2, "UNSURE": 0.2}
            )
        return answer

    partial = _suite(
        engine=database_engine,
        resolver=resolver,
        jev=RecordingSystemOne(script=partial_jev, served_model=_SERVED),
    )
    assert partial["curve"]["recall"] == pytest.approx(1 / 3)
    assert partial["curve"]["precision"] == 1.0
    assert partial["passed"]

    # No t3_reject shortcut: a pair whose cosine is far below any reject band
    # still reaches T4 (with T3 accept unreachable, every scored pair does).
    one_sided_provider = FakeModelProvider()
    one_sided = _resolver(
        engine=database_engine,
        provider=one_sided_provider,
        thresholds=ResolutionThresholds(t3_accept=1.0, t3_reject=1.0),
    )
    judged = one_sided.judge_pair(
        surface_a="John Smith",
        surface_b="John Smith",
        context_a="John Smith lives in Bristol.",
        context_b="John Smith lives in Prague.",
        system_one=RecordingSystemOne(script=_first_token_jev),
        t4_model="jev-1.14.0",
    )
    assert judged.tier == "T4_small"
    assert judged.answer is not None and judged.answer.choice == "NEW"
    assert not judged.matched(t4_match_accept=0.0)
    assert one_sided_provider.embedded_texts[:2] == [
        "ENTITY: John Smith\nPROFILE: John Smith lives in Bristol.\n"
        "SALIENT FACTS:\n- John Smith lives in Bristol.",
        "ENTITY: John Smith\nCLAIM CONTEXT: John Smith lives in Prague.",
    ]
    # A mention without claim context skips T3 and still takes one T4 call.
    no_claim_provider = FakeModelProvider()
    no_claim_jev = RecordingSystemOne(script=_first_token_jev)
    no_claim = _resolver(engine=database_engine, provider=no_claim_provider)
    assert (
        no_claim.judge_pair(
            surface_a="John Smith",
            surface_b="John Smith",
            context_a="John Smith lives in Bristol.",
            context_b=None,
            system_one=no_claim_jev,
            t4_model="jev-1.14.0",
        ).tier
        == "T4_small"
    )
    assert no_claim_provider.embedded_texts == []
    assert no_claim_jev.calls[0].state["candidates"][0]["t3_gate"] == (
        "mention_context_missing"
    )
    # Names only: a candidate without profile evidence mints with no call.
    names_only_jev = RecordingSystemOne(script=_always_match_jev)
    names_only = no_claim.judge_pair(
        surface_a="John",
        surface_b="John",
        context_a=None,
        context_b="John called.",
        system_one=names_only_jev,
        t4_model="jev-1.14.0",
    )
    assert names_only.tier == "names_only"
    assert not names_only.matched(t4_match_accept=0.0)
    assert names_only_jev.calls == []
    # The T4 answer is kept as probabilities; the bar decides the match.
    scored = no_claim.judge_pair(
        surface_a="Acme Corporation",
        surface_b="Acme Corp",
        context_a="Acme Corporation, the industrial supplier.",
        context_b="Acme Corp announced quarterly results.",
        system_one=RecordingSystemOne(script=_first_token_jev),
        t4_model="jev-1.14.0",
    )
    assert scored.answer is not None and scored.answer.probability == 0.95
    assert scored.matched(t4_match_accept=0.95)
    assert not scored.matched(t4_match_accept=0.96)

    with database_engine.connect() as connection:
        notes = connection.execute(
            text(
                "SELECT notes FROM resolver_versions"
                " WHERE resolver_version = :v AND deployment_id = :d"
            ),
            {"v": RESOLVER_VERSION, "d": _DEPLOYMENT_ID},
        ).scalar_one()
        recorded = connection.execute(
            text(
                "SELECT passed, metrics FROM eval_runs WHERE suite = 'resolution'"
                " ORDER BY ran_at DESC LIMIT 1"
            )
        ).one()
    assert "tier_diagnostics" in str(notes)
    assert recorded.passed is True  # the partial-recall run above
    assert recorded.metrics["floors"] == {"precision": PRECISION_FLOOR}

    # Answers from a build other than the requested t4_model never pass.
    elsewhere = _suite(
        engine=database_engine,
        resolver=resolver,
        jev=RecordingSystemOne(
            script=_first_token_jev, served_model="typesafe/jev-1.15.0"
        ),
    )
    assert elsewhere["curve"]["precision"] == 1.0
    assert elsewhere["gate_guards"]["served_as_requested"] is False
    assert not elsewhere["passed"]

    broken = _resolver(engine=database_engine, provider=FakeModelProvider())
    regression = _suite(
        engine=database_engine,
        resolver=broken,
        jev=RecordingSystemOne(script=_always_match_jev),
    )
    assert not regression["passed"]
    regression_diagnostics = regression["tier_diagnostics"]
    # John Smith father/son; the name-only "John" pair mints without a call
    assert regression_diagnostics["blocking"]["T0"]["false_merges"] == 1
    assert regression_diagnostics["deciding"]["T4_small"]["false_merges"] >= 2
    assert regression["gate_guards"]["t0_false_merge_free"] is False

    # Once profile-like context exists, the same-name pair must be able to
    # expose a loose T3 band rather than being structurally hidden from it.
    # Add enough easy positives that the global 0.90 floor alone would dilute
    # the false merge; the zero-tolerance T0 canary must still block the run.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO golden_pairs (pair_id, deployment_id, surface_a,"
                " surface_b, context_a, context_b, label, hardness,"
                " expected_blocking_tier, is_synthetic, adjudicated_by) VALUES"
                " (:pair, :deployment, 'Known Entity', 'Known Co',"
                " 'Known Entity, the industrial supplier.',"
                " 'Known Co shipped the parts.', 'match',"
                " 'easy', 'T1', true, 'dilution-proof')"
            ),
            [{"pair": uuid4(), "deployment": _DEPLOYMENT_ID} for _ in range(100)],
        )
    loose_t3 = _resolver(
        engine=database_engine,
        provider=FakeModelProvider(),
        thresholds=ResolutionThresholds(t3_accept=0.7, t3_reject=0.0),
    )
    t3_regression = _suite(engine=database_engine, resolver=loose_t3)
    assert not t3_regression["passed"]
    assert t3_regression["curve"]["precision"] is not None
    assert t3_regression["curve"]["precision"] >= PRECISION_FLOOR
    t3_diagnostics = t3_regression["tier_diagnostics"]
    assert t3_diagnostics["blocking"]["T0"]["false_merges"] >= 1
    assert t3_diagnostics["deciding"]["T3"]["false_merges"] >= 1
    assert t3_regression["gate_guards"]["t0_false_merge_free"] is False

    # The safety canary is measured from the actual lemmas, not from nullable
    # human-entered blocking metadata that can be stale or misclassified.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE golden_pairs SET expected_blocking_tier = NULL"
                " WHERE deployment_id = :deployment"
                " AND surface_a = 'John Smith' AND surface_b = 'John Smith'"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
    misclassified_t3 = _suite(engine=database_engine, resolver=loose_t3)
    assert misclassified_t3["curve"]["precision"] is not None
    assert misclassified_t3["curve"]["precision"] >= PRECISION_FLOOR
    assert misclassified_t3["tier_diagnostics"]["deciding"]["T3"]["false_merges"] >= 1
    assert misclassified_t3["gate_guards"]["t0_false_merge_free"] is False
    assert not misclassified_t3["passed"]

    # A one-class golden set cannot manufacture perfect precision: both match
    # and no-match labels, including a T0 negative canary, are mandatory.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM golden_pairs"
                " WHERE deployment_id = :deployment AND label = 'no_match'"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
    positive_only = _suite(engine=database_engine, resolver=resolver)
    assert positive_only["curve"]["precision"] == 1.0
    assert positive_only["curve"]["recall"] == 1.0
    assert positive_only["gate_guards"]["negative_labels_measured"] is False
    assert positive_only["gate_guards"]["t0_negative_canary_measured"] is False
    assert not positive_only["passed"]

    with pytest.raises(
        ResolutionSuiteRecordError, match="resolver version 'resolver-missing'"
    ):
        _suite(
            engine=database_engine,
            resolver=resolver,
            component_version="resolver-missing",
        )
    with database_engine.connect() as connection:
        missing_runs = connection.execute(
            text(
                "SELECT count(*) FROM eval_runs"
                " WHERE deployment_id = :deployment"
                " AND component_version = 'resolver-missing'"
            ),
            {"deployment": _DEPLOYMENT_ID},
        ).scalar_one()
    assert missing_runs == 0


def test_resolver_version_definitions_are_immutable(database_engine: Engine) -> None:
    """Codex review / D22: the same version string cannot be re-registered
    with different thresholds — a decision's version always names the
    definition that was actually in force."""
    from rememberstack.spine.resolver import ResolverVersionConflictError

    seed_resolver_version(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        config=ResolverConfig(resolver_version="resolver-immutable-test"),
    )
    seed_resolver_version(  # identical definition: a no-op
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        config=ResolverConfig(resolver_version="resolver-immutable-test"),
    )
    with pytest.raises(ResolverVersionConflictError):
        seed_resolver_version(
            engine=database_engine,
            deployment_id=_DEPLOYMENT_ID,
            config=ResolverConfig(
                resolver_version="resolver-immutable-test",
                thresholds=ResolutionThresholds(t3_accept=0.95),
            ),
        )


def test_missing_profile_vector_escalates_to_t4(database_engine: Engine) -> None:
    """Codex review: a blocked candidate with no stored profile vector is
    AMBIGUITY — it reaches T4 and matches, never a confident non-match."""
    provider = FakeModelProvider(generate_router=_first_token_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    minted = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Beta Systems"),
        claim=_claim(),
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET embedding = NULL, embedding_model = NULL,"
                " embedding_input_policy_version = NULL, embedding_text_hash = NULL"
                " WHERE entity_id = :entity_id"
            ),
            {"entity_id": minted.entity_id},
        )
    blind = _resolver(engine=database_engine, provider=provider)
    drifted = blind.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Beta Sistems"),
        claim=_claim(),
    )
    assert not drifted.created
    assert drifted.entity_id == minted.entity_id


def test_t3_and_t4_receive_profile_and_salient_fact_evidence(
    database_engine: Engine,
) -> None:
    """WP-I.4: profile text drives T3 and precedes the T4 identity question."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    minted = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="KB Bank"),
        claim=_claim(claim_text="KB Bank opened its Prague branch."),
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation, :deployment, :entity,"
                " 'KB Bank is a bank licensed by CNB', 2, 'profile-test')"
            ),
            {
                "observation": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "entity": minted.entity_id,
            },
        )
    EntityProfileRefresher(
        identity_interval_s=60.0,
        engine=database_engine,
        model_provider=provider,
        embedding_model="qwen/qwen3-embedding-8b",
    ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=minted.entity_id)

    resolved = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="KB Banc"),
        claim=_claim(claim_text="KB Banc is a bank serving Prague."),
    )

    assert resolved.entity_id == minted.entity_id
    assert provider.embedded_texts[-1] == (
        "ENTITY: KB Banc\nCLAIM CONTEXT: KB Banc is a bank serving Prague."
    )
    prompt = provider.generated_prompts[-1]
    candidate = _t4_candidates(prompt)[0]
    assert candidate["aliases"] == ["KB Bank"]
    assert candidate["profile_description"] == "KB Bank is a bank licensed by CNB"
    assert candidate["salient_facts"] == ["KB Bank is a bank licensed by CNB"]
    assert candidate["t3_gate"] == "scored"
    assert "Prefer an existing compatible candidate." in prompt
    assert "Missing overlap and different topics" in prompt

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE observations SET statement = 'KB Bank is based in Prague',"
                " updated_at = now() WHERE subject_entity_id = :entity"
            ),
            {"entity": minted.entity_id},
        )
    embedded_before = len(provider.embedded_texts)
    resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="KB Banque"),
        claim=_claim(claim_text="KB Banque is based in Prague."),
    )
    stale_prompt = provider.generated_prompts[-1]
    stale_candidate = _t4_candidates(stale_prompt)[0]
    assert len(provider.embedded_texts) == embedded_before
    assert stale_candidate["profile_description"] is None
    assert stale_candidate["salient_facts"] == ["KB Bank is based in Prague"]
    assert stale_candidate["t3_gate"] == "profile_stale"


def test_sole_exact_candidate_with_current_profile_can_t3_accept(
    database_engine: Engine,
) -> None:
    """A known James takes the cheap profile path, never an exact-name verdict."""
    provider = FakeModelProvider(generate_router=_new_entity_router)
    resolver = _resolver(
        engine=database_engine,
        provider=provider,
        thresholds=ResolutionThresholds(t3_accept=-1.0, t3_reject=-1.0),
    )
    james = _seed_profiled_entity(
        engine=database_engine,
        provider=provider,
        name="James Bell",
        statement="James Bell leads the Prague engineering office.",
    )
    prompts_before = len(provider.generated_prompts)

    repeat = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="James Bell"),
        claim=_claim(claim_text="James Bell leads engineering from Prague."),
    )

    assert repeat.entity_id == james
    assert not repeat.created
    assert len(provider.generated_prompts) == prompts_before
    with database_engine.connect() as connection:
        method, blocking_tier = connection.execute(
            text(
                "SELECT method, features->>'blocking_tier'"
                " FROM resolution_decisions ORDER BY decided_at DESC LIMIT 1"
            )
        ).one()
    assert (method, blocking_tier) == ("T3", "T0")


def test_judge_pair_scores_t3_as_production_does_on_a_current_vector(
    database_engine: Engine,
) -> None:
    """judge_pair embeds a golden pair's candidate profile afresh; production
    scores the stored vector only when its generation and input hash are
    current. On a current vector both give one score and one route. A stale
    vector withholds T3 in production alone: the pair judge holds no stored
    vector and models the current one (a residual stated in benchmarks/d167.md).
    """
    provider = FakeModelProvider(generate_router=_new_entity_router)
    name = "James Bell"
    statement = "James Bell leads the Prague engineering office."
    claim_text = "James Bell leads engineering from Prague."
    james = _seed_profiled_entity(
        engine=database_engine, provider=provider, name=name, statement=statement
    )
    resolver = _resolver(
        engine=database_engine,
        provider=provider,
        thresholds=ResolutionThresholds(t3_accept=-1.0, t3_reject=-1.0),
    )
    judged = resolver.judge_pair(
        surface_a=name,
        surface_b=name,
        context_a=statement,
        context_b=claim_text,
        system_one=RecordingSystemOne(script=_first_token_jev, served_model=_SERVED),
        t4_model="jev-1.14.0",
    )
    assert judged.tier == "T3" and judged.t3_score is not None

    def decide(doc_id: UUID) -> tuple[str, dict[str, Any]]:
        _insert_document(engine=database_engine, doc_id=doc_id, source_ref=str(doc_id))
        resolver.resolve(
            deployment_id=_DEPLOYMENT_ID,
            reference=EntityRef(name=name),
            claim=_claim(claim_text=claim_text, doc_id=doc_id),
        )
        with database_engine.connect() as connection:
            method, features = connection.execute(
                text(
                    "SELECT method, features FROM resolution_decisions"
                    " ORDER BY decided_at DESC LIMIT 1"
                )
            ).one()
        return str(method), dict(features)

    method, features = decide(uuid4())
    assert method == "T3"
    (scored,) = features["candidates"]
    assert scored["entity_id"] == str(james) and scored["t3_gate"] == "scored"
    assert scored["embedding_score"] == pytest.approx(judged.t3_score, abs=1e-6)

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET embedding_text_hash = 'stale'"
                " WHERE entity_id = :entity_id"
            ),
            {"entity_id": james},
        )
    method, features = decide(uuid4())
    assert method != "T3"
    assert features["candidates"][0]["t3_gate"] == "embedding_hash_mismatch"


def test_multiple_exact_candidates_require_t4_even_with_accepting_t3_score(
    database_engine: Engine,
) -> None:
    """Several same-name profiles stay ambiguous; cosine only orders T4."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    first = _seed_profiled_entity(
        engine=database_engine,
        provider=provider,
        name="Jan Novak",
        statement="Jan Novak is the retired father living in Bristol.",
    )
    second = _seed_profiled_entity(
        engine=database_engine,
        provider=provider,
        name="Jan Novak",
        statement="Jan Novak is the engineer son living in Leeds.",
    )
    resolver = _resolver(
        engine=database_engine,
        provider=provider,
        thresholds=ResolutionThresholds(t3_accept=-1.0, t3_reject=-1.0),
    )
    prompts_before = len(provider.generated_prompts)

    resolved = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Jan Novak"),
        claim=_claim(claim_text="Jan Novak discussed the family records."),
    )

    assert resolved.entity_id in {first, second}
    assert len(provider.generated_prompts) == prompts_before + 1
    prompted = _t4_candidates(provider.generated_prompts[-1])
    assert {UUID(str(item["candidate_id"])) for item in prompted} == {first, second}
    assert all("aliases" in item for item in prompted)
    assert all("profile_description" in item for item in prompted)
    assert all("salient_facts" in item for item in prompted)
    assert all("t3_score" in item and "t3_gate" in item for item in prompted)
    scores = [item["t3_score"] for item in prompted]
    assert all(isinstance(score, (int, float)) for score in scores)
    numeric_scores = [
        float(score) for score in scores if isinstance(score, (int, float))
    ]
    assert len(numeric_scores) == len(scores)
    assert numeric_scores == sorted(numeric_scores, reverse=True)
    with database_engine.connect() as connection:
        method, features = connection.execute(
            text(
                "SELECT method, features FROM resolution_decisions"
                " ORDER BY decided_at DESC LIMIT 1"
            )
        ).one()
    assert method == "T4_small"
    assert [item["entity_id"] for item in features["candidates"]] == [
        item["candidate_id"] for item in prompted
    ]


def test_t4_new_excludes_every_supplied_candidate(database_engine: Engine) -> None:
    """One joint new decision records the complete supplied positive split."""
    provider = FakeModelProvider(generate_router=_new_entity_router)
    existing = {
        _seed_profiled_entity(
            engine=database_engine,
            provider=provider,
            name="John Smith",
            statement=statement,
        )
        for statement in ("John Smith lives in Bristol.", "John Smith lives in Leeds.")
    }
    resolver = _resolver(engine=database_engine, provider=provider)

    created = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="John Smith"),
        claim=_claim(claim_text="John Smith is a different colleague in Prague."),
    )

    assert created.created
    assert len(provider.generated_prompts) == 1
    with database_engine.connect() as connection:
        rows = connection.execute(
            text("SELECT entity_id_low, entity_id_high FROM resolution_exclusions")
        ).all()
    pairs = {frozenset((row[0], row[1])) for row in rows}
    assert pairs == {
        frozenset((created.entity_id, candidate_id)) for candidate_id in existing
    }


def test_two_alias_provenances_are_one_exact_candidate(database_engine: Engine) -> None:
    """T0 counts entity ids, not source/canonical alias rows."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    entity = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Application", surface="App"),
        claim=_claim(claim_text="App opened the report."),
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance) VALUES"
                " (:alias, :deployment, :entity, 'Application', 'application',"
                " 'source')"
            ),
            {
                "alias": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "entity": entity.entity_id,
            },
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance) VALUES"
                " (:alias, :deployment, :entity, :text, :lemma, 'source')"
            ),
            [
                {
                    "alias": uuid4(),
                    "deployment": _DEPLOYMENT_ID,
                    "entity": entity.entity_id,
                    "text": f"Application alias {index:02d}",
                    "lemma": f"application alias {index:02d}",
                }
                for index in range(25)
            ],
        )
    prompts_before = len(provider.generated_prompts)

    replay = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Application"),
        claim=_claim(claim_text="Application opened another report."),
    )

    assert replay.entity_id == entity.entity_id
    assert len(provider.generated_prompts) == prompts_before + 1
    aliases = _t4_candidates(provider.generated_prompts[-1])[0]["aliases"]
    assert isinstance(aliases, list)
    assert len(aliases) == 20
    assert {"App", "Application"} <= set(aliases)


def test_source_and_canonical_aliases_on_mint_and_replay(
    database_engine: Engine,
) -> None:
    """WP-I.1: claim surface App and canonical Application share one id."""
    provider = FakeModelProvider(generate_router=_match_first_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    claim = _claim(claim_text="We opened the App to file the report.")
    minted = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Application", surface="App"),
        claim=claim,
    )
    assert minted.created
    replay = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Application", surface="App"),
        claim=_claim(claim_text="We opened the App to file the report."),
    )
    assert not replay.created
    assert replay.entity_id == minted.entity_id
    with database_engine.connect() as connection:
        aliases = (
            connection.execute(
                text(
                    "SELECT alias_text, provenance FROM aliases"
                    " WHERE entity_id = :entity_id"
                ),
                {"entity_id": minted.entity_id},
            )
            .mappings()
            .all()
        )
        mentions = (
            connection.execute(
                text("SELECT DISTINCT surface_form, canonical_name_form FROM mentions")
            )
            .mappings()
            .all()
        )
    provenances = {(row["provenance"], row["alias_text"]) for row in aliases}
    assert ("llm_canonical", "Application") in provenances
    assert ("source", "App") in provenances
    assert any(
        row["surface_form"] == "App" and row["canonical_name_form"] == "Application"
        for row in mentions
    )


def test_sap_shorthand_matches_through_t4_not_t0(database_engine: Engine) -> None:
    """A source alias may resolve to SAP SE, but exact spelling is no verdict."""
    provider = FakeModelProvider(generate_router=_first_token_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    company = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="SAP SE", surface="SAP"),
        claim=_claim(claim_text="SAP announced its quarterly results."),
    )

    shorthand = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="SAP"),
        claim=_claim(claim_text="We installed SAP for finance."),
    )

    assert shorthand.entity_id == company.entity_id
    assert not shorthand.created
    with database_engine.connect() as connection:
        method, blocking_tier = connection.execute(
            text(
                "SELECT method, features->>'blocking_tier'"
                " FROM resolution_decisions ORDER BY decided_at DESC LIMIT 1"
            )
        ).one()
    assert (method, blocking_tier) == ("T4_small", "T0")


def test_shared_lemma_stays_a_usable_blocking_signal(database_engine: Engine) -> None:
    """Two entities sharing a name costs neither of them any rank.

    Blocking orders by how well the string matched, then by how close the
    entity's own canonical name is to the query. Nothing demotes a name for
    being common, so a shared name stays a usable signal and the order is
    decided by resemblance rather than by row identity.
    """
    provider = FakeModelProvider(generate_router=_first_token_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    first = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Jan Novák"),
        claim=_claim(),
    )
    second = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Karel Dvořák"),
        claim=_claim(),
    )
    jan_lemma = normalized_lemma(surface="Jan Novák")
    with database_engine.begin() as connection:
        connection.execute(  # Karel now also answers to the shared name
            text(
                "INSERT INTO aliases ("
                " alias_id, deployment_id, entity_id, alias_text,"
                " normalized_lemma, provenance"
                ") VALUES ("
                " :alias_id, :deployment_id, :entity_id, 'Jan Novák',"
                " :lemma, 'source'"
                ")"
            ),
            {
                "alias_id": uuid4(),
                "deployment_id": _DEPLOYMENT_ID,
                "entity_id": second.entity_id,
                "lemma": jan_lemma,
            },
        )
    assert first.entity_id != second.entity_id

    # Both entities match "jan novakk" through the very same alias lemma, so
    # the trigram scores tie; only the canonical-name tiebreak separates them.
    near_lemma = normalized_lemma(surface="Jan Novakk")
    with database_engine.connect() as connection:
        ranked = resolver._blocked_candidates(  # noqa: SLF001 - pins SQL ordering
            connection=connection, deployment_id=_DEPLOYMENT_ID, lemma=near_lemma
        )
    assert tuple(candidate.entity_id for candidate in ranked) == (
        first.entity_id,
        second.entity_id,
    )

    prompts_before = len(provider.generated_prompts)
    near_variant = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Jan Novakk"),
        claim=_claim(claim_text="Jan Novakk joined the remote meeting."),
    )
    assert not near_variant.created
    assert near_variant.entity_id == first.entity_id
    assert 1 <= len(provider.generated_prompts) - prompts_before <= 2


def _seed_entity_with_alias(
    *,
    connection: Connection,
    canonical_name: str,
    alias_text: str,
    entity_id: UUID | None = None,
    created_at: str | None = None,
) -> UUID:
    """Insert one active entity whose alias differs from its canonical name.

    `entity_id` and `created_at` are injectable so ordering proofs can make
    the tiebreak keys adversarial instead of leaving them to chance: rows
    inserted in one transaction otherwise share `now()`, and random UUIDs
    would let a broken ordering pass some fraction of runs.
    """
    entity_id = entity_id if entity_id is not None else uuid4()
    connection.execute(
        text(
            "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
            " normalized_name, created_at) VALUES"
            " (:entity, :deployment, :name, :lemma,"
            "  coalesce(CAST(:created_at AS timestamptz), now()))"
        ),
        {
            "entity": entity_id,
            "deployment": _DEPLOYMENT_ID,
            "name": canonical_name,
            "lemma": normalized_lemma(surface=canonical_name),
            "created_at": created_at,
        },
    )
    connection.execute(
        text(
            "INSERT INTO aliases (alias_id, deployment_id, entity_id, alias_text,"
            " normalized_lemma, provenance) VALUES"
            " (:alias, :deployment, :entity, :text, :lemma, 'source')"
        ),
        {
            "alias": uuid4(),
            "deployment": _DEPLOYMENT_ID,
            "entity": entity_id,
            "text": alias_text,
            "lemma": normalized_lemma(surface=alias_text),
        },
    )
    return entity_id


def test_generic_alias_overflow_keeps_the_resembling_referent(
    database_engine: Engine,
) -> None:
    """The D103 overflow canary: what removing the guard actually costs.

    More candidates than `blocking_limit` all match through ONE genuinely
    generic alias, so they tie on trigram score and the block must truncate.
    Two properties have to hold. The resolver must not pretend it saw
    everything (`search_complete` is False, so an authoritative D100 verdict
    is taken knowing the candidate set was incomplete). And the entity the
    query actually resembles must survive the cut — under the removed guard
    every one of these candidates was flagged, which left the survivors to
    be picked by a random UUID.

    Both weaker keys are made ADVERSARIAL so this cannot pass by luck: the
    referent is given the largest `entity_id` and the newest `created_at`,
    so if the canonical-name key were removed it would sort dead last of
    thirteen and be truncated away every single run, not one run in
    thirteen.
    """
    resolver = _resolver(
        engine=database_engine,
        provider=FakeModelProvider(generate_router=_new_entity_router),
    )
    shared_alias = "Klein"  # the promiscuous surface every candidate answers to
    crowd_names = (
        "Alpha",
        "Beta",
        "Gamma",
        "Delta",
        "Epsilon",
        "Zeta",
        "Eta",
        "Theta",
        "Iota",
        "Kappa",
        "Lambda",
        "Mu",
    )
    with database_engine.begin() as connection:
        crowd = [
            _seed_entity_with_alias(
                connection=connection,
                canonical_name=f"Klein {suffix}",
                alias_text=shared_alias,
                entity_id=UUID(int=index + 1),  # smallest ids
                created_at=f"2020-01-{index + 1:02d}T00:00:00Z",  # oldest
            )
            for index, suffix in enumerate(crowd_names)
        ]
        # The referent resembles the query but answers only to the generic
        # alias, so nothing except the canonical-name key can rescue it — and
        # it is deliberately the newest row with the highest id, so neither
        # weaker key can.
        referent = _seed_entity_with_alias(
            connection=connection,
            canonical_name="Kleinn",
            alias_text=shared_alias,
            entity_id=UUID(int=(1 << 128) - 1),
            created_at="2030-01-01T00:00:00Z",
        )
    assert len(crowd) == 12  # strictly more than blocking_limit
    assert max(crowd) < referent  # the id key would rank it last
    assert referent not in crowd

    query_lemma = normalized_lemma(surface="Kleinn")
    with database_engine.connect() as connection:
        snapshot = resolver._blocked_snapshot(  # noqa: SLF001 - pins SQL ordering
            connection=connection, deployment_id=_DEPLOYMENT_ID, lemma=query_lemma
        )

    assert not snapshot.search_complete  # truncation is reported, never hidden
    assert len(snapshot.candidates) == 10  # the bounded prefix, not all 13
    assert snapshot.candidates[0].entity_id == referent
    assert snapshot.candidates[0].canonical_name == "Kleinn"


def test_identical_canonical_names_break_the_tie_by_age_not_by_uuid(
    database_engine: Engine,
) -> None:
    """When score and similarity tie, the OLDEST entity wins — not the luckiest.

    Three entities share one alias AND one canonical name, so trigram score
    and canonical-name similarity are identical for all of them. Their
    timestamps deliberately differ, so `created_at` decides before
    `entity_id` ever gets a say. The oldest row is given
    the LARGEST id, so a ranking that fell through to the UUID would put it
    last; ranking by age puts it first.
    """
    resolver = _resolver(
        engine=database_engine,
        provider=FakeModelProvider(generate_router=_new_entity_router),
    )
    with database_engine.begin() as connection:
        oldest = _seed_entity_with_alias(
            connection=connection,
            canonical_name="Klein",
            alias_text="Klein",
            entity_id=UUID(int=(1 << 128) - 1),  # largest id, oldest row
            created_at="2020-01-01T00:00:00Z",
        )
        middle = _seed_entity_with_alias(
            connection=connection,
            canonical_name="Klein",
            alias_text="Klein",
            entity_id=UUID(int=2),
            created_at="2021-01-01T00:00:00Z",
        )
        newest = _seed_entity_with_alias(
            connection=connection,
            canonical_name="Klein",
            alias_text="Klein",
            entity_id=UUID(int=1),  # smallest id, newest row
            created_at="2022-01-01T00:00:00Z",
        )

    with database_engine.connect() as connection:
        ranked = resolver._blocked_candidates(  # noqa: SLF001 - pins SQL ordering
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            lemma=normalized_lemma(surface="Kleinn"),
        )

    assert tuple(candidate.entity_id for candidate in ranked) == (
        oldest,
        middle,
        newest,
    )


def test_ungrounded_surface_does_not_write_source_alias(
    database_engine: Engine,
) -> None:
    """A hallucinated App span is not stored as provenance=source."""
    provider = FakeModelProvider(generate_router=_first_token_router)
    resolver = _resolver(engine=database_engine, provider=provider)
    minted = resolver.resolve(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Application", surface="App"),
        claim=_claim(),
    )
    assert minted.created
    with database_engine.connect() as connection:
        aliases = (
            connection.execute(
                text(
                    "SELECT alias_text, provenance FROM aliases"
                    " WHERE entity_id = :entity_id"
                ),
                {"entity_id": minted.entity_id},
            )
            .mappings()
            .all()
        )
        mentions = (
            connection.execute(
                text("SELECT DISTINCT surface_form, canonical_name_form FROM mentions")
            )
            .mappings()
            .all()
        )
    provenances = {(row["provenance"], row["alias_text"]) for row in aliases}
    assert ("llm_canonical", "Application") in provenances
    assert ("source", "App") not in provenances
    assert ("source", "Application") not in provenances
    assert not any(provenance == "source" for provenance, _ in provenances)
    assert all(row["surface_form"] == "Application" for row in mentions)


def _normalize_through_shipped_resolver(
    *, database_engine: Engine, payload: dict[str, object], claim_text: str
) -> CascadeResolver:
    """E3 handler plus the production cascade; returns the resolver used."""

    def route(prompt: str, type_name: str) -> dict[str, object]:
        """Serve normalization and dynamically select a T4 candidate."""
        if type_name == "NormalizationResponse":
            return _payload(payload)
        return _match_first_router(prompt, type_name)

    provider = FakeModelProvider(generate_router=route)
    resolver = _resolver(engine=database_engine, provider=provider)
    facts = RecordingFacts(predicates={"related_to": None})
    handler: NormalizeRelationsHandler = _handler(
        provider=provider, resolver=resolver, facts=facts
    )
    handler._normalize_claim(
        version_ids=(uuid4(),),
        deployment_id=_DEPLOYMENT_ID,
        claim=_claim(claim_text=claim_text),
        meter=NoopCostMeter(),
    )
    return resolver


def test_e3_drops_game_before_shipped_resolver_mints(database_engine: Engine) -> None:
    """Bare ``game`` never becomes a row in the alias table."""
    _normalize_through_shipped_resolver(
        database_engine=database_engine,
        payload={
            "relations": [
                {
                    "subject": {"name": "James"},
                    "predicate": "related_to",
                    "object": {"name": "game"},
                }
            ]
        },
        claim_text="James played the game after dinner.",
    )
    with database_engine.connect() as connection:
        lemmas = [
            row[0]
            for row in connection.execute(text("SELECT normalized_lemma FROM aliases"))
        ]
    assert "game" not in lemmas


def test_e3_mints_fifa_23_and_app_application_on_shipped_resolver(
    database_engine: Engine,
) -> None:
    """FIFA 23 may mint; claim-text App records source+canonical aliases."""
    _normalize_through_shipped_resolver(
        database_engine=database_engine,
        payload={
            "relations": [
                {
                    "subject": {"name": "James"},
                    "predicate": "related_to",
                    "object": {"name": "FIFA 23"},
                },
                {
                    "subject": {"name": "James"},
                    "predicate": "related_to",
                    "object": {"name": "Application", "surface": "App"},
                },
            ]
        },
        claim_text="James played FIFA 23 and then opened the App.",
    )
    with database_engine.connect() as connection:
        aliases = (
            connection.execute(
                text("SELECT alias_text, provenance, normalized_lemma FROM aliases")
            )
            .mappings()
            .all()
        )
    provenances = {(row["provenance"], row["alias_text"]) for row in aliases}
    lemmas = {row["normalized_lemma"] for row in aliases}
    assert "fifa 23" in lemmas
    assert ("llm_canonical", "Application") in provenances
    assert ("source", "App") in provenances
    assert ("source", "game") not in provenances


def test_d167_calibration_snapshots_are_what_production_blocking_shows(
    database_engine: Engine,
) -> None:
    """Every candidate of the D167 calibration fixture reaches its mention as
    the resolver's blocking does: an exact one shares the mention's lemma, and
    a loose one passes ``_PAIR_REACHABLE`` with the trigram score the fixture
    computed in Python (``benchmarks/d167.md``)."""
    fixture = read_jsonl(
        path=_ROOT / "benchmarks/d166_calibration/recognition.jsonl.gz"
    )
    loose = 0
    with database_engine.connect() as connection:
        for record in fixture:
            lemma = normalized_lemma(surface=record["mention"]["name"])
            for item in record["candidates"]:
                lemmas = {
                    normalized_lemma(surface=name)
                    for name in (item["canonical_name"], *item["aliases"])
                }
                if item["blocking_tier"] == "T0":
                    assert lemma in lemmas, record["pair_id"]
                    continue
                loose += 1
                assert lemma not in lemmas, record["pair_id"]
                scores = {
                    other: connection.execute(
                        text("SELECT similarity(:a, :b)"), {"a": other, "b": lemma}
                    ).scalar_one()
                    for other in lemmas
                }
                best = max(scores, key=lambda other: scores[other])
                assert scores[best] == pytest.approx(item["trigram_score"], abs=1e-4), (
                    record["pair_id"]
                )
                assert connection.execute(
                    _PAIR_REACHABLE, {"a": best, "b": lemma, "floor": TRIGRAM_FLOOR}
                ).scalar_one(), record["pair_id"]
    assert loose > 100
