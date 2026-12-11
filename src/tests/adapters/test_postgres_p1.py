"""Focused D94 proofs for PostgreSQL-native P1 writes and ranked filtering."""

from collections.abc import Iterator
from datetime import datetime
from datetime import timedelta
from datetime import UTC
from pathlib import Path
from typing import Any
from typing import Literal
from unittest.mock import call
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from rememberstack.adapters import p1_ranked
from rememberstack.adapters import postgres_p1
from rememberstack.adapters import PostgresP1Index
from rememberstack.adapters.postgres_p1 import _configure_p1_connection
from rememberstack.adapters.postgres_p1 import EmbeddingModelChangedError
from rememberstack.adapters.postgres_p1 import P1SearchUnavailableError
from rememberstack.core.embedding_input_policy import EMBEDDING_INPUT_POLICY_VERSION
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import P1ChunkRow
from rememberstack.model import P1ClaimRow
from rememberstack.model import P1FactRow
from rememberstack.model.assured_operations import AtFactTime
from rememberstack.model.assured_operations import CurrentFactTime
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.p1_index import P1SearchAccount
from rememberstack.ports.p1_index import P1Termination
from rememberstack.ports.p1_index import search_account
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import FactCatalog
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database
from tests.surfaces.lineage_seed import seed_entity_mention
from tests.surfaces.lineage_seed import seed_live_document_lineage

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("5f000000-0000-0000-0000-000000000094")
_OTHER_DEPLOYMENT_ID = UUID("5f000000-0000-0000-0000-000000000095")
_MODEL = "qwen/qwen3-embedding-8b"
_NOW = datetime(2026, 8, 15, 10, 0, tzinfo=UTC)


def test_fact_deadline_configures_every_p1_statement_transaction() -> None:
    """P1 channel checks and searches can share the caller's hard deadline."""
    connection = MagicMock()

    _configure_p1_connection(connection=connection, deadline=10.0, now=9.0)

    assert connection.exec_driver_sql.call_args_list == [
        call("SET LOCAL statement_timeout = '1000ms'"),
        call("SET LOCAL transaction_timeout = '1000ms'"),
    ]


def test_deadlined_p1_read_fails_closed_without_bounded_admission() -> None:
    """A miscomposed fact read never falls back to an unguarded engine checkout."""
    engine = MagicMock(spec=Engine)
    index = PostgresP1Index(engine=engine, embedding_model=_MODEL)

    with pytest.raises(SQLAlchemyTimeoutError, match="admission is not configured"):
        index.search_entities_scored(
            deployment_id=str(_DEPLOYMENT_ID),
            vector=_vector(axis=0),
            k=1,
            deadline=10**12,
        )

    engine.connect.assert_not_called()


def _vector(*, axis: int) -> tuple[float, ...]:
    """Return one non-zero fixed-width basis vector."""
    values = [0.0] * P1_VECTOR_DIMENSIONS
    values[axis] = 1.0
    return tuple(values)


def test_fact_upserts_commit_each_authority_row_independently() -> None:
    """A P1 batch never holds one fact lock while waiting on a peer row."""
    engine = MagicMock(spec=Engine)
    connection = engine.begin.return_value.__enter__.return_value
    connection.execute.return_value.rowcount = 1
    index = PostgresP1Index(engine=engine, embedding_model=_MODEL)

    index.upsert_facts(
        rows=tuple(
            P1FactRow(
                fact_id=uuid4(),
                deployment_id=_DEPLOYMENT_ID,
                kind="observation",
                label=f"independent fact {axis}",
                status="active",
                valid_from=None,
                valid_until=None,
                ingested_at=_NOW,
                invalidated_at=None,
                vector=_vector(axis=axis),
            )
            for axis in (0, 1)
        )
    )

    assert engine.begin.call_count == 2
    assert connection.execute.call_count == 2


