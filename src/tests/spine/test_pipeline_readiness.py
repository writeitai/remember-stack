"""Public readiness is derived from exact work and capability state."""

from collections.abc import Iterator
from datetime import datetime
from datetime import timedelta
from datetime import UTC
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

from remember.models import ProcessingLayer
from rememberstack.core import chunker_version as packing_generation
from rememberstack.core import ChunkerParams
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import PipelineStage
from rememberstack.model import ReadinessRequirements
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import ensure_graph_catalog
from rememberstack.spine import PipelineReadinessCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database
from tests.database_reset import truncate_data

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("59000000-0000-0000-0000-000000000001")
_EXTRACTOR_VERSION = "extract-v1"
# The readiness embed join keys on stage and status only, not component_version.
_EMBEDDER_VERSION = "embed-v1"
# Readiness hard-codes the default packing grid; a non-default generation is
# what exposes the false-empty extract status (issue #251).
_DEFAULT_CHUNKER_VERSION = packing_generation(params=ChunkerParams())
_OTHER_CHUNKER_VERSION = packing_generation(params=ChunkerParams(token_budget=999))


def _requirements(
    *,
    pipeline: bool = True,
    p1: bool = False,
    live_graph: bool = False,
    p3: bool = False,
) -> ReadinessRequirements:
    """Build the exhaustive clean-cut readiness request used by these proofs."""
    return ReadinessRequirements(pipeline=pipeline, p1=p1, live_graph=live_graph, p3=p3)


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Apply structural head against the real PostgreSQL acceptance database."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for readiness proofs")
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def ready_rows(database_engine: Engine) -> tuple[Engine, UUID]:
    """One version with two exact succeeded generations and a fresh P3."""
    with database_engine.begin() as connection:
        truncate_data(connection=connection)
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="readiness",
            name="Readiness",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )
    version_id = uuid4()
    finished = datetime.now(tz=UTC) - timedelta(minutes=1)
    with database_engine.begin() as connection:
        for stage, component in (("convert", "convert-v1"), ("structure", "struct-v1")):
            connection.execute(
                text(
                    "INSERT INTO processing_state (processing_id,"
                    " target_kind, target_id, stage, component_version, content_hash,"
                    " lane, status, attempts, finished_at)"
                    " VALUES (:p, 'document_version', :v,"
                    " CAST(:s AS pipeline_stage), :c, 'hash', 'steady',"
                    " 'succeeded', 1, :finished)"
                ),
                {
                    "p": uuid4(),
                    "v": version_id,
                    "s": stage,
                    "c": component,
                    "finished": finished,
                },
            )
    return database_engine, version_id


def test_terminal_stages_need_separate_document_publication(
    ready_rows: tuple[Engine, UUID],
) -> None:
    engine, version_id = ready_rows
    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.CONVERT: "convert-v1",
            PipelineStage.STRUCTURE: "struct-v1",
        },
        model_bindings={"claim_extraction": "model-v1"},
    ).inspect(version_ids=(version_id,), require=_requirements(p3=True))

    assert report.ready is False
    assert report.versions[0].ready is True
    assert report.capabilities["pipeline"].ready is True
    assert report.capabilities["p3"].ready is False
    assert report.capabilities["p3"].reason == "corpus_publication_incomplete"
    assert report.capabilities["p3"].version is None
    assert report.document_binding_generation == "document-t0-v2"
    assert report.model_bindings == {"claim_extraction": "model-v1"}


def test_live_graph_readiness_executes_exact_catalog_as_query_role(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """The live capability is semantic catalog plus real bounded execution."""
    engine, version_id = ready_rows
    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.CONVERT: "convert-v1",
            PipelineStage.STRUCTURE: "struct-v1",
        },
    ).inspect(version_ids=(version_id,), require=_requirements(live_graph=True))

    assert report.capabilities["live_graph"].required is True
    assert report.capabilities["live_graph"].ready is True
    assert report.ready is True


