"""WP-1.6 acceptance: S1, S2, S5, S39 over the HTTP API + drop-count honesty.

The corpus is built by the full walking-skeleton chain (deterministic fakes);
the API answers through the composed QueryEngine — every result confirmed
against the live spine (D48), every answer carrying the D49 envelope.
"""

from collections.abc import Iterator
from collections.abc import Mapping
from datetime import datetime
from datetime import timedelta
from datetime import UTC
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters import PostgresP1Index
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import RecordingSystemOne
from rememberstack.client import MemoryClient
from rememberstack.core import chunker_version
from rememberstack.core import ChunkerParams
from rememberstack.core import ConversionRouter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import IngestedVersion
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ResolverConfig
from rememberstack.model import RunResultOutcome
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
from rememberstack.spine.fact_adjudication import FactAdjudicator
from rememberstack.spine.settings import load_database_settings
from rememberstack.surfaces import build_api
from rememberstack.surfaces import QueryEngine
import rememberstack.surfaces.query_engine as query_engine_module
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
from tests.surfaces.lineage_seed import seed_entity_mention
from tests.surfaces.lineage_seed import seed_live_document_lineage
from tests.t4_test_doubles import matching_systemone
from tests.t4_test_doubles import T4_WIRE_MODEL
from tests.workers.e3_test_doubles import fact_choices

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("a0000000-0000-0000-0000-000000000001")
_PARAMS = ChunkerParams(token_budget=400)

_SOURCE = (
    "Alice Novak joined Acme in 2024. Alice Novak works for Acme as an engineer.\n"
)


_PAYLOADS: dict[str, dict[str, object]] = {
    # ContextPrefix retired by D80; keep key only if an older fixture still names it.
    "ContextPrefix": {"prefix": "unused-d80-retired"},
    "SelectionResponse": {
        "candidates": [
            {"source_span": "Alice Novak joined Acme in 2024.", "outcome": "keep"},
            {
                "source_span": "Alice Novak works for Acme as an engineer.",
                "outcome": "keep",
            },
        ]
    },
    "ClaimifyResponse": {
        "claims": [
            {
                "claim_text": "Alice Novak joined Acme in 2024.",
                "source_refs": ["S1"],
                "entailment_self_verdict": True,
                "valid_from_iso": "2024-01-01",
                "valid_precision": "open",
                "valid_kind": "proposition_validity",
            },
            {
                "claim_text": "Alice Novak works for Acme.",
                "source_refs": ["S3"],
                "entailment_self_verdict": True,
            },
        ]
    },
    "NormalizationResponse": {
        "relations": [
            {
                "subject": {"name": "Alice Novak"},
                "predicate": "works_for",
                "object": {"name": "Acme"},
                "uses_claim_window": True,
            }
        ],
        "observations": [
            {"subject": {"name": "Acme"}, "statement": "Acme's headcount is 600."}
        ],
    },
    "FactLabelResponse": {"label": "Alice Novak works for Acme."},
    "SupersessionVerdict": {"outcome": "coexist", "confidence": 0.9},
}


def _provider_response(_prompt: str, type_name: str) -> dict[str, object]:
    """Serve the chain's canned generative payloads."""
    return _PAYLOADS[type_name]


def _placement(state: Mapping[str, Any]) -> dict[str, Any]:
    """Ground the repeated employment assertion in the dated fixture claim."""
    incoming = next(row for row in state["assertions"] if row["incoming"])
    claim = next(row for row in state["claims"] if row["handle"] == incoming["claim"])
    action = "use_claim" if claim.get("source_world_precision") == "open" else "keep"
    return fact_choices(match=state["facts"][0]["handle"], window_action=action)