class _LoopConnection:
    """A MagicMock connection that serves the D142 loop's statements.

    ``EXPLAIN`` returns an index-scan plan on the index the statement names,
    the nomination cursor streams nothing, and every count reads zero, so a
    deployment-wide search ends ``exhausted`` with no rows. Every executed
    statement is recorded.
    """

    def __init__(self, engine: MagicMock) -> None:
        self.statements: list[str] = []
        self.streamed: list[str] = []
        connection = engine.connect.return_value.__enter__.return_value
        connection.execution_options.return_value = connection

        def execute(statement: object, *_args: object, **_kwargs: object) -> MagicMock:
            sql = str(statement)
            self.statements.append(sql)
            result = MagicMock()
            if sql.startswith("EXPLAIN"):
                index = next(
                    name
                    for name in (
                        "ix_relations_embedding_hnsw",
                        "ix_observations_embedding_hnsw",
                        "ix_chunk_search_embedding_hnsw",
                        "ix_chunk_search_bm25",
                        "ix_claims_current_embedding_hnsw",
                        "ix_claims_current_bm25",
                        "ix_entities_embedding_hnsw",
                    )
                    if f"FROM {name.removeprefix('ix_').split('_embedding')[0].split('_bm25')[0].replace('claims_current', 'claims')}"
                    in sql
                )
                result.scalar_one.return_value = (
                    '[{"Plan": {"Node Type": "Index Scan", "Index Name": "%s"}}]'
                    % index
                )
            elif "ORDER BY" in sql and "JOIN" not in sql and "count(" not in sql:
                self.streamed.append(sql)
                result.fetchmany.return_value = []
            else:
                result.scalar_one.return_value = 0
                result.mappings.return_value = []
            return result

        connection.execute.side_effect = execute
        connection.exec_driver_sql.return_value = MagicMock()


def test_unscoped_fact_search_nominates_from_the_index_alone() -> None:
    """D142: an empty entity scope nominates from a join-free HNSW statement."""
    engine = MagicMock(spec=Engine)
    loop = _LoopConnection(engine)
    index = PostgresP1Index(engine=engine, embedding_model=_MODEL)
    index._require_channel = MagicMock()  # noqa: SLF001

    result = index.search_facts_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        vector=_vector(axis=0),
        k=5,
        kind="relation",
        time=CurrentFactTime(),
        evaluated_at=_NOW,
    )

    assert tuple(result) == ()
    assert result.account.termination.value == "exhausted"
    (nomination,) = loop.streamed
    assert "FROM relations" in nomination
    assert "JOIN" not in nomination and "memory_v1" not in nomination
    assert "ORDER BY embedding <=> CAST(:query_vector AS vector)" in nomination
    assert any(sql.startswith("EXPLAIN (FORMAT JSON)") for sql in loop.statements)


def test_entity_scoped_fact_search_keeps_coverage_before_similarity() -> None:
    """Eligible neighbors do not become primary fact-ranking anchors."""
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one.return_value = True
    index = PostgresP1Index(engine=engine, embedding_model=_MODEL)
    anchor_id = str(uuid4())
    neighbor_id = str(uuid4())

    assert (
        index.search_facts_scored(
            deployment_id=str(_DEPLOYMENT_ID),
            vector=_vector(axis=0),
            k=5,
            kind="relation",
            time=CurrentFactTime(),
            evaluated_at=_NOW,
            entity_ids=(anchor_id, neighbor_id),
            ranking_entity_ids=(anchor_id,),
        )
        == ()
    )

    ranked_sql = str(connection.execute.call_args_list[-1].args[0])
    parameters = connection.execute.call_args_list[-1].args[1]
    assert "AS coverage" in ranked_sql
    assert ":ranking_entity_ids" in ranked_sql
    assert "ORDER BY coverage DESC," in ranked_sql
    assert parameters["entity_ids"] == [anchor_id, neighbor_id]
    assert parameters["ranking_entity_ids"] == [anchor_id]


def test_unscoped_fact_nomination_defers_authority_to_its_caller() -> None:
    """The fact-context candidate path nominates from the join-free index
    statement; full fact authority applies in each batch's confirmation
    (review r1 P1-5), not in the streamed nomination."""
    engine = MagicMock(spec=Engine)
    loop = _LoopConnection(engine)
    index = PostgresP1Index(engine=engine, embedding_model=_MODEL)
    index._require_channel = MagicMock()  # noqa: SLF001

    result = index.nominate_facts_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        vector=_vector(axis=0),
        k=5,
        kind="observation",
        time=CurrentFactTime(),
        evaluated_at=_NOW,
    )

    assert tuple(result) == ()
    (nomination,) = loop.streamed
    assert "FROM observations" in nomination
    assert "memory_v1" not in nomination
    assert "ORDER BY embedding <=> CAST(:query_vector AS vector)" in nomination