def test_graph_catalog_ensure_repairs_missing_replayable_metadata(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Repair recreates catalog metadata without a graph-data rebuild."""
    engine, _version_id = ready_rows
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "DROP VIEW rememberstack_graph_internal.relations_current"
        )

    result = ensure_graph_catalog(engine=engine)

    assert result.ready is True
    assert result.changed is True
    assert result.problems_before == (
        "graph source views missing: ['rememberstack_graph_internal.relations_current']",
    )
    assert result.problems_after == ()
    # The replay restores head's citation source: the merged projection with
    # its qualifiers, and the helper that traverses it (p9_40_0061).
    with engine.connect() as connection:
        helper = str(
            connection.execute(
                text(
                    "SELECT prosrc FROM pg_proc WHERE oid ="
                    " 'memory_v1.graph_citation_path(uuid, uuid, integer,"
                    " integer, integer, integer, integer)'::regprocedure"
                )
            ).scalar_one()
        )
        columns = set(
            connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns"
                    " WHERE table_schema = 'rememberstack_graph_internal'"
                    " AND table_name = 'crossrefs_live'"
                )
            ).scalars()
        )
        relations_current = connection.execute(
            text("SELECT to_regclass('rememberstack_graph_internal.relations_current')")
        ).scalar_one()
    assert "FROM rememberstack_graph_internal.crossrefs_live AS x" in helper
    assert {"bindings", "source_labels"} <= columns
    assert relations_current is not None


def test_graph_catalog_detects_and_repairs_the_per_reference_citation_helper(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """A citation helper that walks every live reference row is drift.

    The graph views stay intact and the old helper keeps the current
    helper's identity, attributes, comment and grants, so only the semantic
    check can see it; the repair puts the projection traversal back.
    """
    from rememberstack.spine.migrations.versions import (
        p9_17_0038_postgres19_live_graph as graph,
    )
    from rememberstack.spine.migrations.versions.p9_40_0061_citation_path_projection import (
        _replaceable,
    )
    from rememberstack.spine.migrations.versions.p9_80_0101_drop_deployment_id import (
        D182_FUNCTION_DDL,
    )

    # The p9_17 per-reference helper, given the D182 identity (no deployment).
    per_reference = _replaceable(sql=graph._CITATION_PATH_HELPER)
    for old, new in (
        ("  deployment_id uuid,\n", ""),
        (
            "WHERE x.deployment_id = graph_citation_path.deployment_id\n"
            "          AND x.from_doc_id = head_id",
            "WHERE x.from_doc_id = head_id",
        ),
    ):
        assert per_reference.count(old) == 1
        per_reference = per_reference.replace(old, new)
    engine, _version_id = ready_rows
    with engine.begin() as connection:
        connection.exec_driver_sql(per_reference)

    result = ensure_graph_catalog(engine=engine)

    assert result.changed is True
    assert result.problems_before == (
        "helper contract mismatch for graph_citation_path: it does not traverse"
        " the current reference projection",
    )
    assert result.problems_after == ()
    with engine.connect() as connection:
        helper = connection.execute(
            text(
                "SELECT prosrc FROM pg_proc WHERE oid ="
                " 'memory_v1.graph_citation_path(uuid, uuid, integer,"
                " integer, integer, integer, integer)'::regprocedure"
            )
        ).scalar_one()
    authored = D182_FUNCTION_DDL.split(
        "CREATE OR REPLACE FUNCTION memory_v1.graph_citation_path(", maxsplit=1
    )[1]
    assert helper == authored.split("$function$")[1]


def test_graph_catalog_ensure_repairs_graph_role_limits_and_helper_acl(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Repair restores graph-role resource limits and helper execution grants."""
    engine, _version_id = ready_rows
    with engine.begin() as connection:
        graph_role = str(
            connection.execute(
                text("SELECT quote_ident('rememberstack_graph_' || current_database())")
            ).scalar_one()
        )
        connection.exec_driver_sql(f"ALTER ROLE {graph_role} SET work_mem = '32768kB'")
        connection.exec_driver_sql(
            "REVOKE EXECUTE ON FUNCTION memory_v1.graph_neighborhood("
            "uuid, integer, text[], timestamptz, timestamptz, integer, "
            f"integer, integer, integer) FROM {graph_role}"
        )
        connection.exec_driver_sql(
            "GRANT EXECUTE ON FUNCTION memory_v1.graph_path("
            "uuid, uuid, integer, text[], timestamptz, timestamptz, "
            "integer, integer, integer, integer) TO PUBLIC"
        )

    result = ensure_graph_catalog(engine=engine)

    assert result.ready is True
    assert result.changed is True
    assert any("graph role config" in problem for problem in result.problems_before)
    assert any("helper contract" in problem for problem in result.problems_before)
    assert result.problems_after == ()
    with engine.connect() as connection:
        public_execute = connection.execute(
            text(
                "SELECT count(*) FROM pg_proc AS p "
                "JOIN pg_namespace AS n ON n.oid = p.pronamespace "
                "CROSS JOIN LATERAL aclexplode(COALESCE("
                "p.proacl, acldefault('f', p.proowner))) AS helper_acl "
                "WHERE n.nspname = 'memory_v1' "
                "AND p.proname IN ('graph_neighborhood', 'graph_path', "
                "'graph_citation_path') AND helper_acl.grantee = 0 "
                "AND helper_acl.privilege_type = 'EXECUTE'"
            )
        ).scalar_one()
    assert public_execute == 0


def test_graph_catalog_ensure_repairs_helper_planner_settings(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Repair restores the recursive helpers' narrow tenant-plan contract."""
    engine, _version_id = ready_rows
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER FUNCTION memory_v1.graph_neighborhood("
            "uuid, integer, text[], timestamptz, timestamptz, integer, "
            "integer, integer, integer) RESET enable_seqscan"
        )
        connection.exec_driver_sql(
            "ALTER FUNCTION memory_v1.graph_path("
            "uuid, uuid, integer, text[], timestamptz, timestamptz, "
            "integer, integer, integer, integer) RESET enable_seqscan"
        )

    result = ensure_graph_catalog(engine=engine)

    assert result.ready is True
    assert result.changed is True
    assert any("helper contract" in problem for problem in result.problems_before)
    assert result.problems_after == ()
    with engine.connect() as connection:
        helper_config = {
            str(row.proname): set(row.proconfig or ())
            for row in connection.execute(
                text(
                    "SELECT p.proname, p.proconfig FROM pg_proc AS p "
                    "JOIN pg_namespace AS n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'memory_v1' AND p.proname IN "
                    "('graph_neighborhood', 'graph_path', "
                    "'graph_citation_path')"
                )
            )
        }
    assert helper_config == {
        "graph_neighborhood": {
            "enable_seqscan=off",
            "search_path=memory_v1, pg_catalog",
        },
        "graph_path": {"enable_seqscan=off", "search_path=memory_v1, pg_catalog"},
        "graph_citation_path": {"search_path=memory_v1, pg_catalog"},
    }


_GRAPH_CATALOG = """
SELECT 'schema' AS kind, n.nspname::text AS name, NULL AS definition,
       pg_get_userbyid(n.nspowner)::text AS owner, n.nspacl::text AS acl,
       NULL AS config, obj_description(n.oid, 'pg_namespace') AS comment
FROM pg_namespace AS n
WHERE n.nspname = 'rememberstack_graph_internal'
UNION ALL
SELECT 'relation', c.oid::regclass::text, c.relkind::text || ' ' || pg_get_viewdef(c.oid, true),
       pg_get_userbyid(c.relowner)::text, c.relacl::text, NULL,
       obj_description(c.oid, 'pg_class')
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'rememberstack_graph_internal'
UNION ALL
SELECT 'column', format('%s.%I', a.attrelid::regclass, a.attname),
       format_type(a.atttypid, a.atttypmod), NULL, a.attacl::text, NULL,
       col_description(a.attrelid, a.attnum)
FROM pg_attribute AS a
JOIN pg_class AS c ON c.oid = a.attrelid
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE a.attnum > 0 AND NOT a.attisdropped
  AND (n.nspname = 'rememberstack_graph_internal'
       OR c.oid IN ('public.relations'::regclass,
                    'public.v_memory_entity_survivor'::regclass))
UNION ALL
SELECT 'function', p.oid::regprocedure::text, pg_get_functiondef(p.oid),
       pg_get_userbyid(p.proowner)::text, p.proacl::text, p.proconfig::text,
       obj_description(p.oid, 'pg_proc')
FROM pg_proc AS p
JOIN pg_namespace AS n ON n.oid = p.pronamespace
WHERE n.nspname = 'rememberstack_graph_internal'
   OR (n.nspname = 'memory_v1'
       AND p.proname IN ('graph_neighborhood', 'graph_path', 'graph_citation_path'))
UNION ALL
SELECT 'role', r.rolname::text,
       format('login=%s inherit=%s query_member=%s', r.rolcanlogin, r.rolinherit,
              pg_has_role(r.rolname, 'rememberstack_query_' || current_database(),
                          'MEMBER')),
       NULL, NULL, r.rolconfig::text, NULL
FROM pg_roles AS r
WHERE r.rolname IN ('rememberstack_query_' || current_database(),
                    'rememberstack_graph_' || current_database())
ORDER BY 1, 2
"""
"""The graph catalog a repair owns: definitions, owners, grants (with their
grantors), planner settings and comments, keyed by name."""


def test_graph_catalog_repair_from_nothing_equals_the_migrated_catalog(
    database_engine: Engine,
) -> None:
    """At head (D182) a repair rebuilds exactly what the migrations created.

    From a freshly migrated database the whole graph schema, the three
    helpers, the graph role's column grants and both roles' limits are
    removed; the repair must restore every definition, owner, grant, setting
    and comment as the migrations left them.
    """
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", load_database_settings().sqlalchemy_url())
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    database_engine.dispose()
    with database_engine.connect() as connection:
        migrated = connection.execute(text(_GRAPH_CATALOG)).all()
    assert [row.kind for row in migrated].count("relation") == 5
    assert [row.kind for row in migrated].count("function") == 5

    with database_engine.begin() as connection:
        query_role, graph_role = connection.execute(
            text(
                "SELECT quote_ident('rememberstack_query_' || current_database()),"
                " quote_ident('rememberstack_graph_' || current_database())"
            )
        ).one()
        for helper in (
            "graph_neighborhood(uuid, integer, text[], timestamptz, timestamptz,"
            " integer, integer, integer, integer)",
            "graph_path(uuid, uuid, integer, text[], timestamptz, timestamptz,"
            " integer, integer, integer, integer)",
            "graph_citation_path(uuid, uuid, integer, integer, integer, integer,"
            " integer)",
        ):
            connection.exec_driver_sql(f"DROP FUNCTION memory_v1.{helper}")
        connection.exec_driver_sql("DROP SCHEMA rememberstack_graph_internal CASCADE")
        connection.exec_driver_sql(
            "REVOKE SELECT ON public.relations, public.v_memory_entity_survivor"
            f" FROM {graph_role}"
        )
        connection.exec_driver_sql(f"ALTER ROLE {query_role} RESET ALL")
        connection.exec_driver_sql(f"ALTER ROLE {graph_role} RESET ALL")

    result = ensure_graph_catalog(engine=database_engine)

    assert result.changed is True
    assert result.problems_after == ()
    with database_engine.connect() as connection:
        repaired = connection.execute(text(_GRAPH_CATALOG)).all()
    assert repaired == migrated


def test_a_missing_exact_generation_is_not_ready(
    ready_rows: tuple[Engine, UUID],
) -> None:
    engine, version_id = ready_rows
    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.CONVERT: "convert-v1",
            PipelineStage.STRUCTURE: "different-generation",
        },
    ).inspect(version_ids=(version_id,), require=_requirements(p3=True))

    assert report.ready is False
    assert report.versions[0].stages[1].status == "missing"