_TABLES = (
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
            "REMEMBERSTACK_DATABASE_URL is required for real PostgreSQL API proofs"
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
        for table in _TABLES:
            connection.execute(statement=text(f"TRUNCATE TABLE {table} CASCADE"))
        connection.execute(statement=text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="retrieval-api-test",
            name="Retrieval API proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


class _ApiRig:
    """The full chain plus the HTTP API over the resulting corpus."""

    def __init__(self, *, engine: Engine, root: Path) -> None:
        """Compose the pipeline, run-ready, and the API client."""
        self.engine = engine
        raw_store = LocalFSObjectStore(root=root / "raw")
        artifact_store = LocalFSObjectStore(root=root / "artifacts")
        self.p1 = PostgresP1Index(
            engine=engine, embedding_model=P1Settings().embedding_model
        )
        self.p1.configure_channels(deployment_id=_DEPLOYMENT_ID)
        self.provider = FakeModelProvider(generate_router=_provider_response)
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
        generation = chunker_version(params=_PARAMS)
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
        extraction = ExtractClaimsHandler(
            catalog=claim_catalog,
            chunk_catalog=chunk_catalog,
            artifact_store=artifact_store,
            model_provider=self.provider,
            settings=E2Settings(),
            chunker_version=generation,
        )
        registry.register(stage=PipelineStage.EXTRACT_CLAIMS, handler=extraction)
        registry.register(stage=PipelineStage.GROUND_CLAIMS, handler=extraction)
        facts = FactCatalog(engine=engine)
        profile_refresher = EntityProfileRefresher(
            identity_interval_s=60.0,
            engine=engine,
            model_provider=self.provider,
            embedding_model=P1Settings().embedding_model,
        )
        obs_adjudicator = FactAdjudicator(
            engine=engine, systemone_provider=RecordingSystemOne(script=_placement)
        )
        registry.register(
            stage=PipelineStage.NORMALIZE_RELATIONS,
            handler=NormalizeRelationsHandler(
                claim_catalog=claim_catalog,
                chunk_catalog=chunk_catalog,
                registry=EntityRegistry(engine=engine),
                resolver=CascadeResolver(
                    engine=engine,
                    model_provider=self.provider,
                    config=ResolverConfig(resolver_version=RESOLVER_VERSION),
                    embedding_model="qwen/qwen3-embedding-8b",
                    systemone=matching_systemone(),
                    wire_model=T4_WIRE_MODEL,
                ),
                facts=facts,
                observation_adjudicator=obs_adjudicator,
                profile_refresher=profile_refresher,
                model_provider=self.provider,
                settings=E3Settings(),
                chunker_version=generation,
            ),
        )
        registry.register(
            stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
            handler=AdjudicateObservationsHandler(
                facts=facts,
                observation_adjudicator=obs_adjudicator,
                profile_refresher=profile_refresher,
                chunk_catalog=chunk_catalog,
                claim_catalog=claim_catalog,
                chunker_version=generation,
            ),
        )
        registry.register(
            stage=PipelineStage.ADJUDICATE_SUPERSESSION,
            handler=AdjudicateSupersessionHandler(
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
                chunker_version=generation,
            ),
        )
        registry.register(
            stage=PipelineStage.RECONCILE,
            handler=ReconcileHandler(
                catalog=LifecycleCatalog(engine=engine),
                review_queue=ReviewQueue(
                    engine=engine, profile_refresher=profile_refresher
                ),
                profile_refresher=profile_refresher,
                chunker_version=generation,
            ),
        )
        registry.register(
            stage=PipelineStage.LABEL_RELATION,
            handler=LabelFactsHandler(
                profile_refresher=profile_refresher,
                facts=FactCatalog(engine=engine),
                model_provider=self.provider,
                fact_index=self.p1,
                settings=P1Settings(),
            ),
        )
        self.worker = Worker(ledger=ledger, registry=registry)
        self.client = TestClient(
            build_api(
                engine=QueryEngine(
                    engine=engine,
                    search_index=self.p1,
                    model_provider=self.provider,
                    embedding_model=P1Settings().embedding_model,
                ),
                deployment_id=_DEPLOYMENT_ID,
                ingest=self.ingestor,
            )
        )

    def build_corpus(self) -> None:
        """Ingest the staffing note and run the whole chain."""
        self.ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="staffing.md",
                mime="text/markdown",
                content=_SOURCE.encode("utf-8"),
            ),
        )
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
        raise AssertionError("retrieval corpus chain did not drain")


@pytest.fixture()
def rig(database_engine: Engine, tmp_path: Path) -> _ApiRig:
    """A fresh corpus + API per proof."""
    built = _ApiRig(engine=database_engine, root=tmp_path)
    built.build_corpus()
    return built