def test_scoped_fact_nomination_uses_indexed_reverse_survivor_expansion() -> None:
    """Scoped nomination keeps merge semantics and full fact authority.

    Review r1 P1-5 (D87): authority-ineligible facts must not take the
    bounded nomination depth, so every branch joins facts_visible_history
    before its LIMIT, and the scope's fact rows are budgeted first.
    """
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one.return_value = True
    index = PostgresP1Index(engine=engine, embedding_model=_MODEL)
    anchor_id = str(uuid4())
    neighbor_id = str(uuid4())

    assert (
        index.nominate_facts_scored(
            deployment_id=str(_DEPLOYMENT_ID),
            vector=_vector(axis=0),
            k=5,
            kind="relation",
            time=CurrentFactTime(),
            evaluated_at=_NOW,
            entity_ids=(anchor_id, neighbor_id),
            ranking_entity_ids=(anchor_id,),
        )
        == ()
    )

    ranked_sql = str(connection.execute.call_args_list[-1].args[0])
    parameters = connection.execute.call_args_list[-1].args[1]
    assert "FROM v_memory_entity_survivor AS survivor" in ranked_sql
    assert (
        "survivor.survivor_entity_id = ANY(CAST(:entity_ids AS uuid[]))" in ranked_sql
    )
    assert "public.v_memory_claim_history_by_id" in ranked_sql
    assert "memory_v1.entities_current" in ranked_sql
    assert "AS coverage" in ranked_sql
    executed = [str(call.args[0]) for call in connection.execute.call_args_list]
    assert any("LIMIT :entity_budget" in sql for sql in executed[:-1])
    assert ":ranking_entity_ids" in ranked_sql
    assert "ORDER BY coverage DESC," in ranked_sql
    assert parameters["entity_ids"] == [anchor_id, neighbor_id]
    assert parameters["ranking_entity_ids"] == [anchor_id]