def test_completed_pipeline_without_publication_is_not_p3_ready(
    ready_rows: tuple[Engine, UUID],
) -> None:
    engine, version_id = ready_rows

    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.CONVERT: "convert-v1",
            PipelineStage.STRUCTURE: "struct-v1",
        },
    ).inspect(version_ids=(version_id,), require=_requirements(p3=True))

    assert report.ready is False
    assert report.capabilities["p3"].ready is False


def test_terminal_status_without_a_completion_timestamp_fails_closed(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Projection freshness requires a timestamp from every terminal stage."""
    engine, version_id = ready_rows
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET finished_at = NULL"
                " WHERE"
                " target_id = :version_id AND stage = 'structure'"
            ),
            {"version_id": version_id},
        )

    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.CONVERT: "convert-v1",
            PipelineStage.STRUCTURE: "struct-v1",
        },
    ).inspect(version_ids=(version_id,), require=_requirements(p3=True))

    assert report.ready is False
    assert report.versions[0].ready is False
    assert report.versions[0].stages[1].status == "succeeded"
    assert report.versions[0].stages[1].finished_at is None


def _seed_document_version(engine: Engine, *, version_id: UUID) -> UUID:
    """Insert a document_versions row (no representation) and return its doc_id."""
    doc_id = uuid4()
    content_hash = f"readiness-{version_id}"
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (doc_id, source_kind,"
                " source_ref, title) VALUES (:doc, 'upload', :ref, 'Readiness')"
            ),
            {"doc": doc_id, "ref": content_hash},
        )
        connection.execute(
            text(
                "INSERT INTO content_objects (content_hash, mime,"
                " raw_uri) VALUES (:hash, 'text/plain', :uri)"
            ),
            {"hash": content_hash, "uri": f"mem://{content_hash}"},
        )
        connection.execute(
            text(
                "INSERT INTO document_versions (version_id, doc_id,"
                " content_hash, version_no, status)"
                " VALUES (:version, :doc, :hash, 1, 'ready')"
            ),
            {"version": version_id, "doc": doc_id, "hash": content_hash},
        )
    return doc_id


def _seed_version_representation(
    engine: Engine, *, version_id: UUID, chunker_version: str | None
) -> None:
    """Attach a current representation, optionally with one chunk under a grid.

    When ``chunker_version`` is set, one chunk is written under that packing
    generation and no ``extract_claims`` processing_state rows are inserted.
    When it is ``None``, the representation is genuinely empty (D84).
    """
    doc_id = _seed_document_version(engine, version_id=version_id)
    representation_id = uuid4()
    content_hash = f"readiness-{version_id}"
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO document_representations (representation_id,"
                " version_id, route, status)"
                " VALUES (:representation, :version, 'passthrough', 'ready')"
            ),
            {"representation": representation_id, "version": version_id},
        )
        connection.execute(
            text(
                "UPDATE document_versions SET current_representation_id = :rep"
                " WHERE version_id = :version"
            ),
            {"rep": representation_id, "version": version_id},
        )
        if chunker_version is not None:
            connection.execute(
                text(
                    "INSERT INTO chunks (chunk_id, doc_id, version_id,"
                    " representation_id, ordinal, block_start, block_end,"
                    " chunk_content_hash, extraction_input_hash, char_start, char_end,"
                    " chunker_version)"
                    " VALUES (:chunk, :doc, :version, :representation, 0, 0, 0,"
                    " :hash, :hash, 0, 8, :chunker)"
                ),
                {
                    "chunk": uuid4(),
                    "doc": doc_id,
                    "version": version_id,
                    "representation": representation_id,
                    "hash": content_hash,
                    "chunker": chunker_version,
                },
            )


def _seed_embed_succeeded(
    engine: Engine, *, version_id: UUID, finished_at: datetime
) -> None:
    """Version-level embed_chunk success, which the worker stamps even at zero chunks.

    Production always has this row for a converted version: the embed_chunk work
    item runs, finds no chunks to embed, and completes. It is what supplies the
    honest completion time for the D84 empty-document arm now that the readiness
    aggregate no longer falls back to now().
    """
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id,"
                " target_kind, target_id, stage, component_version, content_hash,"
                " lane, status, attempts, finished_at)"
                " VALUES (:p, 'document_version', :v,"
                " CAST('embed_chunk' AS pipeline_stage), :c, 'hash', 'steady',"
                " 'succeeded', 1, :finished)"
            ),
            {
                "p": uuid4(),
                "v": version_id,
                "c": _EMBEDDER_VERSION,
                "finished": finished_at,
            },
        )


def _seed_chunk_extract_dead_letter(
    engine: Engine,
    *,
    version_id: UUID,
    finished_at: datetime,
    stage: PipelineStage = PipelineStage.EXTRACT_CLAIMS,
) -> UUID:
    """Dead-letter a work row for the version's single default-grid chunk."""
    processing_id = uuid4()
    with engine.begin() as connection:
        chunk_id = connection.execute(
            text(
                "SELECT chunk_id FROM chunks WHERE"
                " version_id = :v AND chunker_version = :chunker"
            ),
            {"v": version_id, "chunker": _DEFAULT_CHUNKER_VERSION},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id,"
                " target_kind, target_id, stage, component_version, content_hash,"
                " lane, status, attempts, finished_at)"
                " VALUES (:p, 'chunk', :t,"
                " CAST(:stage AS pipeline_stage), :c, 'hash', 'steady',"
                " 'dead_letter', 1, :finished)"
            ),
            {
                "p": processing_id,
                "t": chunk_id,
                "c": _EXTRACTOR_VERSION,
                "stage": stage.value,
                "finished": finished_at,
            },
        )
    return processing_id


