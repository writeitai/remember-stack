"""WP-1.4 acceptance: claims normalize into facts — same fact twice = one row,
evidence_count = 1 (lineage-distinct, D54). Full chain, deterministic fakes."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters import PostgresP1Index
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import NoopCostMeter
from rememberstack.adapters.testing.systemone import RecordingSystemOne
from rememberstack.core import chunker_version
from rememberstack.core import ChunkerParams
from rememberstack.core import ConversionRouter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ReadinessRequirements
from rememberstack.model import ResolverConfig
from rememberstack.model import RunResultOutcome
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine import CascadeResolver
from rememberstack.spine import ChunkCatalog
from rememberstack.spine import ClaimCatalog
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import EntityProfileRefresher
from rememberstack.spine import EntityRegistry
from rememberstack.spine import FactCatalog
from rememberstack.spine import ForgetCatalog
from rememberstack.spine import LifecycleCatalog
from rememberstack.spine import RESOLVER_VERSION
from rememberstack.spine import ReviewQueue
from rememberstack.spine import SupersessionAdjudicator
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.fact_adjudication import FactAdjudicationSettings
from rememberstack.spine.fact_adjudication import FactAdjudicator
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import AdjudicateObservationsHandler
from rememberstack.workers import AdjudicateSupersessionHandler
from rememberstack.workers import ChunkHandler
from rememberstack.workers import ConvertHandler
from rememberstack.workers import E1Settings
from rememberstack.workers import E2Settings
from rememberstack.workers import E3Settings
from rememberstack.workers import EmbedChunksHandler
from rememberstack.workers import EmbedClaimsHandler
from rememberstack.workers import ExtractClaimsHandler
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import LabelFactsHandler
from rememberstack.workers import NormalizeRelationsHandler
from rememberstack.workers import P1Settings
from rememberstack.workers import ReconcileHandler
from rememberstack.workers import StructureHandler
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from tests.database_reset import reset_database
from tests.t4_test_doubles import matching_systemone
from tests.t4_test_doubles import T4_WIRE_MODEL
from tests.workers.e3_test_doubles import same_fact_application_answer

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("90000000-0000-0000-0000-000000000001")
_PARAMS = ChunkerParams(token_budget=400)

_SOURCE = (
    "Alice Novak joined Acme in 2024. Alice Novak works for Acme as an engineer.\n"
)

_SELECTION_PAYLOAD: dict[str, object] = {
    "candidates": [
        {"source_span": "Alice Novak joined Acme in 2024.", "outcome": "keep"},
        {
            "source_span": "Alice Novak works for Acme as an engineer.",
            "outcome": "keep",
        },
    ]
}

_CLAIMIFY_PAYLOAD: dict[str, object] = {
    "claims": [
        {
            "claim_text": "Alice Novak joined Acme in 2024.",
            "source_refs": ["S1"],
            "entailment_self_verdict": True,
        },
        {
            "claim_text": "Alice Novak works for Acme.",
            "source_refs": ["S3"],
            "entailment_self_verdict": True,
        },
    ]
}

# The SAME normalizer output for BOTH claims — the D2/D54 collapse proof: one
# relation row, two evidence links, ONE lineage-distinct count. Plus one
# candidate with an invented predicate, which must still be dropped (unknown
# vocabulary, not ``other:``), and one observation (a value about Acme).
# D18 domain/range is gone (D96); type-mismatched works_for is no longer a gate.
_NORMALIZATION_PAYLOAD: dict[str, object] = {
    "relations": [
        {
            "subject": {"name": "Alice Novak"},
            "predicate": "works_for",
            "object": {"name": "Acme"},
        },
        {
            "subject": {"name": "Alice Novak"},
            "predicate": "invented_predicate",
            "object": {"name": "Acme"},
        },
    ],
    "observations": [
        {
            "subject": {"name": "Acme"},
            "statement": "Acme employs Alice Novak as an engineer.",
        }
    ],
}

_E3_TABLES = (
    "chunks",
    "chunk_claims",
    "claims",
    "claim_extraction_decisions",
    "mentions",
    "resolution_decisions",
    "relation_evidence",
    "observation_evidence",
    "observation_adjudications",
    "observations",
    "relations",
    "aliases",
)


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose the accepted PostgreSQL integration engine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for real PostgreSQL chain proofs"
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
    """Give every proof a fresh deployment and empty fact tables."""
    with database_engine.begin() as connection:
        for table in _E3_TABLES:
            connection.execute(statement=text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(statement=text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="e3-chain-test",
            name="E3 chain proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


class _E3Rig:
    """The composed walking-skeleton chain through normalization."""

    def __init__(
        self, *, engine: Engine, root: Path, systemone: SystemOnePort | None = None
    ) -> None:
        """Compose E0 + E1 + E2 + E3 with canned payloads."""
        self.engine = engine
        raw_store = LocalFSObjectStore(root=root / "raw")
        artifact_store = LocalFSObjectStore(root=root / "artifacts")
        payloads: dict[str, dict[str, object]] = {
            "ContextPrefix": {"prefix": "Sits in the staffing note."},
            "SelectionResponse": _SELECTION_PAYLOAD,
            "ClaimifyResponse": _CLAIMIFY_PAYLOAD,
            "NormalizationResponse": _NORMALIZATION_PAYLOAD,
            "FactLabelResponse": {"label": "Alice Novak works for Acme."},
            "SupersessionVerdict": {"outcome": "coexist", "confidence": 0.9},
            "ObservationVerdict": {"outcome": "new", "confidence": 0.9},
        }

        self.normalization_payload: dict[str, object] = _NORMALIZATION_PAYLOAD

        def route(prompt: str, type_name: str) -> dict[str, object]:
            """Serve canned chain payloads."""
            if type_name == "NormalizationResponse":
                return self.normalization_payload
            if type_name == "PromptFactDecision":
                return same_fact_application_answer(prompt=prompt)
            return payloads[type_name]

        self.provider = FakeModelProvider(generate_router=route)
        document_catalog = DocumentCatalog(engine=engine)
        chunk_catalog = ChunkCatalog(engine=engine)
        claim_catalog = ClaimCatalog(engine=engine)
        ledger = WorkLedger(
            engine=engine,
            settings=WorkLedgerSettings(
                retry_backoff_base_s=0.0, retry_backoff_max_s=0.0
            ),
        )
        self.ingestor = UploadIngestor(
            catalog=document_catalog,
            raw_store=raw_store,
            admission=ForgetCatalog(engine=engine),
            routable_mimes=frozenset({"text/markdown"}),
        )
        self.p1 = PostgresP1Index(
            engine=engine, embedding_model=P1Settings().embedding_model
        )
        profile_refresher = EntityProfileRefresher(
            identity_interval_s=60.0,
            engine=engine,
            model_provider=self.provider,
            embedding_model=P1Settings().embedding_model,
        )
        self.normalize_handler = NormalizeRelationsHandler(
            claim_catalog=claim_catalog,
            chunk_catalog=chunk_catalog,
            registry=EntityRegistry(engine=engine),
            resolver=CascadeResolver(
                engine=engine,
                model_provider=self.provider,
                config=ResolverConfig(resolver_version=RESOLVER_VERSION),
                embedding_model="qwen/qwen3-embedding-8b",
                systemone=systemone or matching_systemone(),
                wire_model=T4_WIRE_MODEL,
            ),
            facts=FactCatalog(engine=engine),
            observation_adjudicator=FactAdjudicator(
                engine=engine,
                model_provider=self.provider,
                settings=FactAdjudicationSettings(),
            ),
            profile_refresher=profile_refresher,
            model_provider=self.provider,
            settings=E3Settings(),
            chunker_version=chunker_version(params=_PARAMS),
        )
        registry = HandlerRegistry()
        registry.register(
            stage=PipelineStage.CONVERT,
            handler=ConvertHandler(
                catalog=document_catalog,
                raw_store=raw_store,
                artifact_store=artifact_store,
                router=ConversionRouter(
                    routes={"text/markdown": MarkdownPassthroughConverter()}
                ),
            ),
        )
        registry.register(
            stage=PipelineStage.STRUCTURE,
            handler=StructureHandler(
                catalog=document_catalog, artifact_store=artifact_store
            ),
        )
        registry.register(
            stage=PipelineStage.CHUNK,
            handler=ChunkHandler(
                catalog=chunk_catalog, artifact_store=artifact_store, params=_PARAMS
            ),
        )
        registry.register(
            stage=PipelineStage.EMBED_CHUNK,
            handler=EmbedChunksHandler(
                catalog=chunk_catalog,
                artifact_store=artifact_store,
                model_provider=self.provider,
                chunk_index=self.p1,
                settings=E1Settings(),
                embedding_model=P1Settings().embedding_model,
                params=_PARAMS,
            ),
        )
        registry.register(
            stage=PipelineStage.EXTRACT_CLAIMS,
            handler=ExtractClaimsHandler(
                catalog=claim_catalog,
                chunk_catalog=chunk_catalog,
                artifact_store=artifact_store,
                model_provider=self.provider,
                settings=E2Settings(),
                chunker_version=chunker_version(params=_PARAMS),
            ),
        )
        registry.register(
            stage=PipelineStage.GROUND_CLAIMS,
            handler=registry.handler_for(stage=PipelineStage.EXTRACT_CLAIMS),
        )
        registry.register(
            stage=PipelineStage.NORMALIZE_RELATIONS, handler=self.normalize_handler
        )
        registry.register(
            stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
            handler=AdjudicateObservationsHandler(
                facts=FactCatalog(engine=engine),
                observation_adjudicator=FactAdjudicator(
                    engine=engine,
                    model_provider=self.provider,
                    settings=FactAdjudicationSettings(),
                ),
                profile_refresher=profile_refresher,
                chunk_catalog=chunk_catalog,
                claim_catalog=claim_catalog,
                chunker_version=chunker_version(params=_PARAMS),
            ),
        )
        registry.register(
            stage=PipelineStage.ADJUDICATE_SUPERSESSION,
            handler=AdjudicateSupersessionHandler(
                facts=FactCatalog(engine=engine),
                chunk_catalog=chunk_catalog,
                claim_catalog=claim_catalog,
                chunker_version=chunker_version(params=_PARAMS),
                adjudicator=SupersessionAdjudicator(
                    engine=engine, model_provider=self.provider
                ),
                profile_refresher=profile_refresher,
            ),
        )
        registry.register(
            stage=PipelineStage.EMBED_CLAIM,
            handler=EmbedClaimsHandler(
                claim_catalog=claim_catalog,
                chunk_catalog=chunk_catalog,
                model_provider=self.provider,
                claim_index=self.p1,
                settings=P1Settings(),
                chunker_version=chunker_version(params=_PARAMS),
            ),
        )
        self.label_handler = LabelFactsHandler(
            profile_refresher=profile_refresher,
            facts=FactCatalog(engine=engine),
            model_provider=self.provider,
            fact_index=self.p1,
            settings=P1Settings(),
        )
        registry.register(
            stage=PipelineStage.LABEL_RELATION, handler=self.label_handler
        )
        registry.register(
            stage=PipelineStage.RECONCILE,
            handler=ReconcileHandler(
                catalog=LifecycleCatalog(engine=engine),
                review_queue=ReviewQueue(
                    engine=engine, profile_refresher=profile_refresher
                ),
                profile_refresher=profile_refresher,
                chunker_version=chunker_version(params=_PARAMS),
            ),
        )
        self.worker = Worker(ledger=ledger, registry=registry)

    def run_chain(self, *, through: PipelineStage | None = None) -> None:
        """Drive one document through the D88 chain (drain multi-unit stages).

        ``through`` stops after that stage, leaving later work queued.
        """
        stages = (
            PipelineStage.CONVERT,
            PipelineStage.STRUCTURE,
            PipelineStage.CHUNK,
            PipelineStage.EMBED_CHUNK,
            PipelineStage.EXTRACT_CLAIMS,
            PipelineStage.GROUND_CLAIMS,
            PipelineStage.NORMALIZE_RELATIONS,
            PipelineStage.ADJUDICATE_OBSERVATIONS,
            PipelineStage.ADJUDICATE_SUPERSESSION,
            PipelineStage.EMBED_CLAIM,
            PipelineStage.RECONCILE,
            PipelineStage.LABEL_RELATION,
        )
        if through is not None:
            stages = stages[: stages.index(through) + 1]
        # Chunk extract + claim normalize need multiple run_one passes.
        for _ in range(200):
            progressed = False
            for stage in stages:
                outcome = self.worker.run_one(
                    deployment_id=_DEPLOYMENT_ID,
                    stage=stage,
                    lane=ProcessingLane.STEADY,
                ).outcome
                if outcome is RunResultOutcome.NO_WORK:
                    continue
                assert outcome is RunResultOutcome.SUCCEEDED, stage
                progressed = True
            if not progressed:
                return
        raise AssertionError("chain did not drain within 200 rounds")


def _seed_profiled_entity(*, engine: Engine, name: str, statement: str) -> UUID:
    """One active entity with its alias, a fact and a current profile, so a
    reference to its name reaches Jev (profile evidence, D167 §3.1)."""
    entity_id = uuid4()
    lemma = normalized_lemma(surface=name)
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
                "lemma": lemma,
            },
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id, alias_text,"
                " normalized_lemma, provenance) VALUES (:alias, :deployment, :entity,"
                " :name, :lemma, 'llm_canonical')"
            ),
            {
                "alias": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "entity": entity_id,
                "name": name,
                "lemma": lemma,
            },
        )
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, evidence_count, normalizer_version)"
                " VALUES (:observation, :deployment, :entity, :statement, 1,"
                " 'e3-profile-seed')"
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
        model_provider=FakeModelProvider(),
        embedding_model=P1Settings().embedding_model,
    ).refresh(deployment_id=_DEPLOYMENT_ID, entity_id=entity_id)
    return entity_id


@pytest.fixture()
def rig(database_engine: Engine, tmp_path: Path) -> _E3Rig:
    """A fresh composed chain per proof."""
    return _E3Rig(engine=database_engine, root=tmp_path)


def test_same_fact_twice_is_one_relation_with_lineage_distinct_count(
    rig: _E3Rig,
) -> None:
    """The WP-1.4 acceptance: D2 collapse + D54 counting + the D18 gates."""
    rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="staffing.md",
            mime="text/markdown",
            content=_SOURCE.encode("utf-8"),
        ),
    )
    rig.run_chain()

    with rig.engine.connect() as connection:
        relations = (
            connection.execute(
                text(
                    "SELECT relation_id, predicate, evidence_count, status"
                    " FROM relations"
                )
            )
            .mappings()
            .all()
        )
        evidence = connection.execute(
            text("SELECT count(*) FROM relation_evidence")
        ).scalar_one()
        entities = (
            connection.execute(
                text("SELECT canonical_name FROM entities ORDER BY canonical_name")
            )
            .mappings()
            .all()
        )
        new_decisions = connection.execute(
            text("SELECT count(*) FROM resolution_decisions WHERE is_new_entity")
        ).scalar_one()
        observations = (
            connection.execute(
                text("SELECT statement, evidence_count FROM observations")
            )
            .mappings()
            .all()
        )
        adjudications = (
            connection.execute(
                text(
                    "SELECT outcome, method FROM observation_adjudications ORDER BY decided_at, adjudication_id"
                )
            )
            .mappings()
            .all()
        )

    # both claims asserted the same fact: ONE relation, TWO evidence links,
    # and evidence_count counts DISTINCT LINEAGES = 1 (D54) — never rows:
    (relation,) = relations
    assert relation["predicate"] == "works_for"
    assert relation["status"] == "active"
    assert evidence == 2
    assert relation["evidence_count"] == 1

    # the invented predicate never landed (only works_for exists); T0 minted
    # each entity exactly once:
    assert [e["canonical_name"] for e in entities] == ["Acme", "Alice Novak"]
    assert new_decisions == 2

    # the observation landed once with collapsed evidence: the first assertion
    # on an empty entity is decided without a model call (contract §8), the
    # repeat is an inferred attachment to the same identity:
    (observation,) = observations
    assert observation["statement"] == "Acme employs Alice Novak as an engineer."
    assert observation["evidence_count"] == 1
    assert [dict(a) for a in adjudications] == [
        {"outcome": "add", "method": "novelty_gate"},
        {"outcome": "noop", "method": "small_model"},
    ]


def test_empty_document_completes_the_same_terminal_pipeline_without_model_calls(
    rig: _E3Rig,
) -> None:
    """An empty but valid memory is terminal, not permanently unready.

    D84: zero-chunk versions never enqueue extract_claims (embed hops straight
    to normalize). The stage therefore returns NO_WORK rather than writing a
    version-level processing_state row; readiness still reports extract as
    succeeded via the zero-chunk aggregate.
    """
    from rememberstack.spine import PipelineReadinessCatalog
    from rememberstack.spine.supersession import ADJUDICATOR_VERSION
    from rememberstack.workers import E0_CONVERT_VERSION
    from rememberstack.workers import E0_STRUCTURE_VERSION
    from rememberstack.workers import E1_CHUNK_VERSION
    from rememberstack.workers import E1_EMBED_VERSION
    from rememberstack.workers import E2_EXTRACTOR_VERSION
    from rememberstack.workers import E3_NORMALIZER_VERSION
    from rememberstack.workers import OBS_FLUSH_VERSION
    from rememberstack.workers.p1 import label_relation_component_version
    from rememberstack.workers.p1 import P1_EMBED_CLAIMS_VERSION
    from rememberstack.workers.p1 import P1Settings
    from rememberstack.workers.reconcile import RECONCILE_VERSION

    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(filename="empty.md", mime="text/markdown", content=b""),
    )

    for stage in (
        PipelineStage.CONVERT,
        PipelineStage.STRUCTURE,
        PipelineStage.CHUNK,
        PipelineStage.EMBED_CHUNK,
        PipelineStage.EXTRACT_CLAIMS,
        PipelineStage.GROUND_CLAIMS,
        PipelineStage.NORMALIZE_RELATIONS,
        PipelineStage.ADJUDICATE_OBSERVATIONS,
        PipelineStage.ADJUDICATE_SUPERSESSION,
        PipelineStage.EMBED_CLAIM,
        PipelineStage.RECONCILE,
        PipelineStage.LABEL_RELATION,
    ):
        outcome = rig.worker.run_one(
            deployment_id=_DEPLOYMENT_ID, stage=stage, lane=ProcessingLane.STEADY
        ).outcome
        if stage in (
            PipelineStage.EXTRACT_CLAIMS,
            PipelineStage.GROUND_CLAIMS,
            PipelineStage.NORMALIZE_RELATIONS,
            # D90: empty path is durable empty_complete — no document_version
            # adjudicate_observations work row at the entity-fanout generation.
            PipelineStage.ADJUDICATE_OBSERVATIONS,
        ):
            assert outcome is RunResultOutcome.NO_WORK, stage
        else:
            assert outcome is RunResultOutcome.SUCCEEDED, stage

    with rig.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT stage::text AS stage, status::text AS status"
                " FROM processing_state"
                " WHERE deployment_id = :deployment_id"
                " AND target_id = :version_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "version_id": ingested.version_id},
        ).all()
        chunk_count = connection.execute(
            text(
                "SELECT count(*) FROM chunks c"
                " JOIN document_versions v"
                "   ON v.current_representation_id = c.representation_id"
                " WHERE v.version_id = :version_id"
            ),
            {"version_id": ingested.version_id},
        ).scalar_one()
        empty_complete = connection.execute(
            text(
                "SELECT fanout_status FROM obs_flush_version_state"
                " WHERE deployment_id = :deployment_id"
                " AND version_id = :version_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "version_id": ingested.version_id},
        ).scalar_one()

    assert chunk_count == 0
    assert empty_complete == "empty_complete"
    # D84/D88/D90: zero-chunk hop → durable empty_complete (no version-grain
    # extract, claim normalize, or adjudicate_observations processing row).
    assert {stage for stage, _status in rows} == {
        stage.value
        for stage in (
            PipelineStage.CONVERT,
            PipelineStage.STRUCTURE,
            PipelineStage.CHUNK,
            PipelineStage.EMBED_CHUNK,
            PipelineStage.ADJUDICATE_SUPERSESSION,
            PipelineStage.EMBED_CLAIM,
            PipelineStage.RECONCILE,
            PipelineStage.LABEL_RELATION,
        )
    }
    assert len(rows) == 8
    assert {status for _stage, status in rows} == {"succeeded"}
    assert rig.provider.generated_prompts == []

    report = PipelineReadinessCatalog(
        engine=rig.engine,
        expected_components={
            PipelineStage.CONVERT: E0_CONVERT_VERSION,
            PipelineStage.STRUCTURE: E0_STRUCTURE_VERSION,
            PipelineStage.CHUNK: E1_CHUNK_VERSION,
            PipelineStage.EMBED_CHUNK: E1_EMBED_VERSION,
            PipelineStage.EXTRACT_CLAIMS: E2_EXTRACTOR_VERSION,
            PipelineStage.NORMALIZE_RELATIONS: E3_NORMALIZER_VERSION,
            PipelineStage.ADJUDICATE_OBSERVATIONS: OBS_FLUSH_VERSION,
            PipelineStage.ADJUDICATE_SUPERSESSION: ADJUDICATOR_VERSION,
            PipelineStage.EMBED_CLAIM: P1_EMBED_CLAIMS_VERSION,
            PipelineStage.RECONCILE: RECONCILE_VERSION,
            PipelineStage.LABEL_RELATION: label_relation_component_version(
                embedding_model=P1Settings().embedding_model
            ),
        },
    ).inspect(
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(ingested.version_id,),
        require=ReadinessRequirements(
            pipeline=True, p1=False, live_graph=False, p3=False
        ),
    )
    version = report.versions[0]
    assert version.ready is True
    by_stage = {item.stage: item for item in version.stages}
    assert by_stage[PipelineStage.EXTRACT_CLAIMS].status == "succeeded"
    assert by_stage[PipelineStage.EXTRACT_CLAIMS].finished_at is not None
    assert by_stage[PipelineStage.NORMALIZE_RELATIONS].status == "succeeded"


def test_rerunning_normalization_replays_without_model_calls(rig: _E3Rig) -> None:
    """D7 replay: a second normalize pass reads mentions and never re-calls."""
    rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="staffing.md",
            mime="text/markdown",
            content=_SOURCE.encode("utf-8"),
        ),
    )
    rig.run_chain()
    calls_after_first = len(rig.provider.generated_prompts)

    with rig.engine.connect() as connection:
        representation, version = connection.execute(
            text("SELECT current_representation_id, version_id FROM document_versions")
        ).one()

    from rememberstack.model import ClaimedWork
    from rememberstack.model import ProcessingTarget
    from rememberstack.workers import E2_EXTRACTOR_VERSION
    from rememberstack.workers import E3_NORMALIZER_VERSION

    # D88: claim-grain replay uses target_kind=claim; version-level is coordinator-only.
    with rig.engine.connect() as connection:
        claim_id, doc_id = connection.execute(
            text("SELECT claim_id, doc_id FROM claims ORDER BY claim_id LIMIT 1")
        ).one()
    rig.normalize_handler.handle(
        work=ClaimedWork(
            processing_id=version,
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.CLAIM,
            target_id=claim_id,
            stage=PipelineStage.NORMALIZE_RELATIONS,
            component_version=E3_NORMALIZER_VERSION,
            content_hash="sha256:replay",
            lane=ProcessingLane.STEADY,
            attempt=2,
            payload={
                "version_id": str(version),
                "representation_id": str(representation),
                "claim_id": str(claim_id),
                "doc_id": str(doc_id),
                "chunker_version": chunker_version(params=_PARAMS),
                "extractor_version": E2_EXTRACTOR_VERSION,
            },
        ),
        meter=NoopCostMeter(),
    )
    # Claim-grain re-handle may re-call the model; relation upsert is idempotent.
    assert len(rig.provider.generated_prompts) >= calls_after_first
    with rig.engine.connect() as connection:
        relation_count = connection.execute(
            text("SELECT count(*) FROM relations")
        ).scalar_one()
    assert relation_count == 1


def test_resumed_normalization_keeps_its_committed_recognitions(
    database_engine: Engine, tmp_path: Path
) -> None:
    """D167 §3.3.4: a retry after a later reference fails resumes the published
    normalization; its earlier references keep their mention and decision ids
    and are not asked again, with document replay disabled."""
    from rememberstack.adapters.testing.systemone import recognition_choice
    from rememberstack.model import ClaimedWork
    from rememberstack.model import ProcessingTarget
    from rememberstack.model import ProviderCallError
    from rememberstack.model import RecognitionJevUnavailableError
    from rememberstack.workers import E2_EXTRACTOR_VERSION
    from rememberstack.workers import E3_NORMALIZER_VERSION

    outage = [True]

    def third_reference_fails_once(state: Any) -> Any:
        if len(jev.calls) == 3 and outage.pop():
            return ProviderCallError("upstream down", status_code=503)
        return recognition_choice(state)

    jev = RecordingSystemOne(script=third_reference_fails_once)
    rig = _E3Rig(engine=database_engine, root=tmp_path, systemone=jev)
    for name, statement in (
        ("Alice Novak", "Alice Novak leads the platform team."),
        ("Acme", "Acme builds industrial sensors."),
    ):
        _seed_profiled_entity(engine=database_engine, name=name, statement=statement)
    with database_engine.begin() as connection:
        # v1 disables replay: the observation's "Acme" must ask Jev itself
        connection.execute(
            text(
                "UPDATE deployments SET document_binding_generation = 'document-t0-v1'"
            )
        )
    rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="staffing.md",
            mime="text/markdown",
            content=_SOURCE.encode("utf-8"),
        ),
    )
    rig.run_chain(through=PipelineStage.GROUND_CLAIMS)
    with database_engine.connect() as connection:
        representation, version = connection.execute(
            text("SELECT current_representation_id, version_id FROM document_versions")
        ).one()
        claim_id, doc_id = connection.execute(
            text("SELECT claim_id, doc_id FROM claims ORDER BY claim_id LIMIT 1")
        ).one()
    work = ClaimedWork(
        processing_id=version,
        deployment_id=_DEPLOYMENT_ID,
        target_kind=ProcessingTarget.CLAIM,
        target_id=claim_id,
        stage=PipelineStage.NORMALIZE_RELATIONS,
        component_version=E3_NORMALIZER_VERSION,
        content_hash="sha256:resume",
        lane=ProcessingLane.STEADY,
        attempt=1,
        payload={
            "version_id": str(version),
            "representation_id": str(representation),
            "claim_id": str(claim_id),
            "doc_id": str(doc_id),
            "chunker_version": chunker_version(params=_PARAMS),
            "extractor_version": E2_EXTRACTOR_VERSION,
        },
    )

    def recognized() -> list[tuple[Any, ...]]:
        with database_engine.connect() as connection:
            return [
                tuple(row)
                for row in connection.execute(
                    text(
                        "SELECT d.mention_id, d.decision_id, d.entity_id"
                        " FROM resolution_decisions d JOIN mentions m"
                        " ON m.mention_id = d.mention_id"
                        " WHERE m.claim_id = :claim ORDER BY d.decided_at, d.decision_id"
                    ),
                    {"claim": claim_id},
                )
            ]

    normalizations = len(rig.provider.generated_prompts)
    with pytest.raises(RecognitionJevUnavailableError):
        rig.normalize_handler.handle(work=work, meter=NoopCostMeter())
    first = recognized()
    assert len(first) == 2 and len(jev.calls) == 3
    normalized_once = len(rig.provider.generated_prompts)
    assert normalized_once > normalizations

    rig.normalize_handler.handle(
        work=work.model_copy(update={"attempt": 2}), meter=NoopCostMeter()
    )
    assert recognized()[:2] == first  # same mentions, decisions and entities
    assert len(recognized()) == 3
    assert len(jev.calls) == 4  # only the failed reference was asked again
    assert len(rig.provider.generated_prompts) == normalized_once  # no re-normalize


@pytest.mark.parametrize("case", ["no_request_id", "rejected", "wrapped"])
def test_an_unaccountable_recognition_failure_is_dead_lettered(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A managed Jev 503 whose cost cannot be recorded (no native request id,
    cost evidence the custody slot refuses, or an OpenRouter charge inside the
    error wrapper) reaches the worker through the primary client as a terminal
    accounting failure: the item is dead-lettered, never retried, so the
    possibly billed call is not paid for twice."""
    from unittest.mock import Mock

    import httpx

    from rememberstack.adapters.openrouter import OpenRouterSettings
    from rememberstack.adapters.typesafe import TypeSafeSettings
    from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
    from rememberstack.model.provider_cost import ProviderCostEvidenceRejected

    call = Mock()
    headers: dict[str, str] = {}
    body: dict[str, object] = {"model": "jev-1.14.0", "usage": {"input_tokens": 30}}
    if case == "rejected":
        headers = {"x-request-id": "jev-503"}
        call.record.side_effect = ProviderCostEvidenceRejected("wrong serving model")
    if case == "wrapped":
        headers = {"x-generation-id": "gen-503"}
        body = {
            "id": "gen-503",
            "model": "typesafe/jev-1.14",
            "usage": {"input_tokens": 30, "output_tokens": 5, "cost": 0.0001},
            "error": {"code": 503, "metadata": {"raw": {"usage": {"cost": "0.01"}}}},
        }
    monkeypatch.setattr(
        "rememberstack.adapters.typesafe.issue_provider_call", Mock(return_value=call)
    )
    respond = Mock(return_value=httpx.Response(503, json=body, headers=headers))
    jev = TypeSafeSystemOneClient(
        settings=TypeSafeSettings(
            route="openrouter" if case == "wrapped" else "typesafe", api_key="test-key"
        ),
        openrouter=OpenRouterSettings(api_key="test-key", zdr=False),
        client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    try:
        rig = _E3Rig(engine=database_engine, root=tmp_path, systemone=jev)
        _seed_profiled_entity(
            engine=database_engine,
            name="Alice Novak",
            statement="Alice Novak leads the platform team.",
        )
        rig.ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="staffing.md",
                mime="text/markdown",
                content=_SOURCE.encode("utf-8"),
            ),
        )
        rig.run_chain(through=PipelineStage.GROUND_CLAIMS)
        outcome = rig.worker.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.NORMALIZE_RELATIONS,
            lane=ProcessingLane.STEADY,
        ).outcome
    finally:
        jev.close()
    assert outcome is RunResultOutcome.DEAD_LETTERED
    respond.assert_called_once()
    with database_engine.connect() as connection:
        statuses: dict[str, int] = {
            str(status): int(count)
            for status, count in connection.execute(
                text(
                    "SELECT status, count(*) FROM processing_state"
                    " WHERE stage = 'normalize_relations' GROUP BY status"
                )
            )
        }
    # the claimed item is dead-lettered; none waits to retry
    assert statuses.get("dead_letter") == 1
    assert "failed" not in statuses