@pytest.mark.parametrize(
    ("grain", "channel"), (("claim", "semantic"), ("chunk", "bm25"))
)
def test_scoped_testimony_nomination_uses_canonical_current_coverage(
    grain: Literal["claim", "chunk"], channel: Literal["semantic", "bm25"]
) -> None:
    """Scoped nomination and its budget use canonical current coverage."""
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one.return_value = True
    index = PostgresP1Index(engine=engine, embedding_model=_MODEL)

    if channel == "semantic":
        nominations = index.nominate_testimony_scored(
            deployment_id=str(_DEPLOYMENT_ID),
            grain=grain,
            channel=channel,
            k=5,
            entity_ids=(str(uuid4()),),
            vector=_vector(axis=0),
        )
    else:
        nominations = index.nominate_testimony_scored(
            deployment_id=str(_DEPLOYMENT_ID),
            grain=grain,
            channel=channel,
            k=5,
            entity_ids=(str(uuid4()),),
            query="launch",
        )
    assert nominations == ()

    executed = [
        str(call.args[0])
        for name, call in ((c[0], c) for c in engine.mock_calls)
        if name.endswith("execute") and call.args
    ]
    coverage_sql = next(sql for sql in executed if sql.endswith("FROM scope_coverage"))
    assert "JOIN v_memory_entity_survivor AS survivor" in coverage_sql
    assert "survivor.survivor_entity_id = visible.entity_id" in coverage_sql
    assert "memory_v1.entities_current" in coverage_sql
    assert "resolution_decisions" in coverage_sql
    assert "FROM mentions" in coverage_sql
    assert "public.v_memory_mention_current_content" in coverage_sql
    # review r1 P1-6: the budget counts mention rows before coverage is read
    budget_sql = next(sql for sql in executed if "LIMIT :entity_budget" in sql)
    assert "SELECT 1 FROM scope_mentions" in budget_sql
    assert executed.index(budget_sql) < executed.index(coverage_sql)


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head and expose one isolated PostgreSQL test spine."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D94 adapter proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def seeded(database_engine: Engine) -> dict[str, object]:
    """Seed two searchable rows under real PostgreSQL authority views."""
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="postgres-p1",
            name="PostgreSQL P1",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )
    entity_a, entity_b, entity_c = uuid4(), uuid4(), uuid4()
    both_claim, one_claim = uuid4(), uuid4()
    two_anchor_fact, one_anchor_fact = uuid4(), uuid4()
    with database_engine.begin() as connection:
        for entity_id, name in (
            (entity_a, "Aster"),
            (entity_b, "Beacon"),
            (entity_c, "Cedar"),
        ):
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name) VALUES (:entity,"
                    " :deployment, :name, lower(:name))"
                ),
                {"entity": entity_id, "deployment": _DEPLOYMENT_ID, "name": name},
            )
        both = seed_live_document_lineage(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            label="postgres-p1-both",
            at=_NOW,
        )
        one = seed_live_document_lineage(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            label="postgres-p1-one",
            at=_NOW,
        )
        connection.execute(
            text(
                "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                " claim_text, source_span, char_start, char_end, anchor_ok,"
                " window_membership_ok, is_current_testimony, extractor_version,"
                " ingested_at, asserted_at) VALUES"
                " (:both_claim, :deployment, :both_doc, :both_chunk,"
                " 'Aster and Beacon share a launch plan', 'shared launch plan',"
                " 0, 18, true, true, true, 'd94-test', :at, :at),"
                " (:one_claim, :deployment, :one_doc, :one_chunk,"
                " 'Aster keeps a detailed checklist', 'detailed checklist',"
                " 0, 18, true, true, true, 'd94-test', :at, :at)"
            ),
            {
                "both_claim": both_claim,
                "one_claim": one_claim,
                "deployment": _DEPLOYMENT_ID,
                "both_doc": both.doc_id,
                "both_chunk": both.chunk_id,
                "one_doc": one.doc_id,
                "one_chunk": one.chunk_id,
                "at": _NOW,
            },
        )
        # the origin occurrence claim_catalog writes with every claim
        connection.execute(
            text(
                "INSERT INTO chunk_claims (deployment_id, chunk_id, claim_id,"
                " evidence_spans) SELECT deployment_id, chunk_id, claim_id,"
                " jsonb_build_array(jsonb_build_object('char_start', char_start,"
                " 'char_end', char_end)) FROM claims"
                " WHERE claim_id IN (:both_claim, :one_claim)"
            ),
            {"both_claim": both_claim, "one_claim": one_claim},
        )
        for entity_id in (entity_a, entity_b):
            seed_entity_mention(
                connection=connection,
                deployment_id=_DEPLOYMENT_ID,
                entity_id=entity_id,
                doc_id=both.doc_id,
                chunk_id=both.chunk_id,
                claim_id=both_claim,
                surface_form=f"anchor-{entity_id}",
                at=_NOW,
                resolver_version="d94-test",
            )
        seed_entity_mention(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            entity_id=entity_a,
            doc_id=one.doc_id,
            chunk_id=one.chunk_id,
            claim_id=one_claim,
            surface_form="Aster",
            at=_NOW,
            resolver_version="d94-test",
        )
        seed_entity_mention(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            entity_id=entity_c,
            doc_id=one.doc_id,
            chunk_id=one.chunk_id,
            claim_id=one_claim,
            surface_form="Cedar",
            at=_NOW,
            resolver_version="d94-test",
        )
        connection.execute(
            text(
                "UPDATE chunks SET location_facts_json ="
                " jsonb_build_object('schema', 'location_facts.v1', 'facts',"
                " jsonb_build_object('source_shape', CASE"
                "   WHEN chunk_id = :both_chunk THEN 'transcript' ELSE 'document' END),"
                " 'elements', '[]'::jsonb)"
                " WHERE chunk_id IN (:both_chunk, :one_chunk)"
            ),
            {"both_chunk": both.chunk_id, "one_chunk": one.chunk_id},
        )
        for fact_id, object_id, label, valid_from, valid_until, ingested_at in (
            (two_anchor_fact, entity_b, "Aster coordinates Beacon", None, None, _NOW),
            (one_anchor_fact, entity_c, "Aster coordinates Cedar", None, None, _NOW),
        ):
            connection.execute(
                text(
                    "INSERT INTO relations (relation_id, deployment_id,"
                    " subject_entity_id, predicate, object_entity_id,"
                    " normalizer_version, fact_label, valid_from, valid_until,"
                    " ingested_at) VALUES (:fact, :deployment, :subject,"
                    " 'works_for', :object, 'd94-test', :label, :valid_from,"
                    " :valid_until, :ingested_at)"
                ),
                {
                    "fact": fact_id,
                    "deployment": _DEPLOYMENT_ID,
                    "subject": entity_a,
                    "object": object_id,
                    "label": label,
                    "valid_from": valid_from,
                    "valid_until": valid_until,
                    "ingested_at": ingested_at,
                },
            )
            claim_id = both_claim if fact_id == two_anchor_fact else one_claim
            doc_id = both.doc_id if fact_id == two_anchor_fact else one.doc_id
            connection.execute(
                text(
                    "INSERT INTO relation_evidence (deployment_id, relation_id,"
                    " claim_id, doc_id, stance, normalizer_version) VALUES"
                    " (:deployment, :fact, :claim, :doc, 'supports', 'd94-test')"
                ),
                {
                    "deployment": _DEPLOYMENT_ID,
                    "fact": fact_id,
                    "claim": claim_id,
                    "doc": doc_id,
                },
            )

    index = PostgresP1Index(engine=database_engine, embedding_model=_MODEL)
    index.configure_channels(deployment_id=_DEPLOYMENT_ID)
    near, far = _vector(axis=0), _vector(axis=1)
    index.upsert_chunks(
        rows=(
            P1ChunkRow(
                chunk_id=both.chunk_id,
                deployment_id=_DEPLOYMENT_ID,
                doc_id=both.doc_id,
                version_id=both.version_id,
                section_role="body",
                text="Aster and Beacon discuss a shared launch plan.",
                vector=far,
                policy_generation=EMBEDDING_INPUT_POLICY_VERSION,
                embedder_generation=_MODEL,
                embedding_text_hash=embedding_text_hash(
                    "Aster and Beacon discuss a shared launch plan."
                ),
                source_kind="upload",
                source_shape="transcript",
            ),
            P1ChunkRow(
                chunk_id=one.chunk_id,
                deployment_id=_DEPLOYMENT_ID,
                doc_id=one.doc_id,
                version_id=one.version_id,
                section_role="body",
                text="Aster keeps a detailed checklist.",
                vector=near,
                policy_generation=EMBEDDING_INPUT_POLICY_VERSION,
                embedder_generation=_MODEL,
                embedding_text_hash=embedding_text_hash(
                    "Aster keeps a detailed checklist."
                ),
                source_kind="upload",
                source_shape="document",
            ),
        )
    )
    index.upsert_claims(
        rows=(
            P1ClaimRow(
                claim_id=both_claim,
                deployment_id=_DEPLOYMENT_ID,
                doc_id=both.doc_id,
                chunk_id=both.chunk_id,
                text="Aster and Beacon share a launch plan",
                is_current_testimony=True,
                is_attributed=False,
                vector=far,
            ),
            P1ClaimRow(
                claim_id=one_claim,
                deployment_id=_DEPLOYMENT_ID,
                doc_id=one.doc_id,
                chunk_id=one.chunk_id,
                text="Aster keeps a detailed checklist",
                is_current_testimony=True,
                is_attributed=False,
                vector=near,
            ),
        )
    )
    index.upsert_facts(
        rows=tuple(
            P1FactRow(
                fact_id=fact_id,
                deployment_id=_DEPLOYMENT_ID,
                kind="relation",
                label=label,
                status="active",
                valid_from=valid_from,
                valid_until=valid_until,
                ingested_at=ingested_at,
                invalidated_at=None,
                vector=vector,
            )
            for fact_id, label, valid_from, valid_until, ingested_at, vector in (
                (two_anchor_fact, "Aster coordinates Beacon", None, None, _NOW, far),
                (one_anchor_fact, "Aster coordinates Cedar", None, None, _NOW, near),
            )
        )
    )
    return {
        "index": index,
        "entity_a": entity_a,
        "entity_b": entity_b,
        "both_claim": both_claim,
        "both_chunk": both.chunk_id,
        "two_anchor_fact": two_anchor_fact,
        "one_anchor_fact": one_anchor_fact,
        "near": near,
    }