def _seed_coordinator_extract_succeeded(
    engine: Engine, *, version_id: UUID, finished_at: datetime
) -> None:
    """Version-level extract_claims succeeded row (D84 fan-out coordinator only)."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id,"
                " target_kind, target_id, stage, component_version, content_hash,"
                " lane, status, attempts, finished_at)"
                " VALUES (:p, 'document_version', :v,"
                " CAST('extract_claims' AS pipeline_stage), :c, 'hash', 'steady',"
                " 'succeeded', 1, :finished)"
            ),
            {
                "p": uuid4(),
                "v": version_id,
                "c": _EXTRACTOR_VERSION,
                "finished": finished_at,
            },
        )


def _extract_stage_status(
    engine: Engine, *, version_id: UUID
) -> tuple[bool, str, datetime | None]:
    """Inspect extract_claims readiness only; return (ready, status, finished_at)."""
    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={PipelineStage.EXTRACT_CLAIMS: _EXTRACTOR_VERSION},
    ).inspect(version_ids=(version_id,), require=_requirements())
    stages = report.versions[0].stages
    assert len(stages) == 1
    assert stages[0].stage == PipelineStage.EXTRACT_CLAIMS.value
    return report.versions[0].ready, stages[0].status, stages[0].finished_at


def test_chunks_under_non_default_grid_without_extract_are_not_ready(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Chunks on a non-default packing grid must not look extract-complete.

    Readiness filters chunk rows by the default packing generation. Before the
    fix, a version whose only chunks used a different generation matched zero
    rows, took the empty-document 'succeeded' arm, and reported ready — so an
    agent could query a document that never extracted.
    """
    engine, version_id = ready_rows
    assert _OTHER_CHUNKER_VERSION != _DEFAULT_CHUNKER_VERSION
    _seed_version_representation(
        engine, version_id=version_id, chunker_version=_OTHER_CHUNKER_VERSION
    )

    ready, extract_status, _ = _extract_stage_status(engine, version_id=version_id)

    assert ready is False
    assert extract_status != "succeeded"
    assert extract_status == "missing"