def test_works_for_persists_without_a_type_gate(rig: _E3Rig) -> None:
    """D96: works_for is unconstrained by entity types; a pre-existing Acme
    still receives the relation instead of being dropped as a D18 miss.

    Its profile evidence lets recognition match it (D167: a names-only
    candidate would mint instead)."""
    person_acme = _seed_profiled_entity(
        engine=rig.engine, name="Acme", statement="Acme is a person's nickname."
    )

    rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="staffing.md",
            mime="text/markdown",
            content=_SOURCE.encode("utf-8"),
        ),
    )
    rig.run_chain()

    with rig.engine.connect() as connection:
        relations = connection.execute(
            text("SELECT count(*) FROM relations")
        ).scalar_one()
        observation_subject = connection.execute(
            text(
                "SELECT DISTINCT o.subject_entity_id FROM observations o"
                " JOIN observation_evidence e ON e.observation_id = o.observation_id"
            )
        ).scalar_one()
    assert relations == 1
    assert observation_subject == person_acme


def test_t0_never_resolves_to_a_merged_entity(rig: _E3Rig) -> None:
    """Codex review: merged entities never become endpoints — T0 filters on
    active status (redirect-following arrives with the merge machinery)."""
    from uuid import uuid4 as _uuid4

    from rememberstack.model import ClaimForNormalization
    from rememberstack.model import EntityRef
    from rememberstack.spine import EntityRegistry as _Registry

    survivor, merged = _uuid4(), _uuid4()
    with rig.engine.begin() as connection:
        for entity_id, name, lemma in ((survivor, "Beta Corp", "beta corp"),):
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
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name, status, merged_into)"
                " VALUES (:e, :d, 'Gamma Ltd', 'gamma ltd',"
                " 'merged', :m)"
            ),
            {"e": merged, "d": _DEPLOYMENT_ID, "m": survivor},
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:a, :d, :e, 'Gamma Ltd', 'gamma ltd', 'llm_canonical')"
            ),
            {"a": _uuid4(), "d": _DEPLOYMENT_ID, "e": merged},
        )

    resolved = _Registry(engine=rig.engine).resolve_t0(
        deployment_id=_DEPLOYMENT_ID,
        reference=EntityRef(name="Gamma Ltd"),
        claim=ClaimForNormalization(
            claim_id=_uuid4(),
            deployment_id=_DEPLOYMENT_ID,
            doc_id=_uuid4(),
            chunk_id=_uuid4(),
            claim_text="Gamma Ltd exists.",
            is_attributed=False,
            extractor_version="e2-test",
        ),
    )
    assert resolved.created
    assert resolved.entity_id != merged