def test_multi_anchor_coverage_precedes_similarity_and_candidate_cut(
    seeded: dict[str, object],
) -> None:
    """Two-anchor rows win at k=1 even when one-anchor rows are more similar."""
    index = seeded["index"]
    assert isinstance(index, PostgresP1Index)
    entity_ids = (str(seeded["entity_a"]), str(seeded["entity_b"]))
    query = seeded["near"]
    assert isinstance(query, tuple)

    claims = index.search_claims_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        vector=query,
        k=1,
        current_only=True,
        entity_ids=entity_ids,
    )
    chunks = index.search_chunks_scored(
        deployment_id=str(_DEPLOYMENT_ID), vector=query, k=1, entity_ids=entity_ids
    )
    facts = index.search_facts_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        vector=query,
        k=1,
        kind="relation",
        time=CurrentFactTime(),
        evaluated_at=_NOW,
        entity_ids=entity_ids,
    )
    nominated_facts = index.nominate_facts_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        vector=query,
        k=1,
        kind="relation",
        time=CurrentFactTime(),
        evaluated_at=_NOW,
        entity_ids=entity_ids,
    )
    anchor_ranked_facts = index.search_facts_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        vector=query,
        k=1,
        kind="relation",
        time=CurrentFactTime(),
        evaluated_at=_NOW,
        entity_ids=entity_ids,
        ranking_entity_ids=(str(seeded["entity_a"]),),
    )
    anchor_ranked_nominations = index.nominate_facts_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        vector=query,
        k=1,
        kind="relation",
        time=CurrentFactTime(),
        evaluated_at=_NOW,
        entity_ids=entity_ids,
        ranking_entity_ids=(str(seeded["entity_a"]),),
    )
    nominated_claims = index.nominate_testimony_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        grain="claim",
        channel="semantic",
        vector=query,
        k=1,
        entity_ids=entity_ids,
    )
    nominated_chunks = index.nominate_testimony_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        grain="chunk",
        channel="semantic",
        vector=query,
        k=1,
        entity_ids=entity_ids,
    )

    assert tuple(item.item_id for item in claims) == (str(seeded["both_claim"]),)
    assert tuple(item.item_id for item in chunks) == (str(seeded["both_chunk"]),)
    assert tuple(item.item_id for item in facts) == (str(seeded["two_anchor_fact"]),)
    assert tuple(item.item_id for item in nominated_facts) == (
        str(seeded["two_anchor_fact"]),
    )
    assert tuple(item.item_id for item in anchor_ranked_facts) == (
        str(seeded["one_anchor_fact"]),
    )
    assert tuple(item.item_id for item in anchor_ranked_nominations) == (
        str(seeded["one_anchor_fact"]),
    )
    assert tuple(item.item_id for item in nominated_claims) == (
        str(seeded["both_claim"]),
    )
    assert tuple(item.item_id for item in nominated_chunks) == (
        str(seeded["both_chunk"]),
    )