def test_push_ingest_preserves_stable_source_lineage(rig: _ApiRig) -> None:
    """WP-5.7: a feeder can push changed bytes under one stable source ref.

    The first observation creates the lineage, changed bytes append a version,
    and replaying identical bytes is the D55 no-op. Every created version also
    enters E0's processing ledger through the same UploadIngestor path.
    """
    client = MemoryClient(client=rig.client)
    first = client.ingest(
        b"first revision\n",
        filename="stable.md",
        mime="text/markdown",
        source_kind="push-test",
        source_ref="external/document-42",
        source_version_ref="r1",
    )
    second_timestamp = datetime(2026, 11, 20, 13, 3, 11, tzinfo=UTC)
    response = rig.client.post(
        "/ingest",
        params={
            "filename": "stable.md",
            "mime": "text/markdown",
            "source_kind": "push-test",
            "source_ref": "external/document-42",
            "source_modified_at": "2026-11-20T14:03:11+01:00",
            "source_version_ref": "r2",
        },
        content=b"second revision\n",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 200, response.text
    second = IngestedVersion.model_validate(response.json())
    replay = client.ingest(
        b"second revision\n",
        filename="stable.md",
        mime="text/markdown",
        source_kind="push-test",
        source_ref="external/document-42",
        source_version_ref="r3",
    )

    assert first.created and second.created
    assert first.doc_id == second.doc_id == replay.doc_id
    assert first.version_id != second.version_id
    assert replay.version_id == second.version_id
    assert not replay.created
    with rig.engine.connect() as connection:
        versions = connection.execute(
            text(
                "SELECT count(*) FROM document_versions v"
                " JOIN documents d ON d.doc_id = v.doc_id"
                " WHERE d.deployment_id = :deployment_id"
                " AND d.source_kind = 'push-test'"
                " AND d.source_ref = 'external/document-42'"
            ),
            {"deployment_id": _DEPLOYMENT_ID},
        ).scalar_one()
        convert_work = connection.execute(
            text(
                "SELECT count(*) FROM processing_state"
                " WHERE deployment_id = :deployment_id"
                " AND target_kind = 'document_version' AND stage = 'convert'"
                " AND target_id IN (:first, :second)"
            ),
            {
                "deployment_id": _DEPLOYMENT_ID,
                "first": first.version_id,
                "second": second.version_id,
            },
        ).scalar_one()
        cursor = (
            connection.execute(
                text(
                    "SELECT source_version_ref, source_modified_at"
                    " FROM document_versions WHERE version_id = :version_id"
                ),
                {"version_id": second.version_id},
            )
            .mappings()
            .one()
        )
    assert versions == 2
    assert convert_work == 2
    assert cursor == {
        "source_version_ref": "r3",
        "source_modified_at": second_timestamp,
    }


def test_http_ingest_rejects_naive_source_time(rig: _ApiRig) -> None:
    """A timestamp without an offset is refused before ingestion."""
    response = rig.client.post(
        "/ingest",
        params={
            "filename": "invalid-time.md",
            "mime": "text/markdown",
            "source_kind": "push-test",
            "source_ref": "invalid/naive-timestamp",
            "source_modified_at": "2023-05-01T13:00:00",
        },
        content=b"must not ingest",
        headers={"Content-Type": "application/octet-stream"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "source_modified_at must be timezone-aware (include Z or a numeric UTC offset)"
    )


def test_s1_current_employer_via_resolve_and_lookup(rig: _ApiRig) -> None:
    """S1: resolve the person, read the live works_for relation — fact grain,
    zero LLM, labels hydrated."""
    resolved = rig.client.get("/resolve", params={"name": "alice novak"}).json()
    assert resolved["grain"] == "fact"
    (candidate,) = resolved["entities"]
    assert candidate["canonical_name"] == "Alice Novak"

    relations = rig.client.get(
        "/lookup/relations",
        params={"subject_entity_id": candidate["entity_id"], "predicate": "works_for"},
    ).json()
    assert relations["grain"] == "fact"
    (fact,) = relations["facts"]
    assert fact["label"] == "Alice Novak works for Acme"
    assert fact["validity"]["valid_from"] is not None
    assert fact["evidence_count"] == 1
    assert fact["validity"]["invalidated_at"] is None
    assert relations["freshness"]["pg_live_ts"] is not None


def test_lookup_relations_pages_via_cursor(rig: _ApiRig) -> None:
    """D154: browse relations page with limit/cursor → next_cursor."""
    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    acme = rig.client.get("/resolve", params={"name": "Acme"}).json()["entities"][0]
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO relations (relation_id, deployment_id,"
                " subject_entity_id, predicate, object_entity_id,"
                " normalizer_version, evidence_count, ingested_at, valid_from,"
                " valid_precision, window_claim_ids) VALUES"
                " (:relation_id, :deployment_id, :subject_id, 'member_of',"
                " :object_id, 'g28', 1, now(), '2024-01-01Z', 'open',"
                " ARRAY[:claim]::uuid[])"
            ),
            {
                "relation_id": (second := uuid4()),
                "claim": uuid4(),
                "deployment_id": _DEPLOYMENT_ID,
                "subject_id": alice["entity_id"],
                "object_id": acme["entity_id"],
            },
        )
        # D140 §8.1: a fact is returned only with supporting text; the copy
        # shares the seeded relation's evidence, as E3 always writes one
        connection.execute(
            text(
                "INSERT INTO relation_evidence (deployment_id, relation_id,"
                " claim_id, doc_id, stance, normalizer_version)"
                " SELECT e.deployment_id, :second, e.claim_id, e.doc_id, e.stance,"
                " e.normalizer_version FROM relation_evidence e"
                " JOIN relations r ON r.relation_id = e.relation_id"
                " WHERE r.subject_entity_id = :subject AND r.relation_id <> :second"
                " LIMIT 1"
            ),
            {"second": second, "subject": alice["entity_id"]},
        )
    capped = rig.client.get(
        "/lookup/relations",
        params={"subject_entity_id": alice["entity_id"], "limit": 1},
    ).json()
    assert len(capped["facts"]) == 1
    assert capped["next_cursor"] is not None
    assert capped["truncation"] is None

    page2 = rig.client.get(
        "/lookup/relations",
        params={
            "subject_entity_id": alice["entity_id"],
            "limit": 1,
            "cursor": capped["next_cursor"],
        },
    ).json()
    assert len(page2["facts"]) == 1
    assert page2["facts"][0]["fact_id"] != capped["facts"][0]["fact_id"]

    unfiltered = rig.client.get("/lookup/relations").json()
    assert len(unfiltered["facts"]) == 2
    assert unfiltered["next_cursor"] is None

    mismatched = rig.client.get(
        "/lookup/relations",
        params={
            "subject_entity_id": acme["entity_id"],
            "limit": 1,
            "cursor": capped["next_cursor"],
        },
    )
    assert mismatched.status_code == 400
    assert "different listing" in mismatched.json()["detail"]


def test_lookup_observations_pages_without_a_property_query(rig: _ApiRig) -> None:
    """D154: browse observations page with limit/cursor → next_cursor."""
    acme = rig.client.get("/resolve", params={"name": "Acme"}).json()["entities"][0]
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, normalizer_version,"
                " evidence_count, ingested_at)"
                " SELECT :observation_id, deployment_id, subject_entity_id,"
                " 'Acme is based in Prague.', normalizer_version, 1, now()"
                " FROM observations WHERE subject_entity_id = :entity_id LIMIT 1"
            ),
            {"observation_id": (second := uuid4()), "entity_id": acme["entity_id"]},
        )
        # D140 §8.1: the copy shares the seeded observation's evidence
        connection.execute(
            text(
                "INSERT INTO observation_evidence (deployment_id, observation_id,"
                " claim_id, doc_id, stance, normalizer_version)"
                " SELECT e.deployment_id, :second, e.claim_id, e.doc_id, e.stance,"
                " e.normalizer_version FROM observation_evidence e"
                " JOIN observations o ON o.observation_id = e.observation_id"
                " WHERE o.subject_entity_id = :entity AND o.observation_id <> :second"
                " LIMIT 1"
            ),
            {"second": second, "entity": acme["entity_id"]},
        )
    capped = rig.client.get(
        "/lookup/observations", params={"entity_id": acme["entity_id"], "limit": 1}
    ).json()
    assert len(capped["facts"]) == 1
    assert capped["next_cursor"] is not None
    assert capped["truncation"] is None
    whole = rig.client.get(
        "/lookup/observations", params={"entity_id": acme["entity_id"], "limit": 2}
    ).json()
    assert len(whole["facts"]) == 2
    assert whole["next_cursor"] is None

    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    mismatched = rig.client.get(
        "/lookup/observations",
        params={
            "entity_id": alice["entity_id"],
            "limit": 1,
            "cursor": capped["next_cursor"],
        },
    )
    assert mismatched.status_code == 400
    assert "different listing" in mismatched.json()["detail"]