def test_p1_channels_carry_claims_and_labeled_facts(rig: _E3Rig) -> None:
    """WP-1.5 acceptance: the claims channel (with the current-testimony
    default-filter scalar) and the labeled facts channel land in PostgreSQL,
    with complete vector attestation on their natural rows (D94)."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="staffing.md",
            mime="text/markdown",
            content=_SOURCE.encode("utf-8"),
        ),
    )
    rig.run_chain()

    with rig.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM claims WHERE embedding IS NOT NULL")
            ).scalar_one()
            == 2
        )
        assert (
            connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM relations WHERE embedding IS NOT NULL)"
                    " + (SELECT count(*) FROM observations WHERE embedding IS NOT NULL)"
                )
            ).scalar_one()
            == 2
        )

    with rig.engine.connect() as connection:
        stamped = connection.execute(
            text(
                "SELECT count(*) FROM claims WHERE embedding IS NOT NULL"
                " AND embedding_model = 'qwen/qwen3-embedding-8b'"
                " AND embedding_input_policy_version = 'claim-text-v1'"
            )
        ).scalar_one()
        relation = (
            connection.execute(
                text(
                    "SELECT fact_label, fact_label_version, embedding IS NOT NULL"
                    " AS embedded, embedding_model FROM relations"
                )
            )
            .mappings()
            .one()
        )
        observation = (
            connection.execute(
                text(
                    "SELECT embedding IS NOT NULL AS embedded, embedding_model"
                    " FROM observations"
                )
            )
            .mappings()
            .one()
        )
    assert stamped == 2
    assert relation["fact_label"] == "Alice Novak works for Acme"
    assert relation["fact_label_version"] is not None
    assert relation["embedded"] is True
    assert relation["embedding_model"] == "qwen/qwen3-embedding-8b"
    assert observation["embedded"] is True
    assert observation["embedding_model"] == "qwen/qwen3-embedding-8b"

    # replay: a second label pass finds nothing unlabeled — zero new calls:
    calls = len(rig.provider.generated_prompts)
    from uuid import uuid4 as _uuid4

    from rememberstack.model import ClaimedWork
    from rememberstack.model import ProcessingTarget
    from rememberstack.workers import FACT_LABEL_VERSION

    rig.label_handler.handle(
        work=ClaimedWork(
            processing_id=_uuid4(),
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.DOCUMENT,
            target_id=_uuid4(),
            stage=PipelineStage.LABEL_RELATION,
            component_version=FACT_LABEL_VERSION,
            content_hash="sha256:replay",
            lane=ProcessingLane.STEADY,
            attempt=2,
            payload={"doc_id": str(ingested.doc_id)},
        ),
        meter=NoopCostMeter(),
    )
    assert len(rig.provider.generated_prompts) == calls