def test_chunk_source_shape_and_fact_time_filter_before_limit(
    database_engine: Engine, seeded: dict[str, object]
) -> None:
    """Normalized authority filters apply inside the ranked SQL statement."""
    index = seeded["index"]
    assert isinstance(index, PostgresP1Index)
    query = seeded["near"]
    assert isinstance(query, tuple)

    chunks = index.search_chunks_lexical_scored(
        deployment_id=str(_DEPLOYMENT_ID),
        query="launch plan",
        k=1,
        equality_filters={"source_shape": "transcript"},
    )
    assert tuple(item.item_id for item in chunks) == (str(seeded["both_chunk"]),)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE relations SET valid_from = :from_time, valid_until = :to_time,"
                " valid_precision='instant', window_claim_ids=ARRAY[:claim]::uuid[]"
                " WHERE relation_id = :fact"
            ),
            {
                "fact": seeded["two_anchor_fact"],
                "claim": seeded["both_claim"],
                "from_time": _NOW - timedelta(days=10),
                "to_time": _NOW - timedelta(days=2),
            },
        )
    try:
        current = index.search_facts_scored(
            deployment_id=str(_DEPLOYMENT_ID),
            vector=query,
            k=1,
            kind="relation",
            candidate_keys=(("relation", str(seeded["two_anchor_fact"])),),
            time=CurrentFactTime(),
            evaluated_at=_NOW,
        )
        past = index.search_facts_scored(
            deployment_id=str(_DEPLOYMENT_ID),
            vector=query,
            k=1,
            kind="relation",
            candidate_keys=(("relation", str(seeded["two_anchor_fact"])),),
            time=AtFactTime(at=_NOW - timedelta(days=3)),
            evaluated_at=_NOW,
        )
        assert current == ()
        assert tuple(item.item_id for item in past) == (str(seeded["two_anchor_fact"]),)
    finally:
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE relations SET valid_from = NULL, valid_until = NULL,"
                    " valid_precision='unknown', window_claim_ids='{}'"
                    " WHERE relation_id = :fact"
                ),
                {"fact": seeded["two_anchor_fact"]},
            )


def test_channel_readiness_fails_closed(
    database_engine: Engine, seeded: dict[str, object]
) -> None:
    """A mismatched or unpublished channel never falls back to an exact scan."""
    index = seeded["index"]
    assert isinstance(index, PostgresP1Index)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE p1_search_channels SET ready = false"
                " WHERE deployment_id = :deployment AND target = 'claims'"
                " AND channel = 'semantic'"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
    try:
        with pytest.raises(P1SearchUnavailableError, match="not ready"):
            index.search_claims_scored(
                deployment_id=str(_DEPLOYMENT_ID),
                vector=_vector(axis=0),
                k=1,
                current_only=True,
            )
    finally:
        index.configure_channels(deployment_id=_DEPLOYMENT_ID)


