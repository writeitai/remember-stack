"""Interactive reads complete with one database session at a time (D91, D142).

A host may give each deployment database a small, fixed number of sessions
(PgBouncer's ``max_db_connections`` in the managed cloud). A read that holds
its retrieval snapshot while it opens a second session, for example to write
the cost receipt of the query embedding it made inside the snapshot, can
then wait for a session that only its own kind holds. Here every engine the
reads use is one pool of exactly one session: any read that needs two at
once times out instead of completing.
"""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import BaseModel
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text

from rememberstack.adapters import BoundedPostgresReadPool
from rememberstack.adapters.postgres_p1 import PostgresP1Index
from rememberstack.adapters.testing.model_provider import FakeModelProvider
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.spine import CANONICAL_OPERATIONS
from rememberstack.spine.deployment_bootstrap import DeploymentBootstrapper
from rememberstack.spine.settings import load_database_settings
from rememberstack.spine.surface_cost import SqlSurfaceCostRecorder
from rememberstack.surfaces import GraphQueries
from rememberstack.surfaces.operation_executor import OperationExecutor
from rememberstack.surfaces.query_engine import QueryEngine
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("22222222-2222-2222-2222-222222222222")
_MODEL = "toy"


@pytest.fixture()
def database_url() -> Iterator[str]:
    """Structural head on the integration database, one deployment, all channels."""
    try:
        url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for session-budget proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    setup = create_engine(url)
    try:
        with setup.begin() as connection:
            connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
        DeploymentBootstrapper(engine=setup).bootstrap_deployment(
            deployment_input=DeploymentBootstrapInput(
                deployment_id=_DEPLOYMENT_ID,
                slug="session-budget",
                name="Session budget proofs",
                default_language="en",
                raw_bucket="mem://raw",
                artifacts_bucket="mem://artifacts",
                corpusfs_bucket="mem://corpusfs",
            )
        )
        PostgresP1Index(engine=setup, embedding_model=_MODEL).configure_channels(
            deployment_id=_DEPLOYMENT_ID, include_entity=True
        )
    finally:
        setup.dispose()
    yield url


def _boundaries(answer: object) -> list[object]:
    """Every ``boundary`` negative anywhere in a read's answer.

    A read that cannot get a session inside its budget answers ``boundary``
    instead of raising, so the answers themselves must be checked.
    """
    dumped = answer.model_dump(mode="json") if isinstance(answer, BaseModel) else answer
    found: list[object] = []

    def walk(value: object) -> None:
        if isinstance(value, dict):
            if value.get("kind") == "boundary":
                found.append(value)
            for item in value.values():
                walk(item)
        elif isinstance(value, list | tuple):
            for item in value:
                walk(item)

    walk(dumped)
    return found