def test_genuinely_empty_representation_extract_is_succeeded(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """D84: a representation with no chunks at all is extract-terminal."""
    engine, version_id = ready_rows
    _seed_version_representation(engine, version_id=version_id, chunker_version=None)
    _seed_embed_succeeded(
        engine,
        version_id=version_id,
        finished_at=datetime.now(tz=UTC) - timedelta(minutes=1),
    )

    ready, extract_status, _ = _extract_stage_status(engine, version_id=version_id)

    assert extract_status == "succeeded"
    assert ready is True


def test_empty_representation_without_embed_is_not_ready(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """An empty document claims readiness only from an observed embed completion.

    The aggregate used to fall back to now(), so this case reported ready off a
    timestamp that was fabricated at inspection time and differed on every call.
    Without the version's embed_chunk success there is no evidence the pipeline
    ever reached this version, so it must not report ready.
    """
    engine, version_id = ready_rows
    _seed_version_representation(engine, version_id=version_id, chunker_version=None)

    ready, extract_status, finished_at = _extract_stage_status(
        engine, version_id=version_id
    )

    assert extract_status == "succeeded"
    assert finished_at is None
    assert ready is False


def test_dead_letter_extract_keeps_its_completion_timestamp(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """dead_letter is terminal, so its ledger timestamp survives the status gate.

    The ledger stamps finished_at on the dead-letter transition and clears it
    again on replay, so the timestamp is real. Suppressing it would drop the
    answer to "when did this stop" exactly when an operator needs it most.
    """
    engine, version_id = ready_rows
    _seed_version_representation(
        engine, version_id=version_id, chunker_version=_DEFAULT_CHUNKER_VERSION
    )
    died_at = datetime.now(tz=UTC) - timedelta(minutes=3)
    _seed_chunk_extract_dead_letter(engine, version_id=version_id, finished_at=died_at)

    ready, extract_status, finished_at = _extract_stage_status(
        engine, version_id=version_id
    )

    assert extract_status == "dead_letter"
    assert finished_at is not None
    assert ready is False


@pytest.mark.parametrize("facts_expected", [True, False], ids=["facts", "claims-only"])
def test_grounding_dead_letter_explains_unscheduled_stages_until_replay(
    ready_rows: tuple[Engine, UUID], facts_expected: bool
) -> None:
    """Zero claims after failed grounding cannot complete the normalization barrier."""
    engine, version_id = ready_rows
    other_version_id = uuid4()
    _seed_version_representation(
        engine, version_id=version_id, chunker_version=_DEFAULT_CHUNKER_VERSION
    )
    finished = datetime.now(tz=UTC) - timedelta(minutes=1)
    _seed_embed_succeeded(engine, version_id=version_id, finished_at=finished)
    processing_id = _seed_chunk_extract_dead_letter(
        engine,
        version_id=version_id,
        finished_at=finished,
        stage=PipelineStage.GROUND_CLAIMS,
    )
    catalog = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.EXTRACT_CLAIMS: _EXTRACTOR_VERSION,
            PipelineStage.GROUND_CLAIMS: _EXTRACTOR_VERSION,
            PipelineStage.NORMALIZE_RELATIONS: "normalize-v1",
            PipelineStage.ADJUDICATE_OBSERVATIONS: "observe-v1",
            PipelineStage.ADJUDICATE_SUPERSESSION: "supersede-v1",
            PipelineStage.EMBED_CLAIM: "embed-claim-v1",
            PipelineStage.RECONCILE: "reconcile-v1",
            PipelineStage.LABEL_RELATION: "label-v1",
        },
    )
    layers = {ProcessingLayer.SOURCES, ProcessingLayer.CLAIMS}
    if facts_expected:
        layers.add(ProcessingLayer.FACTS)
    expected_layers = frozenset(layers)

    default_report = catalog.inspect(
        version_ids=(version_id,), require=_requirements(), layers=expected_layers
    )
    assert default_report.capabilities["pipeline"].reason == "stage_incomplete"
    assert default_report.ready is False
    default_stages = {stage.stage: stage for stage in default_report.versions[0].stages}
    assert all(stage.blocked_by is None for stage in default_stages.values())
    if facts_expected:
        assert default_stages["normalize_relations"].status == "succeeded"

    report = catalog.inspect(
        version_ids=(version_id, other_version_id),
        require=_requirements(),
        layers=expected_layers,
        include_blockers=True,
    )
    assert report.capabilities["pipeline"].reason == "stage_dead_lettered"
    downstream = {
        stage.stage: stage
        for stage in report.versions[0].stages
        if stage.stage not in {"extract_claims", "ground_claims"}
    }
    assert downstream.keys() == (
        {
            "normalize_relations",
            "adjudicate_observations",
            "adjudicate_supersession",
            "embed_claim",
            "reconcile",
            "label_relation",
        }
        if facts_expected
        else {"embed_claim", "reconcile"}
    )
    assert all(stage.status == "missing" for stage in downstream.values())
    assert all(stage.blocked_by == "ground_claims" for stage in downstream.values())
    assert all(stage.blocked_by is None for stage in report.versions[1].stages)

    WorkLedger(engine=engine, settings=WorkLedgerSettings()).replay_dead_letter(
        processing_id=processing_id
    )
    after_replay = catalog.inspect(
        version_ids=(version_id,),
        require=_requirements(),
        layers=expected_layers,
        include_blockers=True,
    )
    assert after_replay.capabilities["pipeline"].reason == "stage_incomplete"
    assert all(stage.blocked_by is None for stage in after_replay.versions[0].stages)


def test_supersession_dead_letter_only_blocks_its_own_branch(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Claim embedding can run independently of supersession and reconcile."""
    engine, version_id = ready_rows
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processing_state (processing_id,"
                " target_kind, target_id, stage, component_version, content_hash,"
                " lane, status, attempts, finished_at)"
                " VALUES (:p, 'document_version', :v, 'adjudicate_supersession',"
                " 'supersede-v1', 'hash', 'steady', 'dead_letter', 3, now())"
            ),
            {"p": uuid4(), "v": version_id},
        )
    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.EMBED_CLAIM: "embed-claim-v1",
            PipelineStage.LABEL_RELATION: "label-v1",
            PipelineStage.RECONCILE: "reconcile-v1",
            PipelineStage.ADJUDICATE_SUPERSESSION: "supersede-v1",
        },
    ).inspect(version_ids=(version_id,), require=_requirements(), include_blockers=True)
    stages = {stage.stage: stage for stage in report.versions[0].stages}
    assert stages["embed_claim"].status == "missing"
    assert stages["embed_claim"].blocked_by is None
    assert stages["reconcile"].blocked_by == "adjudicate_supersession"
    assert stages["label_relation"].blocked_by == "adjudicate_supersession"


def test_coordinator_succeeded_does_not_mask_chunk_derived_missing(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Version-level extract_claims success is only the D84 fan-out coordinator.

    Under D84 that row succeeds once one job per chunk is enqueued — not once
    extraction finishes. Preferring it over a chunk-derived missing status
    (the previous merge) let coordinator success report ready while no chunk
    had been extracted. Chunks under a non-default grid with no per-chunk
    extract rows are the same false-ready the grid filter catches; the
    coordinator row must not re-mask it.
    """
    engine, version_id = ready_rows
    assert _OTHER_CHUNKER_VERSION != _DEFAULT_CHUNKER_VERSION
    _seed_version_representation(
        engine, version_id=version_id, chunker_version=_OTHER_CHUNKER_VERSION
    )
    _seed_coordinator_extract_succeeded(
        engine,
        version_id=version_id,
        finished_at=datetime.now(tz=UTC) - timedelta(minutes=1),
    )

    ready, extract_status, _ = _extract_stage_status(engine, version_id=version_id)

    assert ready is False
    assert extract_status != "succeeded"
    assert extract_status == "missing"


def test_version_without_current_representation_extract_is_missing(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """No current representation is extract-missing, not empty-document success.

    Counting chunks against a NULL representation yields zero — the same shape
    as a genuinely empty document. They are different: empty HAS a
    representation and yields no chunks; without one, convert/structure have
    not produced a representation, so extraction cannot have happened.
    """
    engine, version_id = ready_rows
    _seed_document_version(engine, version_id=version_id)

    ready, extract_status, _ = _extract_stage_status(engine, version_id=version_id)

    assert ready is False
    assert extract_status == "missing"
    assert extract_status != "succeeded"


def test_non_succeeded_extract_carries_no_finished_at(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Non-terminal extract carries no completion timestamp.

    The aggregate previously fell through to now() for missing rows, reporting
    a completion instant for work that never completed — and a different one
    on every inspection. Terminal states do carry one; dead_letter is covered
    by test_dead_letter_extract_keeps_its_completion_timestamp.
    """
    engine, missing_version_id = ready_rows
    assert _OTHER_CHUNKER_VERSION != _DEFAULT_CHUNKER_VERSION
    _seed_version_representation(
        engine, version_id=missing_version_id, chunker_version=_OTHER_CHUNKER_VERSION
    )

    ready, extract_status, finished_at = _extract_stage_status(
        engine, version_id=missing_version_id
    )
    assert ready is False
    assert extract_status == "missing"
    assert finished_at is None

    succeeded_version_id = uuid4()
    _seed_version_representation(
        engine, version_id=succeeded_version_id, chunker_version=None
    )
    _seed_embed_succeeded(
        engine,
        version_id=succeeded_version_id,
        finished_at=datetime.now(tz=UTC) - timedelta(minutes=1),
    )
    ready, extract_status, finished_at = _extract_stage_status(
        engine, version_id=succeeded_version_id
    )
    assert extract_status == "succeeded"
    assert finished_at is not None
    assert ready is True


def test_selection_success_does_not_hide_pending_claimify(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """Both chunk stages report their real status; only grounded claims are ready."""
    engine, version_id = ready_rows
    _seed_version_representation(
        engine, version_id=version_id, chunker_version=_DEFAULT_CHUNKER_VERSION
    )
    catalog = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.EXTRACT_CLAIMS: _EXTRACTOR_VERSION,
            PipelineStage.GROUND_CLAIMS: _EXTRACTOR_VERSION,
        },
    )
    with engine.begin() as connection:
        chunk_id = connection.execute(
            text("SELECT chunk_id FROM chunks WHERE version_id=:v"), {"v": version_id}
        ).scalar_one()
        for stage, status in (
            ("extract_claims", "succeeded"),
            ("ground_claims", "pending"),
        ):
            connection.execute(
                text("""
                INSERT INTO processing_state
                  (processing_id,target_kind,target_id,stage,
                   component_version,content_hash,lane,status,attempts,finished_at)
                VALUES (:id,'chunk',:chunk,CAST(:stage AS pipeline_stage),
                        :component,'hash','steady',CAST(:status AS processing_status),1,
                        CASE WHEN :status='succeeded' THEN now() ELSE NULL END)
                """),
                {
                    "id": uuid4(),
                    "chunk": chunk_id,
                    "stage": stage,
                    "component": _EXTRACTOR_VERSION,
                    "status": status,
                },
            )
    report = catalog.inspect(version_ids=(version_id,), require=_requirements())
    assert report.ready is False
    statuses = {stage.stage: stage.status for stage in report.versions[0].stages}
    assert statuses[PipelineStage.EXTRACT_CLAIMS] == "succeeded"
    assert statuses[PipelineStage.GROUND_CLAIMS] == "pending"
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET status='succeeded',finished_at=now() WHERE stage='ground_claims' AND target_id=:chunk"
            ),
            {"chunk": chunk_id},
        )
    assert (
        catalog.inspect(version_ids=(version_id,), require=_requirements()).ready
        is True
    )


def test_parked_version_stage_reports_why_it_waits(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """A conversion parked for lack of a route says so instead of plain pending."""
    engine, version_id = ready_rows
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET status='pending', finished_at=NULL,"
                " defer_reason='no_route' WHERE target_id=:v AND stage='convert'"
            ),
            {"v": version_id},
        )
    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={
            PipelineStage.CONVERT: "convert-v1",
            PipelineStage.STRUCTURE: "struct-v1",
        },
    ).inspect(version_ids=(version_id,), require=_requirements())
    stages = {stage.stage: stage for stage in report.versions[0].stages}
    assert stages[PipelineStage.CONVERT].status == "pending"
    assert stages[PipelineStage.CONVERT].defer_reason == "no_route"
    assert stages[PipelineStage.STRUCTURE].defer_reason is None


def test_parked_chunk_stage_reports_why_it_waits(
    ready_rows: tuple[Engine, UUID],
) -> None:
    """A chunk-derived stage carries the reason its pending chunks wait."""
    engine, version_id = ready_rows
    _seed_version_representation(
        engine, version_id=version_id, chunker_version=_DEFAULT_CHUNKER_VERSION
    )
    with engine.begin() as connection:
        chunk_id = connection.execute(
            text("SELECT chunk_id FROM chunks WHERE version_id=:v"), {"v": version_id}
        ).scalar_one()
        connection.execute(
            text("""
            INSERT INTO processing_state
              (processing_id,target_kind,target_id,stage,
               component_version,content_hash,lane,status,attempts,defer_reason)
            VALUES (:id,'chunk',:chunk,'extract_claims',:component,'hash',
                    'steady','pending',0,'budget')
            """),
            {"id": uuid4(), "chunk": chunk_id, "component": _EXTRACTOR_VERSION},
        )
    report = PipelineReadinessCatalog(
        engine=engine,
        expected_components={PipelineStage.EXTRACT_CLAIMS: _EXTRACTOR_VERSION},
    ).inspect(version_ids=(version_id,), require=_requirements())
    (stage,) = report.versions[0].stages
    assert stage.status == "pending"
    assert stage.defer_reason == "budget"