def test_setup_backfill_gate_tracks_the_exact_entity_channel(
    database_engine: Engine, seeded: dict[str, object]
) -> None:
    """Idempotent setup skips scans only after the profile channel is exact-ready."""
    index = seeded["index"]
    assert isinstance(index, PostgresP1Index)
    assert not index.entity_profile_backfill_required(deployment_id=_DEPLOYMENT_ID)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE p1_search_channels SET ready = false"
                " WHERE deployment_id = :deployment AND target = 'entities'"
                " AND channel = 'semantic'"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
    try:
        assert index.entity_profile_backfill_required(deployment_id=_DEPLOYMENT_ID)
        index.configure_channels(deployment_id=_DEPLOYMENT_ID, include_entity=False)
        with database_engine.connect() as connection:
            readiness = {
                str(target): bool(ready)
                for target, ready in connection.execute(
                    text(
                        "SELECT target::text, ready FROM p1_search_channels"
                        " WHERE deployment_id = :deployment AND channel = 'semantic'"
                    ),
                    {"deployment": _DEPLOYMENT_ID},
                )
            }
        assert readiness["entities"] is False
        assert all(ready for target, ready in readiness.items() if target != "entities")
    finally:
        index.configure_channels(deployment_id=_DEPLOYMENT_ID)


def test_setup_refuses_a_new_embedding_model_once_vectors_exist(
    database_engine: Engine, seeded: dict[str, object]
) -> None:
    """Stored vectors pin the model; an empty deployment may still switch."""
    index = seeded["index"]
    assert isinstance(index, PostgresP1Index)
    index.require_stored_embedding_model(deployment_id=_DEPLOYMENT_ID)
    switched = PostgresP1Index(engine=database_engine, embedding_model="other/model")
    with pytest.raises(EmbeddingModelChangedError, match=_MODEL):
        switched.require_stored_embedding_model(deployment_id=_DEPLOYMENT_ID)
    # The stamps decide, not the channel: channels already published under
    # the new model do not make the old vectors acceptable.
    switched.configure_channels(deployment_id=_DEPLOYMENT_ID)
    try:
        with pytest.raises(EmbeddingModelChangedError, match=_MODEL):
            switched.require_stored_embedding_model(deployment_id=_DEPLOYMENT_ID)
    finally:
        index.configure_channels(deployment_id=_DEPLOYMENT_ID)

    empty_deployment = UUID("5f000000-0000-0000-0000-000000000096")
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=empty_deployment,
            slug="postgres-p1-empty",
            name="PostgreSQL P1 empty deployment",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )
    PostgresP1Index(engine=database_engine, embedding_model=_MODEL).configure_channels(
        deployment_id=empty_deployment
    )
    switched.require_stored_embedding_model(deployment_id=empty_deployment)


def test_ranked_search_never_crosses_deployments(
    database_engine: Engine, seeded: dict[str, object]
) -> None:
    """A closer vector in another deployment cannot enter the result set."""
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_OTHER_DEPLOYMENT_ID,
            slug="postgres-p1-other",
            name="PostgreSQL P1 other deployment",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )
    first_entity = seeded["entity_a"]
    assert isinstance(first_entity, UUID)
    other_entity = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO entities (entity_id, deployment_id,"
                " canonical_name, normalized_name) VALUES"
                " (:entity, :deployment, 'Nearest foreign row',"
                " 'nearest foreign row')"
            ),
            {"entity": other_entity, "deployment": _OTHER_DEPLOYMENT_ID},
        )
    index = seeded["index"]
    assert isinstance(index, PostgresP1Index)
    with database_engine.begin() as connection:
        for entity_id, deployment_id, summary, vector in (
            (first_entity, _DEPLOYMENT_ID, "Aster is a bank", _vector(axis=1)),
            (
                other_entity,
                _OTHER_DEPLOYMENT_ID,
                "Nearest foreign row is a control entity",
                _vector(axis=0),
            ),
        ):
            connection.execute(
                text(
                    "UPDATE entities SET profile_summary = :summary,"
                    " embedding = CAST(:embedding AS vector),"
                    " embedding_model = :model,"
                    " embedding_input_policy_version = 'entity-profile-v3:dated-history',"
                    " embedding_text_hash = 'search-scope-proof'"
                    " WHERE deployment_id = :deployment AND entity_id = :entity"
                ),
                {
                    "summary": summary,
                    "embedding": "[" + ",".join(map(str, vector)) + "]",
                    "model": _MODEL,
                    "deployment": deployment_id,
                    "entity": entity_id,
                },
            )

    results = index.search_entities_scored(
        deployment_id=str(_DEPLOYMENT_ID), vector=_vector(axis=0), k=1
    )

    assert tuple(item.item_id for item in results) == (str(first_entity),)