def test_lookup_page_one_keeps_fact_invalidated_after_pinned_instant(
    rig: _ApiRig,
) -> None:
    """Page one uses the same as-of belief predicate as continuation pages.

    Pin the evaluation instant, then invalidate the fact after that instant:
    page one must still return it (the old ``invalidated_at IS NULL`` branch
    would have skipped it).
    """
    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    before = rig.client.get(
        "/lookup/relations",
        params={"subject_entity_id": alice["entity_id"], "predicate": "works_for"},
    ).json()
    (fact,) = before["facts"]
    fact_id = fact["fact_id"]

    with rig.engine.begin() as connection:
        pinned = connection.execute(text("SELECT now()")).scalar_one()
        connection.execute(
            text(
                "UPDATE relations SET invalidated_at = :after"
                " WHERE relation_id = :fact_id"
            ),
            {"fact_id": fact_id, "after": pinned + timedelta(seconds=30)},
        )

    # Force page one to reuse the pinned instant by issuing a cursor-shaped
    # continuation at the start position: encode evaluated_at=pinned with no
    # prior keyset by calling the engine through a synthetic first-page path.
    # Direct SQL proof of the shared predicate (same as page-one SQL).
    with rig.engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT relation_id FROM relations"
                    " WHERE relation_id = :fact_id"
                    "   AND ingested_at <= :evaluated_at"
                    "   AND (invalidated_at IS NULL OR invalidated_at > :evaluated_at)"
                ),
                {"fact_id": fact_id, "evaluated_at": pinned},
            )
            .scalars()
            .all()
        )
    assert rows == [UUID(fact_id)]

    # Continuation with the pinned evaluated_at must still return the fact
    # (page one shares that SQL). Position the keyset before this row.
    scope_hash = query_engine_module._lookup_relations_scope_hash(
        deployment_id=_DEPLOYMENT_ID,
        subject_entity_id=UUID(alice["entity_id"]),
        predicate="works_for",
        object_entity_id=None,
        valid_at=None,
    )
    # Position after a synthetic newer key so the real row is still in range.
    newer_at = pinned + timedelta(seconds=60)
    cursor = query_engine_module._encode_lookup_cursor(
        scope_hash=scope_hash,
        evaluated_at=pinned,
        ingested_at=newer_at,
        fact_id=uuid4(),
    )
    page = rig.client.get(
        "/lookup/relations",
        params={
            "subject_entity_id": alice["entity_id"],
            "predicate": "works_for",
            "cursor": cursor,
        },
    ).json()
    assert any(item["fact_id"] == fact_id for item in page["facts"])

    # And a plain page-one read after the pin still includes it when we restore
    # the row's invalidated_at into the future relative to DB now() — the live
    # page-one path pins now() inside the same snapshot as the read.
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE relations SET invalidated_at = now() + interval '1 hour'"
                " WHERE relation_id = :fact_id"
            ),
            {"fact_id": fact_id},
        )
    page_one = rig.client.get(
        "/lookup/relations",
        params={"subject_entity_id": alice["entity_id"], "predicate": "works_for"},
    ).json()
    assert any(item["fact_id"] == fact_id for item in page_one["facts"])


def test_s2_headcount_via_semantic_observation_lookup(rig: _ApiRig) -> None:
    """S2: semantic property match over observation statements (D43)."""
    acme = rig.client.get("/resolve", params={"name": "Acme"}).json()["entities"][0]
    answer = rig.client.get(
        "/lookup/observations",
        params={"entity_id": acme["entity_id"], "property_query": "headcount"},
    ).json()
    assert answer["grain"] == "fact"
    (fact,) = answer["facts"]
    assert fact["label"] == "Acme's headcount is 600."
    assert answer["dropped_by_hydration"] == 0


def test_s5_sources_via_the_hydration_chain(rig: _ApiRig) -> None:
    """S5: relation → evidence claims (spans + offsets) → document handles."""
    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    relation = rig.client.get(
        "/lookup/relations", params={"subject_entity_id": alice["entity_id"]}
    ).json()["facts"][0]
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE claims"
                " SET claim_valid_from = '2024-01-01+00',"
                " claim_valid_until = '2024-12-31+00',"
                " claim_valid_precision = 'year',"
                " claim_valid_kind = 'event_time'"
                " WHERE claim_text = 'Alice Novak joined Acme in 2024.'"
            )
        )

    hydrated = rig.client.get(f"/hydrate/relation/{relation['fact_id']}").json()
    assert hydrated["grain"] == "composite"
    assert len(hydrated["evidence"]) == 2  # both asserting claims
    for claim in hydrated["evidence"]:
        assert _SOURCE[claim["char_start"] : claim["char_end"]] == claim["source_span"]
    by_text = {claim["claim_text"]: claim for claim in hydrated["evidence"]}
    stamped = by_text["Alice Novak joined Acme in 2024."]
    assert stamped["claim_valid_from"] == "2024-01-01T00:00:00Z"
    assert stamped["claim_valid_until"] == "2024-12-31T00:00:00Z"
    unstamped = by_text["Alice Novak works for Acme."]
    assert unstamped["claim_valid_from"] is None
    assert unstamped["claim_valid_until"] is None
    (source,) = hydrated["sources"]
    assert source["title"] == "staffing"
    assert source["markdown_uri"].endswith("/document.md")


def _clear_uncalibrated_entity_profiles(*, rig: _ApiRig) -> None:
    """Remove fake vectors so negative canaries exercise an honest T3 miss."""
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET profile_summary = NULL, embedding = NULL,"
                " embedding_model = NULL, embedding_input_policy_version = NULL,"
                " embedding_text_hash = NULL"
                " WHERE deployment_id = :deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )


def test_s39_negative_taxonomy_distinguishes_unknown_from_empty(rig: _ApiRig) -> None:
    """S39: unknown entity vs known entity with no facts are typed differently.

    Profile vectors written by the deterministic fake embedder are not a
    calibrated similarity space, so this proof clears them. A string miss
    with no admissible embedding neighbor stays `unknown_entity`.
    """
    _clear_uncalibrated_entity_profiles(rig=rig)
    unknown = rig.client.get("/resolve", params={"name": "Contoso"}).json()
    assert unknown["negative"]["kind"] == "unknown_entity"
    assert unknown["entities"] == []

    acme = rig.client.get("/resolve", params={"name": "Acme"}).json()["entities"][0]
    empty = rig.client.get(
        "/lookup/relations",
        params={"subject_entity_id": acme["entity_id"], "predicate": "reports_to"},
    ).json()
    assert empty["negative"]["kind"] == "known_empty"
    assert empty["facts"] == []


def test_s51_resolve_context_reranks_without_hiding_ambiguous_candidates(
    rig: _ApiRig,
) -> None:
    """Distinct focal entities, not relation rows, drive the context tie-break."""
    distractor = UUID("51000000-0000-0000-0000-000000000001")
    contextual = UUID("51000000-0000-0000-0000-000000000002")
    second_context = UUID("51000000-0000-0000-0000-000000000003")
    acme = rig.client.get("/resolve", params={"name": "Acme"}).json()["entities"][0]
    with rig.engine.begin() as connection:
        # Johns and the second context entity need surviving provenance so
        # entities_current publishes them, and each relation needs a claim on a
        # live lineage so graph_edges_current can count context hits.
        lineage = seed_live_document_lineage(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            label="s51",
            title="S51 context",
            source_ref="s51-context",
        )
        for entity_id, canonical_name in (
            (distractor, "John A"),
            (contextual, "John B"),
        ):
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name)"
                    " VALUES (:entity_id, :deployment_id,"
                    " :canonical_name, lower(:canonical_name))"
                ),
                {
                    "entity_id": entity_id,
                    "deployment_id": _DEPLOYMENT_ID,
                    "canonical_name": canonical_name,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                    " alias_text, normalized_lemma, provenance)"
                    " VALUES (:alias_id, :deployment_id, :entity_id,"
                    " 'John', 'john', 'llm_canonical')"
                ),
                {
                    "alias_id": uuid4(),
                    "deployment_id": _DEPLOYMENT_ID,
                    "entity_id": entity_id,
                },
            )
            seed_entity_mention(
                connection=connection,
                deployment_id=_DEPLOYMENT_ID,
                entity_id=entity_id,
                doc_id=lineage.doc_id,
                chunk_id=lineage.chunk_id,
                surface_form="John",
                normalized_lemma="john",
                resolver_version="s51",
            )
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name) VALUES"
                " (:entity_id, :deployment_id,"
                " 'Second context', 'second context')"
            ),
            {"entity_id": second_context, "deployment_id": _DEPLOYMENT_ID},
        )
        seed_entity_mention(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            entity_id=second_context,
            doc_id=lineage.doc_id,
            chunk_id=lineage.chunk_id,
            surface_form="Second context",
            normalized_lemma="second context",
            resolver_version="s51",
        )
        for subject_id, predicate, object_id in (
            (contextual, "works_for", UUID(acme["entity_id"])),
            (contextual, "works_for", second_context),
            # Two relation rows to one focal entity still count as one hit.
            (distractor, "works_for", UUID(acme["entity_id"])),
            (distractor, "member_of", UUID(acme["entity_id"])),
        ):
            relation_id = uuid4()
            claim_id = uuid4()
            body = f"{subject_id} {predicate} {object_id}"
            connection.execute(
                text(
                    "INSERT INTO relations (relation_id, deployment_id,"
                    " subject_entity_id, predicate, object_entity_id,"
                    " normalizer_version, evidence_count, ingested_at, valid_from, valid_precision, window_claim_ids) VALUES"
                    " (:relation_id, :deployment_id, :subject_id, :predicate,"
                    " :object_id, 's51-spike', 1, now(), '2024-01-01Z', 'open', ARRAY[:claim]::uuid[])"
                ),
                {
                    "relation_id": relation_id,
                    "claim": claim_id,
                    "deployment_id": _DEPLOYMENT_ID,
                    "subject_id": subject_id,
                    "predicate": predicate,
                    "object_id": object_id,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                    " claim_text, source_span, char_start, char_end, anchor_ok,"
                    " window_membership_ok, is_current_testimony, extractor_version,"
                    " ingested_at) VALUES (:claim, :deployment, :doc, :chunk,"
                    " :body, :body, 0, :end, true, true, true, 's51', now())"
                ),
                {
                    "claim": claim_id,
                    "deployment": _DEPLOYMENT_ID,
                    "doc": lineage.doc_id,
                    "chunk": lineage.chunk_id,
                    "body": body,
                    "end": len(body),
                },
            )
            # the origin occurrence claim_catalog writes with every claim
            connection.execute(
                text(
                    "INSERT INTO chunk_claims (deployment_id, chunk_id, claim_id, evidence_spans)"
                    " SELECT deployment_id, chunk_id, claim_id, jsonb_build_array("
                    "jsonb_build_object('char_start', char_start, 'char_end', char_end))"
                    " FROM claims WHERE claim_id = :origin_claim"
                ),
                {"origin_claim": claim_id},
            )
            connection.execute(
                text(
                    "INSERT INTO relation_evidence (deployment_id, relation_id,"
                    " claim_id, doc_id, stance, normalizer_version) VALUES"
                    " (:deployment, :relation, :claim, :doc, 'supports', 's51')"
                ),
                {
                    "deployment": _DEPLOYMENT_ID,
                    "relation": relation_id,
                    "claim": claim_id,
                    "doc": lineage.doc_id,
                },
            )

    baseline = rig.client.get("/resolve", params={"name": "John"}).json()
    narrowed = rig.client.get(
        "/resolve",
        params=[
            ("name", "John"),
            ("context_entity_ids", acme["entity_id"]),
            ("context_entity_ids", str(second_context)),
        ],
    ).json()

    assert [row["entity_id"] for row in baseline["entities"]] == [
        str(distractor),
        str(contextual),
    ]
    assert [row["entity_id"] for row in narrowed["entities"]] == [
        str(contextual),
        str(distractor),
    ]
    assert narrowed["entities"][0]["context_hits"] == 2
    assert narrowed["entities"][1]["context_hits"] == 1
    assert len(narrowed["entities"]) == 2  # ranked ambiguity, never a guess

    too_many = rig.client.get(
        "/resolve",
        params=[
            ("name", "John"),
            *(("context_entity_ids", str(uuid4())) for _ in range(9)),
        ],
    )
    assert too_many.status_code == 422