def test_reads_complete_with_one_session(database_url: str) -> None:
    """Search, nomination, lookup, resolve, operations and graph reads hold one session.

    Each answer is a real answer (no ``boundary``), each read that embeds made
    its provider call, and every provider call has its receipt, written once
    the read released its session.
    """
    single = create_engine(database_url, pool_size=1, max_overflow=0, pool_timeout=3)
    try:
        read_pool = BoundedPostgresReadPool(
            engine=single, max_concurrency=1, pool_wait_seconds=3.0
        )
        provider = FakeModelProvider()
        query = QueryEngine(
            engine=single,
            search_index=PostgresP1Index(
                engine=single, embedding_model=_MODEL, read_pool=read_pool
            ),
            model_provider=provider,
            embedding_model=_MODEL,
            fact_read_pool=read_pool,
            surface_cost=SqlSurfaceCostRecorder(
                engine=single, deployment_id=_DEPLOYMENT_ID
            ),
        )
        graph = GraphQueries(
            engine=single, deployment_id=_DEPLOYMENT_ID, pool_wait_seconds=3.0
        )
        executor = OperationExecutor(query_engine=query, graph_queries=graph)
        operations = {
            operation.name.value: operation for operation in CANONICAL_OPERATIONS
        }

        answers: list[object] = []
        for channel in ("semantic", "bm25"):
            answers.append(
                query.search_claims(
                    deployment_id=_DEPLOYMENT_ID, query="claims", channel=channel
                )
            )
            answers.append(
                query.search_chunks(
                    deployment_id=_DEPLOYMENT_ID, query="chunks", channel=channel
                )
            )
        answers.append(
            query.nominate_claims(
                deployment_id=_DEPLOYMENT_ID, query="nominated claims"
            )
        )
        answers.append(
            query.nominate_chunks(
                deployment_id=_DEPLOYMENT_ID, query="nominated chunks"
            )
        )
        answers.append(
            query.lookup_observations(
                deployment_id=_DEPLOYMENT_ID,
                entity_id=uuid4(),
                property_query="headcount",
            )
        )
        answers.append(query.resolve(deployment_id=_DEPLOYMENT_ID, name="Acme"))
        for name in ("claims_and_sources_context", "facts_context", "combined_context"):
            answers.append(
                executor.execute(
                    deployment_id=_DEPLOYMENT_ID,
                    operation=operations[name],
                    arguments={"query": f"{name} question"},
                )
            )
        answers.append(graph.neighborhood(entity_id=uuid4()))
        answers.append(graph.path(from_entity_id=uuid4(), to_entity_id=uuid4()))
        answers.append(graph.citation_path(from_doc_id=uuid4(), to_doc_id=uuid4()))

        assert [_boundaries(answer) for answer in answers] == [[] for _ in answers]
        for text_ in (
            "claims",
            "chunks",
            "nominated claims",
            "nominated chunks",
            "Acme",
            "claims_and_sources_context question",
            "facts_context question",
            "combined_context question",
        ):
            assert text_ in provider.embedded_texts, (text_, provider.embedded_texts)
        with single.connect() as connection:
            receipts = connection.execute(
                text("SELECT count(*) FROM surface_cost_ledger")
            ).scalar_one()
            lost = connection.execute(
                text(
                    "SELECT coalesce(sum(persist_failures + scope_missing), 0)"
                    " FROM surface_cost_meter_state"
                )
            ).scalar_one()
        assert int(receipts) == len(provider.embedded_texts)
        assert int(lost) == 0
    finally:
        single.dispose()


def test_receipts_are_written_after_the_snapshot_is_released(database_url: str) -> None:
    """A semantic search's receipt is persisted only once its snapshot is gone."""
    engine = create_engine(database_url)
    try:
        read_pool = BoundedPostgresReadPool(
            engine=engine, max_concurrency=2, pool_wait_seconds=3.0
        )
        recorder = SqlSurfaceCostRecorder(engine=engine, deployment_id=_DEPLOYMENT_ID)
        provider = FakeModelProvider()
        query = QueryEngine(
            engine=engine,
            search_index=PostgresP1Index(
                engine=engine, embedding_model=_MODEL, read_pool=read_pool
            ),
            model_provider=provider,
            embedding_model=_MODEL,
            fact_read_pool=read_pool,
            surface_cost=recorder,
        )
        in_snapshot: list[bool] = []
        persist = recorder.persist

        def observed(*, parameters: dict[str, object]) -> None:
            """Note whether a snapshot is held while the receipt is written."""
            in_snapshot.append(read_pool.in_snapshot())
            persist(parameters=parameters)

        recorder.persist = observed  # type: ignore[method-assign]
        query.search_claims(deployment_id=_DEPLOYMENT_ID, query="held receipt")
        with engine.connect() as connection:
            receipts = connection.execute(
                text("SELECT count(*) FROM surface_cost_ledger")
            ).scalar_one()
        assert provider.embedded_texts == ["held receipt"]
        assert in_snapshot == [False]
        assert int(receipts) == 1
    finally:
        engine.dispose()