def test_observation_statement_is_the_embedding_fallback(
    database_engine: Engine, seeded: dict[str, object]
) -> None:
    """An observation without a distinct label embeds its statement."""
    observation_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO observations (observation_id, deployment_id,"
                " subject_entity_id, statement, obs_label, normalizer_version)"
                " VALUES (:observation, :deployment, :entity, :statement, NULL,"
                " 'd94-test')"
            ),
            {
                "observation": observation_id,
                "deployment": _DEPLOYMENT_ID,
                "entity": seeded["entity_a"],
                "statement": "Aster uses a documented release checklist.",
            },
        )
        connection.execute(
            text(
                "INSERT INTO observation_evidence (deployment_id, observation_id,"
                " claim_id, doc_id, stance, normalizer_version)"
                " SELECT :deployment, :observation, claim_id, doc_id, 'supports',"
                " 'd94-test' FROM claims WHERE claim_id = :claim"
            ),
            {
                "deployment": _DEPLOYMENT_ID,
                "observation": observation_id,
                "claim": seeded["both_claim"],
            },
        )

    with database_engine.connect() as connection:
        doc_id = connection.execute(
            text("SELECT doc_id FROM claims WHERE claim_id = :claim"),
            {"claim": seeded["both_claim"]},
        ).scalar_one()
    observations = FactCatalog(engine=database_engine).observations_for_embedding(
        deployment_id=_DEPLOYMENT_ID, doc_id=doc_id, embedding_model=_MODEL
    )

    assert tuple(item.observation_id for item in observations) == (observation_id,)
    assert observations[0].obs_label == "Aster uses a documented release checklist."
    index = seeded["index"]
    assert isinstance(index, PostgresP1Index)
    index.upsert_facts(
        rows=(
            P1FactRow(
                fact_id=observation_id,
                deployment_id=_DEPLOYMENT_ID,
                kind="observation",
                label=observations[0].obs_label,
                status=observations[0].status,
                valid_from=observations[0].valid_from,
                valid_until=observations[0].valid_until,
                ingested_at=observations[0].ingested_at,
                invalidated_at=observations[0].invalidated_at,
                vector=_vector(axis=2),
            ),
        )
    )
    with database_engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT embedding IS NOT NULL FROM observations"
                " WHERE deployment_id = :deployment"
                " AND observation_id = :observation"
            ),
            {"deployment": _DEPLOYMENT_ID, "observation": observation_id},
        ).scalar_one()


def test_coverage_tiers_share_one_candidate_work_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review r2 P2-3: two large tiers whose members authority rejects cannot
    each spend a fresh work budget; the second gets what the first left."""
    budgets: list[int] = []

    def fake_loop(connection: object, **arguments: Any) -> tuple[list[Any], Any]:
        budget = arguments["budget"]
        budgets.append(budget)
        spent = min(budget, 15_000)
        return [], P1SearchAccount(
            termination=P1Termination.EXHAUSTED
            if spent < budget
            else P1Termination.WORK_BUDGET,
            fetched=spent,
            rejected=spent,
        )

    monkeypatch.setattr(p1_ranked, "nominate_and_confirm", fake_loop)
    monkeypatch.setattr(postgres_p1, "_require_entity_budget", lambda *a, **k: 12_000)
    monkeypatch.setattr(postgres_p1, "_with_term_count", lambda c, s: s)
    connection = MagicMock()
    connection.execute.return_value.mappings.return_value = [
        {"item_id": str(uuid4()), "coverage": tier}
        for tier in (2, 1)
        for _ in range(6_000)
    ]
    query = MagicMock(coverage_sql="SELECT 1", mentions_sql="SELECT 1", parameters={})
    result = postgres_p1._entity_tiers(connection, query=query, k=10)  # noqa: SLF001
    account = search_account(result)
    assert budgets == [20_000, 5_000]
    assert account.fetched <= p1_ranked.work_budget(10)
    assert account.termination is P1Termination.WORK_BUDGET