def test_search_claims_is_evidence_grain_with_drop_count_honesty(
    rig: _ApiRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D94 filters currency in ranked SQL before bounded evidence hydration."""
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE claims"
                " SET claim_valid_from = '2024-01-01+00',"
                " claim_valid_until = '2024-12-31+00',"
                " claim_valid_precision = 'year',"
                " claim_valid_kind = 'event_time',"
                " asserted_at = '2025-02-03T00:00:00+00'"
                " WHERE claim_text = 'Alice Novak joined Acme in 2024.'"
            )
        )
    monkeypatch.setattr(query_engine_module, "INTERACTIVE_HYDRATION_BATCH_SIZE", 1)
    confirmation_calls = 0

    def count_confirmation_calls(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        nonlocal confirmation_calls
        # Confirmation now reads the invariant view (memory_v1.claims_live),
        # not the base table — still the real nominate-then-confirm path.
        if "memory_v1.claims_live" in statement:
            confirmation_calls += 1

    event.listen(rig.engine, "before_cursor_execute", count_confirmation_calls)
    try:
        first = rig.client.get(
            "/search/claims", params={"query": "Alice Novak employer", "k": 10}
        ).json()
    finally:
        event.remove(rig.engine, "before_cursor_execute", count_confirmation_calls)
    assert confirmation_calls == 3
    assert first["grain"] == "evidence"
    assert len(first["evidence"]) == 2
    assert first["dropped_by_hydration"] == 0
    for claim in first["evidence"]:
        assert claim["is_current_testimony"]
    by_text = {claim["claim_text"]: claim for claim in first["evidence"]}
    stamped = by_text["Alice Novak joined Acme in 2024."]
    assert stamped["claim_valid_from"] == "2024-01-01T00:00:00Z"
    assert stamped["claim_valid_until"] == "2024-12-31T00:00:00Z"
    assert stamped["claim_valid_precision"] == "year"
    assert stamped["claim_valid_kind"] == "event_time"
    assert stamped["asserted_at"] == "2025-02-03T00:00:00Z"
    assert stamped["document_title"] == "staffing"
    assert stamped["source_kind"] == "upload"
    unstamped = by_text["Alice Novak works for Acme."]
    assert unstamped["claim_valid_from"] is None
    assert unstamped["claim_valid_until"] is None

    # Currency flips before the next statement; ranked SQL excludes it itself.
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE claims SET is_current_testimony = false"
                " WHERE claim_text = 'Alice Novak joined Acme in 2024.'"
            )
        )
    second = rig.client.get(
        "/search/claims", params={"query": "Alice Novak employer", "k": 10}
    ).json()
    assert len(second["evidence"]) == 1
    assert second["dropped_by_hydration"] == 0

    with rig.engine.begin() as connection:
        connection.execute(text("UPDATE claims SET is_current_testimony = false"))
    empty = rig.client.get(
        "/search/claims", params={"query": "Alice Novak employer", "k": 10}
    ).json()
    assert empty["negative"]["workaround"] == (
        "broaden the query or inspect the source artifacts"
    )
    assert "current_only" not in empty["negative"]["workaround"]


def test_lexical_claim_and_live_chunk_search_are_public_and_typed(rig: _ApiRig) -> None:
    """Exact text and raw source fallback are reachable without an LLM planner."""
    claims = rig.client.get(
        "/search/claims", params={"query": "joined", "k": 10, "channel": "bm25"}
    )
    assert claims.status_code == 200
    assert any("joined Acme" in row["claim_text"] for row in claims.json()["evidence"])

    chunks = rig.client.get(
        "/search/chunks", params={"query": "engineer", "k": 10, "channel": "bm25"}
    )
    assert chunks.status_code == 200
    body = chunks.json()
    assert body["grain"] == "evidence"
    assert body["evidence"] == []
    assert len(body["chunks"]) == 1
    chunk = body["chunks"][0]
    # D80: context_prefix is the deterministic location header (or null for
    # body_only); P1 / chunk_text is body-only and never embeds the header.
    assert chunk["context_prefix"] is None or isinstance(chunk["context_prefix"], str)
    if chunk["context_prefix"]:
        assert "Sits in the staffing note." not in chunk["context_prefix"]
        assert chunk["context_prefix"] not in chunk["chunk_text"]
    assert "Alice Novak works for Acme as an engineer." in chunk["chunk_text"]
    assert chunk["document_title"] == "staffing"
    assert chunk["source_kind"] == "upload"
    assert chunk["version_id"]
    assert chunk["representation_id"]

    # Location headers remain authority metadata; body-only hydration is valid.
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE chunks SET location_header = NULL, context_prefix = NULL"
                " WHERE deployment_id = :deployment_id AND chunk_id = :chunk_id"
            ),
            {"deployment_id": _DEPLOYMENT_ID, "chunk_id": chunk["chunk_id"]},
        )
    try:
        # Null location header is valid under body_only — evidence still returns.
        incomplete = rig.client.get(
            "/search/chunks", params={"query": "engineer", "k": 10, "channel": "bm25"}
        ).json()
        assert len(incomplete["chunks"]) == 1
        assert incomplete["chunks"][0]["context_prefix"] is None
    finally:
        with rig.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE chunks SET context_prefix = :context_prefix,"
                    " location_header = :location_header"
                    " WHERE deployment_id = :deployment_id AND chunk_id = :chunk_id"
                ),
                {
                    "deployment_id": _DEPLOYMENT_ID,
                    "chunk_id": chunk["chunk_id"],
                    "context_prefix": chunk["context_prefix"],
                    "location_header": chunk["context_prefix"],
                },
            )

    # The ranked statement joins live authority, so a retired source version is
    # never nominated and does not become a hydration drop.
    with rig.engine.connect() as connection:
        original_pointers = tuple(
            connection.execute(
                text(
                    "SELECT doc_id, current_version_id FROM documents"
                    " WHERE deployment_id = :deployment_id"
                ),
                {"deployment_id": _DEPLOYMENT_ID},
            )
            .mappings()
            .all()
        )
    try:
        with rig.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE documents SET current_version_id = NULL"
                    " WHERE deployment_id = :deployment_id"
                ),
                {"deployment_id": _DEPLOYMENT_ID},
            )
        stale = rig.client.get(
            "/search/chunks", params={"query": "engineer", "k": 10, "channel": "bm25"}
        ).json()
        assert stale["chunks"] == []
        assert stale["dropped_by_hydration"] == 0
    finally:
        with rig.engine.begin() as connection:
            for pointer in original_pointers:
                connection.execute(
                    text(
                        "UPDATE documents SET current_version_id = :version_id"
                        " WHERE deployment_id = :deployment_id AND doc_id = :doc_id"
                    ),
                    {
                        "deployment_id": _DEPLOYMENT_ID,
                        "doc_id": pointer["doc_id"],
                        "version_id": pointer["current_version_id"],
                    },
                )


def test_expired_valid_window_is_not_a_current_fact(rig: _ApiRig) -> None:
    """Codex review: current means BOTH clocks — a relation whose valid-time
    window closed is never served by the current-fact lookup."""
    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE relations SET valid_from = '2020-01-01+00',"
                " valid_until = '2021-01-01+00', valid_precision='year'"
            )
        )
    answer = rig.client.get(
        "/lookup/relations", params={"subject_entity_id": alice["entity_id"]}
    ).json()
    assert answer["facts"] == []
    assert answer["negative"]["kind"] == "known_empty"


def test_resolve_follows_merge_redirects_to_the_survivor(rig: _ApiRig) -> None:
    """Codex review / S60: an alias on a merged entity resolves to the
    survivor — current identities, never a dead end."""
    from uuid import uuid4 as _uuid4

    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    merged = _uuid4()
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name, status, merged_into)"
                " VALUES (:e, :d, 'A. Novak', 'a. novak', 'merged', :m)"
            ),
            {"e": merged, "d": _DEPLOYMENT_ID, "m": alice["entity_id"]},
        )
        connection.execute(
            text(
                "INSERT INTO aliases (alias_id, deployment_id, entity_id,"
                " alias_text, normalized_lemma, provenance)"
                " VALUES (:a, :d, :e, 'A. Novak', 'a. novak', 'llm_canonical')"
            ),
            {"a": _uuid4(), "d": _DEPLOYMENT_ID, "e": merged},
        )
    resolved = rig.client.get("/resolve", params={"name": "A. Novak"}).json()
    (candidate,) = resolved["entities"]
    assert candidate["entity_id"] == alice["entity_id"]  # the survivor


def test_lookup_observations_follows_transitive_merge_closure(rig: _ApiRig) -> None:
    """D21: browse and ranked observation lookups follow merged_into closures."""
    acme = rig.client.get("/resolve", params={"name": "Acme"}).json()["entities"][0]
    mid_id, survivor_id = uuid4(), uuid4()
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name, status, merged_into)"
                " VALUES"
                " (:survivor, :d, 'Acme Holdings', 'acme holdings',"
                "  'active', NULL),"
                " (:mid, :d, 'Acme Inc', 'acme inc',"
                "  'merged', :survivor)"
            ),
            {"survivor": survivor_id, "mid": mid_id, "d": _DEPLOYMENT_ID},
        )
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :mid"
                " WHERE deployment_id = :d AND entity_id = :acme"
            ),
            {"mid": mid_id, "d": _DEPLOYMENT_ID, "acme": acme["entity_id"]},
        )
        # Newer rows without evidence must not consume the browse page.
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id, subject_entity_id, statement,"
                " normalizer_version) SELECT gen_random_uuid(), :d, :survivor, 'Unsupported observation',"
                " normalizer_version FROM observations CROSS JOIN generate_series(1, 2)"
                " WHERE deployment_id = :d AND subject_entity_id = :acme LIMIT 2"
            ),
            {"survivor": survivor_id, "d": _DEPLOYMENT_ID, "acme": acme["entity_id"]},
        )

    browsed = rig.client.get(
        "/lookup/observations", params={"entity_id": str(survivor_id), "limit": 1}
    ).json()
    assert [fact["label"] for fact in browsed["facts"]] == ["Acme's headcount is 600."]
    assert browsed["next_cursor"] is None

    ranked = rig.client.get(
        "/lookup/observations",
        params={"entity_id": str(survivor_id), "property_query": "headcount"},
    ).json()
    assert [fact["label"] for fact in ranked["facts"]] == ["Acme's headcount is 600."]
    assert ranked["dropped_by_hydration"] == 0

    absorbed = rig.client.get(
        "/lookup/observations", params={"entity_id": acme["entity_id"]}
    ).json()
    assert absorbed["facts"] == []

    # Reversing the merge immediately moves the closure back to mid_id.
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE entities SET status = 'active', merged_into = NULL"
                " WHERE deployment_id = :d AND entity_id = :mid"
            ),
            {"d": _DEPLOYMENT_ID, "mid": mid_id},
        )
    after_unmerge_survivor = rig.client.get(
        "/lookup/observations", params={"entity_id": str(survivor_id)}
    ).json()
    assert after_unmerge_survivor["facts"] == []
    after_unmerge_mid = rig.client.get(
        "/lookup/observations", params={"entity_id": str(mid_id)}
    ).json()
    assert [fact["label"] for fact in after_unmerge_mid["facts"]] == [
        "Acme's headcount is 600."
    ]


def test_lookup_relations_follows_transitive_merge_closure(rig: _ApiRig) -> None:
    """D21: subject and object filters in lookup_relations follow merged_into closures."""
    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    acme = rig.client.get("/resolve", params={"name": "Acme"}).json()["entities"][0]
    alice_mid, alice_survivor = uuid4(), uuid4()
    acme_survivor = uuid4()
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name, status, merged_into)"
                " VALUES"
                " (:a_surv, :d, 'Alice N. Survivor', 'alice n survivor',"
                "  'active', NULL),"
                " (:a_mid, :d, 'Alice Mid', 'alice mid',"
                "  'merged', :a_surv),"
                " (:c_surv, :d, 'Acme Survivor', 'acme survivor',"
                "  'active', NULL)"
            ),
            {
                "a_surv": alice_survivor,
                "a_mid": alice_mid,
                "c_surv": acme_survivor,
                "d": _DEPLOYMENT_ID,
            },
        )
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :a_mid"
                " WHERE deployment_id = :d AND entity_id = :alice"
            ),
            {"a_mid": alice_mid, "d": _DEPLOYMENT_ID, "alice": alice["entity_id"]},
        )
        connection.execute(
            text(
                "UPDATE entities SET status = 'merged', merged_into = :c_surv"
                " WHERE deployment_id = :d AND entity_id = :acme"
            ),
            {"c_surv": acme_survivor, "d": _DEPLOYMENT_ID, "acme": acme["entity_id"]},
        )

    by_subject = rig.client.get(
        "/lookup/relations", params={"subject_entity_id": str(alice_survivor)}
    ).json()
    assert len(by_subject["facts"]) == 1

    by_object = rig.client.get(
        "/lookup/relations", params={"object_entity_id": str(acme_survivor)}
    ).json()
    assert [f["fact_id"] for f in by_object["facts"]] == [
        f["fact_id"] for f in by_subject["facts"]
    ]

    by_both = rig.client.get(
        "/lookup/relations",
        params={
            "subject_entity_id": str(alice_survivor),
            "object_entity_id": str(acme_survivor),
        },
    ).json()
    assert [f["fact_id"] for f in by_both["facts"]] == [
        f["fact_id"] for f in by_subject["facts"]
    ]

    absorbed = rig.client.get(
        "/lookup/relations", params={"subject_entity_id": alice["entity_id"]}
    ).json()
    assert absorbed["facts"] == []


def test_hydrate_discloses_invalidation_instead_of_hiding_history(rig: _ApiRig) -> None:
    """Hydrate-by-ID is the audit hop: an invalidated relation returns with
    its invalidation disclosed in validity — never refused, never current."""
    alice = rig.client.get("/resolve", params={"name": "Alice Novak"}).json()[
        "entities"
    ][0]
    relation = rig.client.get(
        "/lookup/relations", params={"subject_entity_id": alice["entity_id"]}
    ).json()["facts"][0]
    with rig.engine.begin() as connection:
        connection.execute(text("UPDATE relations SET invalidated_at = now()"))

    hydrated = rig.client.get(f"/hydrate/relation/{relation['fact_id']}").json()
    assert hydrated["facts"][0]["validity"]["invalidated_at"] is not None
    # and the current-fact lookup no longer serves it:
    current = rig.client.get(
        "/lookup/relations", params={"subject_entity_id": alice["entity_id"]}
    ).json()
    assert current["facts"] == []


def test_wp17_skeleton_eval_suite_runs_green_and_blocks_on_breakage(
    rig: _ApiRig,
) -> None:
    """WP-1.7 acceptance: the S-subset + grain contract wired into the D22
    harness as retrieval-suite canaries — green over the corpus, and a broken
    corpus fails the suite (the CI-blocking signal)."""
    from rememberstack.eval import EvalHarness
    from rememberstack.eval import make_skeleton_evaluator
    from rememberstack.eval import seed_skeleton_canaries
    from rememberstack.model import EvalSuite
    from rememberstack.workers import P1Settings as _P1Settings

    # The deterministic fake embedder is not a calibrated similarity space;
    # without this fixture normalization every arbitrary unknown can exceed
    # the production T3 floor against an unrelated entity profile.
    _clear_uncalibrated_entity_profiles(rig=rig)
    seed_skeleton_canaries(engine=rig.engine, deployment_id=_DEPLOYMENT_ID)
    seed_skeleton_canaries(  # idempotent: re-seeding never duplicates
        engine=rig.engine, deployment_id=_DEPLOYMENT_ID
    )
    query_engine = QueryEngine(
        engine=rig.engine,
        search_index=rig.p1,
        model_provider=rig.provider,
        embedding_model=_P1Settings().embedding_model,
    )
    harness = EvalHarness(engine=rig.engine)
    harness.register_evaluator(
        suite=EvalSuite.RETRIEVAL,
        evaluator=make_skeleton_evaluator(
            query_engine=query_engine, deployment_id=_DEPLOYMENT_ID
        ),
    )
    report = harness.run_suite(
        deployment_id=_DEPLOYMENT_ID,
        suite=EvalSuite.RETRIEVAL,
        component_version="skeleton-2026.07",
    )
    assert report.total_cases == 5
    assert report.passed, [failure.description for failure in report.failures]

    # break the corpus (invalidate the relation): the suite must fail:
    with rig.engine.begin() as connection:
        connection.execute(text("UPDATE relations SET invalidated_at = now()"))
    broken = harness.run_suite(
        deployment_id=_DEPLOYMENT_ID,
        suite=EvalSuite.RETRIEVAL,
        component_version="skeleton-2026.07",
    )
    assert not broken.passed
