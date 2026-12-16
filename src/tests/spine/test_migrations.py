"""Real-PostgreSQL lifecycle tests for the Phase 0 Alembic schema chain."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import logging
from pathlib import Path
from threading import Event
from time import monotonic
from time import sleep
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping

from rememberstack.core.document_metadata import family_for_mime
from rememberstack.spine.catalog_contract import CatalogInventory
from rememberstack.spine.catalog_contract import SchemaContractError
from rememberstack.spine.catalog_contract import verify_schema
from rememberstack.spine.catalog_contract import verify_schema_absent
from rememberstack.spine.settings import load_database_settings
from tests.database_reset import reset_database
from tests.database_reset import truncate_data

_ROOT = Path(__file__).parents[3]
_VERSIONS = _ROOT / "src/rememberstack/spine/migrations/versions"


def _database_url() -> str:
    """Resolve the isolated integration database or skip non-database local runs."""
    try:
        return load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip(
            "REMEMBERSTACK_DATABASE_URL is required for the real PostgreSQL lifecycle"
        )


def _alembic_config(*, database_url: str) -> Config:
    """Create a repository-root Alembic configuration with an explicit test URL."""
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _inventory(*, database_url: str) -> CatalogInventory:
    """Verify and return the current catalog using a short-lived connection."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            return verify_schema(connection=connection)
    finally:
        engine.dispose()


def _verify_absent(*, database_url: str) -> None:
    """Verify downgrade cleanup using a short-lived connection."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            verify_schema_absent(connection=connection)
    finally:
        engine.dispose()


def _head_revision(*, database_url: str) -> str:
    """Read the applied Alembic head from the isolated database."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            return str(
                connection.execute(
                    statement=text("SELECT version_num FROM alembic_version")
                ).scalar_one()
            )
    finally:
        engine.dispose()


def test_revision_graph_is_one_linear_structural_chain() -> None:
    """Keep the migration graph linear and free of bootstrap/seed DML."""
    config = Config(str(_ROOT / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    revisions = tuple(script.walk_revisions(base="base", head="heads"))

    assert tuple(revision.revision for revision in reversed(revisions)) == (
        "p0_02_0001",
        "p0_02_0002",
        "p0_02_0003",
        "p0_02_0004",
        "p0_02_0005",
        "p0_02_0006",
        "p2_06_0007",
        "p3_01_0008",
        "p3_05_0009",
        "p3_07_0010",
        "p4_01_0011",
        "p6_02_0012",
        "p6_04_0013",
        "p6_05_0014",
        "p6_06_0015",
        "p7_02_0016",
        "p7_05_0017",
        "p1_03_0018",
        "p1_04_0019",
        "p5_07_0020",
        "p8_01_0021",
        "p8_01_0022",
        "p9_01_0022",
        "p9_02_0023",
        "p9_03_0024",
        "p9_04_0025",
        "p9_05_0026",
        "p9_06_0027",
        "p9_07_0028",
        "p9_08_0029",
        "p9_09_0030",
        "p9_10_0031",
        "p9_11_0032",
        "p9_13_0034",
        "p9_14_0035",
        "p9_15_0036",
        "p9_16_0037",
        "p9_17_0038",
        "p9_18_0039",
        "p9_19_0040",
        "p9_20_0041",
        "p9_21_0042",
        "p9_22_0043",
        "p9_23_0044",
        "p9_24_0045",
        "p9_25_0046",
        "p9_26_0047",
        "p9_27_0048",
        "p9_28_0049",
        "p9_29_0050",
        "p9_30_0051",
        "p9_31_0052",
        "p9_32_0053",
        "p9_33_0054",
        "p9_34_0055",
        "p9_35_0056",
        "p9_36_0057",
        "p9_37_0058",
        "p9_38_0059",
        "p9_39_0060",
        "p9_40_0061",
        "p9_41_0062",
        "p9_42_0063",
        "p9_43_0064",
        "p9_44_0065",
        "p9_45_0066",
        "p9_46_0067",
        "p9_47_0068",
        "p9_48_0069",
        "p9_49_0070",
        "p9_50_0071",
        "p9_51_0072",
        "p9_52_0073",
        "p9_53_0074",
        "p9_54_0075",
        "p9_55_0076",
        "p9_56_0077",
        "p9_57_0078",
        "p9_58_0079",
        "p9_59_0080",
        "p9_60_0081",
        "p9_61_0082",
        "p9_62_0083",
        "p9_63_0084",
        "p9_64_0085",
        "p9_65_0086",
        "p9_66_0087",
        "p9_67_0088",
        "p9_68_0089",
        "p9_69_0090",
        "p9_70_0091",
        "p9_71_0092",
        "p9_72_0093",
        "p9_73_0094",
        "p9_74_0095",
        "p9_75_0096",
        "p9_76_0097",
        "p9_77_0098",
        "p9_78_0099",
        "p9_79_0100",
        "p9_80_0101",
        "p9_81_0102",
        "p9_82_0103",
        "p9_83_0104",
        "p9_84_0105",
        "p9_85_0106",
        "p9_86_0107",
    )
    assert len(script.get_heads()) == 1

    migration_source = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(_VERSIONS.glob("p*_*.py"))
    ).lower()
    # No deployment/bootstrap seed DML belongs in this chain. Pin the writes
    # by revision rather than by count, so a new INSERT anywhere else fails
    # here even if another one is removed: D79's structural migration performs
    # the required legacy-generation backfill, D102's is a derived-projection
    # trigger, and p9_23_0044's DOWNGRADE rebuilds a derived cache from the
    # aliases already present (D103), and D140 fills its selection projection
    # from existing versions and rewrites it per lineage in a trigger
    # function. D159 converts D74 forget manifests into forget records and
    # enqueues the unfinished ones' sweeps. D181 writes each entity's stored
    # survivor from the existing redirects, in its trigger and its
    # reconciliation, and D182 recreates those functions, the version-scope
    # rewrite and the document binding upsert without the deployment column.
    # All derive from existing rows; none seeds a deployment.
    inserts_per_revision = {
        path.name: path.read_text(encoding="utf-8").lower().count("insert into")
        for path in _VERSIONS.glob("p*_*.py")
        if "insert into" in path.read_text(encoding="utf-8").lower()
    }
    assert inserts_per_revision == {
        "p1_04_0019_d79_structure_generations.py": 1,
        "p9_22_0043_document_entity_bindings.py": 1,
        "p9_23_0044_drop_generic_identifier_guard.py": 1,
        "p9_35_0056_document_metadata.py": 2,
        "p9_38_0059_d140_effective_time.py": 2,
        "p9_54_0075_forget_records.py": 2,
        "p9_74_0095_document_t0_v2.py": 2,
        "p9_77_0098_entity_survivors.py": 3,
        "p9_80_0101_drop_deployment_id.py": 5,
    }
    assert "bootstrap_deployment" not in migration_source


def test_batch_b_indexes_have_bound_columns_and_predicates() -> None:
    """Lock the two new partial indexes, not merely their catalog names."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            definitions = {
                row["indexname"]: " ".join(row["indexdef"].split())
                for row in connection.execute(
                    text(
                        "SELECT indexname, indexdef FROM pg_indexes"
                        " WHERE schemaname = 'public'"
                        " AND indexname IN"
                        " ('ix_claims_valid_window', 'ix_resdec_entity_live')"
                    )
                ).mappings()
            }
    finally:
        engine.dispose()

    assert definitions == {
        "ix_claims_valid_window": (
            "CREATE INDEX ix_claims_valid_window ON public.claims USING btree"
            " (claim_valid_from, claim_valid_until) WHERE"
            " (claim_valid_precision <> 'unknown'::claim_valid_precision)"
        ),
        "ix_resdec_entity_live": (
            "CREATE INDEX ix_resdec_entity_live ON ONLY public.resolution_decisions"
            " USING btree (entity_id, mention_id) WHERE"
            " (superseded_by IS NULL)"
        ),
    }


def test_upgrade_retries_contended_revision_after_autocommit() -> None:
    """An ordinary reader delays DDL, then both readers and the upgrade proceed."""
    database_url = _database_url()
    config = Config()
    config.set_main_option("script_location", str(_VERSIONS.parent))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    before = "p9_54_0075"
    command.upgrade(config=config, revision=before)
    config.set_main_option("migration_lock_timeout_seconds", "0.1")
    engine = create_engine(database_url)
    retry = Event()
    resume = Event()

    class ObserveRetry(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "SQLSTATE 55P03" in record.getMessage():
                retry.set()
                resume.wait(timeout=10)

    notice = ObserveRetry()
    logger = logging.getLogger("alembic.runtime.migration")
    logger.addHandler(notice)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor, engine.connect() as reader:
            reader.exec_driver_sql("SELECT doc_id FROM documents LIMIT 1")
            pending = executor.submit(command.upgrade, config=config, revision="head")
            try:
                assert retry.wait(timeout=5), "DDL did not time out behind the reader"
                with engine.begin() as other_reader:
                    other_reader.exec_driver_sql("SET LOCAL statement_timeout = '1s'")
                    other_reader.exec_driver_sql("SELECT doc_id FROM documents LIMIT 1")
                    assert (
                        other_reader.exec_driver_sql(
                            "SELECT version_num FROM alembic_version"
                        ).scalar_one()
                        == before
                    )
                    # The release is still at its old revision, but the first
                    # attempt's idempotent autocommit phase already committed.
                    assert (
                        other_reader.exec_driver_sql(
                            "SELECT 'reopened_unarchive'::adjudication_outcome"
                        ).scalar_one()
                        == "reopened_unarchive"
                    )
                    assert other_reader.exec_driver_sql(
                        "SELECT pg_try_advisory_xact_lock(1919251316, 153)"
                    ).scalar_one()
            finally:
                reader.rollback()
                resume.set()
            pending.result(timeout=15)
        assert _head_revision(database_url=database_url) == "p9_86_0107"
    finally:
        logger.removeHandler(notice)
        engine.dispose()


def test_postgres_p1_schema_searches_and_audits_chunk_authority() -> None:
    """Prove D94 vector/BM25 search, fixed dimensions, and the orphan auditor."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    command.upgrade(config=config, revision="head")
    chunk_id = uuid4()
    claim_id = uuid4()
    query_vector = "[1," + "0," * 1534 + "0]"
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                # The searches below rank the whole store, which no deployment
                # scopes since D182: start this rolled-back transaction empty.
                truncate_data(connection=connection)
                connection.execute(
                    text(
                        "INSERT INTO chunks (chunk_id, doc_id, version_id,"
                        " representation_id, ordinal, block_start, block_end,"
                        " chunk_content_hash, extraction_input_hash, char_start, char_end)"
                        " VALUES (:chunk, :doc, :version, :representation,"
                        " 0, 0, 0, 'd94-content', 'd94-input', 0, 26)"
                    ),
                    {
                        "chunk": chunk_id,
                        "doc": uuid4(),
                        "version": uuid4(),
                        "representation": uuid4(),
                    },
                )
                attestation = {
                    "model": "qwen/qwen3-embedding-8b",
                    "policy": "p1-search-input-1",
                    "hash": "a" * 64,
                    "vector": query_vector,
                }
                connection.execute(
                    text(
                        "INSERT INTO chunk_search (chunk_id, search_text,"
                        " embedding, embedding_model, embedding_input_policy_version,"
                        " embedding_text_hash) VALUES (:chunk,"
                        " 'a concise retrieval contract', CAST(:vector AS vector),"
                        " :model, :policy, :hash)"
                    ),
                    {"chunk": chunk_id, **attestation},
                )
                connection.execute(
                    text(
                        "INSERT INTO claims (claim_id, doc_id, chunk_id,"
                        " claim_text, source_span, char_start, char_end, anchor_ok,"
                        " window_membership_ok, extractor_version, embedding,"
                        " embedding_model, embedding_input_policy_version,"
                        " embedding_text_hash) VALUES (:claim, :doc, :chunk,"
                        " 'PostgreSQL ranks this claim', 'PostgreSQL ranks this claim',"
                        " 0, 27, true, true, 'extractor-d94', CAST(:vector AS vector),"
                        " :model, :policy, :hash)"
                    ),
                    {
                        "claim": claim_id,
                        "doc": uuid4(),
                        "chunk": chunk_id,
                        **attestation,
                    },
                )
                connection.execute(
                    text(
                        "INSERT INTO p1_search_channels (target, channel,"
                        " embedding_model, embedding_dimension,"
                        " embedding_input_policy_version, text_config, ready) VALUES"
                        " ('chunks', 'semantic', :model, 1536, :policy,"
                        " NULL, true),"
                        " ('chunks', 'bm25', NULL, NULL, NULL, 'simple', true)"
                    ),
                    {"model": attestation["model"], "policy": attestation["policy"]},
                )

                vector_types = {
                    str(row[0]): str(row[1])
                    for row in connection.execute(
                        text(
                            "SELECT c.relname, format_type(a.atttypid, a.atttypmod)"
                            " FROM pg_attribute AS a"
                            " JOIN pg_class AS c ON c.oid = a.attrelid"
                            " JOIN pg_namespace AS n ON n.oid = c.relnamespace"
                            " WHERE n.nspname = 'public' AND a.attname = 'embedding'"
                            " AND c.relname = ANY(:tables)"
                        ),
                        {
                            "tables": [
                                "chunk_search",
                                "claims",
                                "relations",
                                "observations",
                                "entities",
                            ]
                        },
                    ).all()
                }
                assert vector_types == {
                    "chunk_search": "vector(1536)",
                    "claims": "vector(1536)",
                    "relations": "vector(1536)",
                    "observations": "vector(1536)",
                    "entities": "vector(1536)",
                }
                assert (
                    connection.execute(
                        text(
                            "SELECT relkind FROM pg_class WHERE oid = 'claims'::regclass"
                        )
                    ).scalar_one()
                    == "r"
                )
                connection.execute(
                    text("SET LOCAL hnsw.iterative_scan = 'strict_order'")
                )
                semantic_id = connection.execute(
                    text(
                        "SELECT chunk_id FROM chunk_search"
                        " ORDER BY embedding <=> CAST(:vector AS vector) LIMIT 1"
                    ),
                    {"vector": query_vector},
                ).scalar_one()
                lexical_id = connection.execute(
                    text(
                        "SELECT chunk_id FROM chunk_search"
                        " ORDER BY search_text <@>"
                        " to_bm25query('retrieval', 'ix_chunk_search_bm25') LIMIT 1"
                    )
                ).scalar_one()
                claim_lexical_id = connection.execute(
                    text(
                        "SELECT claim_id FROM claims WHERE is_current_testimony"
                        " ORDER BY claim_text <@>"
                        " to_bm25query('PostgreSQL', 'ix_claims_current_bm25') LIMIT 1"
                    )
                ).scalar_one()
                assert semantic_id == lexical_id == chunk_id
                assert claim_lexical_id == claim_id

                connection.execute(
                    text("DELETE FROM chunks WHERE chunk_id = :chunk"),
                    {"chunk": chunk_id},
                )
                with pytest.raises(
                    SchemaContractError,
                    match="chunk_search contains 1 rows without chunk authority",
                ):
                    verify_schema(connection=connection)
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_claim_citation_coordinate_migration_deduplicates_real_rows() -> None:
    """Two extraction generations collapse to one stable citation and downgrade cleanly."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p6_04_0013")
    deployment_id = uuid4()
    doc_id = uuid4()
    chunk_id = uuid4()
    artifact_id = uuid4()
    claim_ids = (uuid4(), uuid4())
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket)"
                    " VALUES (:deployment, 'citation-migration', 'Citation migration',"
                    " 'mem://raw', 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO documents (doc_id, deployment_id, source_kind, source_ref)"
                    " VALUES (:doc, :deployment, 'test', 'citation-migration')"
                ),
                {"doc": doc_id, "deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO chunks (chunk_id, deployment_id, doc_id, version_id,"
                    " representation_id, ordinal, block_start, block_end,"
                    " chunk_content_hash, extraction_input_hash, char_start, char_end)"
                    " VALUES (:chunk, :deployment, :doc, :version, :representation,"
                    " 0, 0, 0, 'stable-coordinate', 'input-coordinate', 0, 20)"
                ),
                {
                    "chunk": chunk_id,
                    "deployment": deployment_id,
                    "doc": doc_id,
                    "version": uuid4(),
                    "representation": uuid4(),
                },
            )
            for ordinal, claim_id in enumerate(claim_ids):
                connection.execute(
                    text(
                        "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                        " claim_text, source_span, char_start, char_end, anchor_ok,"
                        " window_membership_ok, extractor_version)"
                        " VALUES (:claim, :deployment, :doc, :chunk, :body, :body,"
                        " 0, 20, true, true, :extractor)"
                    ),
                    {
                        "claim": claim_id,
                        "deployment": deployment_id,
                        "doc": doc_id,
                        "chunk": chunk_id,
                        "body": f"extraction generation {ordinal}",
                        "extractor": f"extractor-{ordinal}",
                    },
                )
            connection.execute(
                text(
                    "INSERT INTO knowledge_artifacts (artifact_id, deployment_id, layer,"
                    " page_kind, git_path) VALUES"
                    " (:artifact, :deployment, 'K1', 'compiled', 'k/citation.md')"
                ),
                {"artifact": artifact_id, "deployment": deployment_id},
            )
            for claim_id in claim_ids:
                connection.execute(
                    text(
                        "INSERT INTO knowledge_artifact_evidence (evidence_link_id,"
                        " deployment_id, artifact_id, claim_id, role)"
                        " VALUES (:link, :deployment, :artifact, :claim, 'supports')"
                    ),
                    {
                        "link": uuid4(),
                        "deployment": deployment_id,
                        "artifact": artifact_id,
                        "claim": claim_id,
                    },
                )

        command.upgrade(config=config, revision="p6_05_0014")
        with engine.connect() as connection:
            stable_rows = connection.execute(
                text(
                    "SELECT claim_lineage_id, claim_chunk_content_hash"
                    " FROM knowledge_artifact_evidence WHERE artifact_id = :artifact"
                ),
                {"artifact": artifact_id},
            ).all()
        assert stable_rows == [(doc_id, "stable-coordinate")]

        command.downgrade(config=config, revision="p6_04_0013")
        with engine.connect() as connection:
            restored_claim_id = connection.execute(
                text(
                    "SELECT claim_id FROM knowledge_artifact_evidence"
                    " WHERE artifact_id = :artifact"
                ),
                {"artifact": artifact_id},
            ).scalar_one()
        assert restored_claim_id in claim_ids
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_d79_migration_backfills_existing_tree_as_legacy_generation() -> None:
    """Existing first-write section rows gain one immutable legacy wrapper/current pointer."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p1_03_0018")
    deployment_id = uuid4()
    doc_id = uuid4()
    version_id = uuid4()
    representation_id = uuid4()
    section_id = uuid4()
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket)"
                    " VALUES (:deployment, 'd79-backfill', 'D79 backfill',"
                    " 'mem://raw', 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO content_objects (deployment_id, content_hash, mime,"
                    " byte_size, raw_uri) VALUES"
                    " (:deployment, 'legacy-content', 'text/markdown', 1, 'raw')"
                ),
                {"deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                    " source_ref, title) VALUES"
                    " (:doc, :deployment, 'test', 'legacy', 'Legacy')"
                ),
                {"doc": doc_id, "deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO document_versions (version_id, deployment_id, doc_id,"
                    " content_hash, version_no, status) VALUES"
                    " (:version, :deployment, :doc, 'legacy-content', 1, 'ready')"
                ),
                {"version": version_id, "deployment": deployment_id, "doc": doc_id},
            )
            connection.execute(
                text(
                    "INSERT INTO document_representations (representation_id,"
                    " deployment_id, version_id, route, structurer_name,"
                    " structurer_version, pageindex_uri, status) VALUES"
                    " (:representation, :deployment, :version, 'passthrough',"
                    " 'pageindex_llm', 'e0-structure-2026.07c:temp0-1',"
                    " 'legacy/pageindex.json', 'ready')"
                ),
                {
                    "representation": representation_id,
                    "deployment": deployment_id,
                    "version": version_id,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO document_sections (section_id, deployment_id, doc_id,"
                    " version_id, representation_id, node_path, block_start, block_end,"
                    " title, role, char_start, char_end, ordinal, structurer_version)"
                    " VALUES (:section, :deployment, :doc, :version, :representation,"
                    " '0', 0, 0, 'Legacy', 'body', 0, 1, 0,"
                    " 'e0-structure-2026.07c:temp0-1')"
                ),
                {
                    "section": section_id,
                    "deployment": deployment_id,
                    "doc": doc_id,
                    "version": version_id,
                    "representation": representation_id,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO document_sections (section_id, deployment_id, doc_id,"
                    " version_id, representation_id, node_path, block_start, block_end,"
                    " title, role, char_start, char_end, ordinal, structurer_version)"
                    " VALUES (:section, :deployment, :doc, :version, :representation,"
                    " '0.1', 0, 0, 'Legacy Child', 'body', 0, 1, 1,"
                    " 'e0-structure-2026.07c:temp0-1')"
                ),
                {
                    "section": uuid4(),
                    "deployment": deployment_id,
                    "doc": doc_id,
                    "version": version_id,
                    "representation": representation_id,
                },
            )

        command.upgrade(config=config, revision="head")
        with engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT g.structure_generation_id, g.route_tag::text AS route,"
                        " g.skeleton_version, g.skeleton_producer_family,"
                        " g.roles_version, g.summary_version,"
                        " g.placement_version, g.pageindex_uri,"
                        " r.current_structure_generation_id"
                        " FROM document_structure_generations g"
                        " JOIN document_representations r"
                        " ON r.representation_id = g.representation_id"
                        " WHERE g.representation_id = :representation"
                    ),
                    {"representation": representation_id},
                )
                .mappings()
                .one()
            )
        assert row["route"] == "legacy"
        assert row["skeleton_version"] == "e0-structure-2026.07c:temp0-1"
        assert row["skeleton_producer_family"] == "legacy-unknown"
        assert row["roles_version"] == "e0-structure-2026.07c:temp0-1"
        assert row["summary_version"] is None
        assert row["placement_version"] is None
        assert row["pageindex_uri"] == "legacy/pageindex.json"
        assert row["current_structure_generation_id"] == row["structure_generation_id"]
        with engine.connect() as connection:
            sections = (
                connection.execute(
                    text(
                        "SELECT node_path, structure_generation_id, normalized_title"
                        " FROM document_sections"
                        " WHERE representation_id = :representation ORDER BY node_path"
                    ),
                    {"representation": representation_id},
                )
                .mappings()
                .all()
            )
        # a MULTI-section legacy tree wraps under ONE generation (review gap)
        assert [section["node_path"] for section in sections] == ["0", "0.1"]
        assert {section["structure_generation_id"] for section in sections} == {
            row["structure_generation_id"]
        }
        assert {section["normalized_title"] for section in sections} == {""}
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_postgresql_fresh_downgrade_reupgrade_mutation_and_noop_lifecycle() -> None:
    """Exercise the complete PostgreSQL 18 lifecycle and negative catalog proof."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)

    reset_database(config=config)
    _verify_absent(database_url=database_url)

    command.upgrade(config=config, revision="head")
    fresh_inventory = _inventory(database_url=database_url)
    assert fresh_inventory.server_version.startswith("PostgreSQL 1")
    assert fresh_inventory.hash_child_counts == {
        "document_entity_bindings": 64,
        "observation_evidence": 64,
        "relation_evidence": 64,
    }
    assert len(fresh_inventory.tables) == 97
    assert fresh_inventory.empty_tables == ("deployments", "entity_types", "predicates")

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(statement=text("DROP TABLE relation_evidence_p63"))
        with engine.connect() as connection:
            with pytest.raises(SchemaContractError, match="relation_evidence_p63"):
                verify_schema(connection=connection)
    finally:
        engine.dispose()

    reset_database(config=config)
    _verify_absent(database_url=database_url)
    command.upgrade(config=config, revision="head")
    restored_inventory = _inventory(database_url=database_url)
    assert restored_inventory == fresh_inventory

    head_before_noop = _head_revision(database_url=database_url)
    command.upgrade(config=config, revision="head")
    head_after_noop = _head_revision(database_url=database_url)
    assert head_before_noop == head_after_noop == "p9_86_0107"
    assert _inventory(database_url=database_url) == restored_inventory


def test_context_operation_rename_migrates_existing_catalog_rows() -> None:
    """D114 upgrades and downgrades names, plans, intents, and bundle shape."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_27_0048")
    deployment_id = uuid4()
    rows = (
        {
            "operation_id": uuid4(),
            "name": "testimony_context",
            "description": (
                "High-recall current testimony: confirmed claims and source passages only."
            ),
            "execution_plan": (
                '{"kind":"primitive_chain","steps":[{"op":"testimony_context"}]}'
            ),
            "result_contract": "envelope",
            "output_grain": "evidence",
            "answer_intent": "testimony",
            "version": 1,
            "result_schema": "{}",
        },
        {
            "operation_id": uuid4(),
            "name": "fact_context",
            "description": "facts",
            "execution_plan": (
                '{"kind":"primitive_chain","steps":'
                '[{"op":"graph_neighborhood"},{"op":"fact_context"}]}'
            ),
            "result_contract": "envelope",
            "output_grain": "fact",
            "answer_intent": "facts",
            "version": 2,
            "result_schema": "{}",
        },
        {
            "operation_id": uuid4(),
            "name": "answer_context",
            "description": (
                "Complete testimony and neighborhood-aware fact responses side by side"
                " in ContextBundle/v1."
            ),
            "execution_plan": (
                '{"kind":"operation_bundle","children":'
                '["testimony_context","fact_context"]}'
            ),
            "result_contract": "context_bundle_v1",
            "output_grain": None,
            "answer_intent": "combined_context",
            "version": 2,
            "result_schema": (
                '{"title":"ContextBundleV1","description":"complete testimony and fact'
                ' reads","properties":{"contract":{"const":"ContextBundle/v1"},'
                '"testimony":{},"facts":{}},"required":["testimony","facts"]}'
            ),
        },
    )
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:deployment_id, 'd114', 'D114', 'mem://raw', 'mem://artifacts',"
                    " 'mem://corpusfs')"
                ),
                {"deployment_id": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO assured_operations (operation_id, deployment_id, name,"
                    " description, parameters, result_schema, execution_plan,"
                    " result_contract, output_grain, answer_intent, version) VALUES"
                    " (:operation_id, :deployment_id, CAST(:name AS assured_operation_name),"
                    " :description, '{}'::jsonb, CAST(:result_schema AS jsonb),"
                    " CAST(:execution_plan AS jsonb),"
                    " CAST(:result_contract AS assured_result_contract),"
                    " CAST(:output_grain AS assured_output_grain),"
                    " CAST(:answer_intent AS assured_answer_intent), :version)"
                ),
                tuple({**row, "deployment_id": deployment_id} for row in rows),
            )

        command.upgrade(config=config, revision="p9_28_0049")
        with engine.connect() as connection:
            migrated = {
                row["name"]: row
                for row in connection.execute(
                    text(
                        "SELECT name::text AS name, result_contract::text AS result_contract,"
                        " answer_intent::text AS answer_intent, version, execution_plan,"
                        " result_schema FROM assured_operations"
                        " WHERE deployment_id = :deployment_id"
                    ),
                    {"deployment_id": deployment_id},
                ).mappings()
            }
        assert set(migrated) == {
            "claims_and_sources_context",
            "facts_context",
            "combined_context",
        }
        assert migrated["claims_and_sources_context"]["answer_intent"] == (
            "claims_and_sources"
        )
        assert migrated["claims_and_sources_context"]["execution_plan"]["steps"] == [
            {"op": "claims_and_sources_context"}
        ]
        assert migrated["facts_context"]["execution_plan"]["steps"][-1] == {
            "op": "facts_context"
        }
        combined = migrated["combined_context"]
        assert combined["result_contract"] == "context_bundle_v2"
        assert combined["version"] == 3
        assert combined["execution_plan"]["children"] == [
            "claims_and_sources_context",
            "facts_context",
        ]
        assert combined["result_schema"]["title"] == "ContextBundleV2"
        assert "claims_and_sources" in combined["result_schema"]["properties"]
        assert "testimony" not in combined["result_schema"]["properties"]

        command.downgrade(config=config, revision="p9_27_0048")
        with engine.connect() as connection:
            restored = {
                row["name"]: row
                for row in connection.execute(
                    text(
                        "SELECT name::text AS name, result_contract::text AS result_contract,"
                        " answer_intent::text AS answer_intent, version, result_schema"
                        " FROM assured_operations WHERE deployment_id = :deployment_id"
                    ),
                    {"deployment_id": deployment_id},
                ).mappings()
            }
        assert set(restored) == {"testimony_context", "fact_context", "answer_context"}
        assert restored["testimony_context"]["answer_intent"] == "testimony"
        assert restored["answer_context"]["result_contract"] == "context_bundle_v1"
        assert restored["answer_context"]["version"] == 2
        assert "testimony" in restored["answer_context"]["result_schema"]["properties"]
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="p9_28_0049")


def test_global_resolution_eval_migration_preserves_the_default_band() -> None:
    """I.3 keeps the global band, drops type strata, and downgrades explicitly."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_14_0035")
    deployment_id = uuid4()
    pair_id = uuid4()
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:deployment, 'i3-migration', 'I.3 migration', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO resolver_versions (deployment_id, resolver_version,"
                    " tier_config, thresholds_by_type) VALUES"
                    " (:deployment, 'resolver-i3', '{}'::jsonb,"
                    ' \'{"default": {"t3_accept": 0.91, "t3_reject": 0.63},'
                    ' "Person": {"t3_accept": 0.99, "t3_reject": 0.80}}\'::jsonb)'
                ),
                {"deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO golden_pairs (pair_id, deployment_id, entity_type,"
                    " surface_a, surface_b, label, hardness, adjudicated_by) VALUES"
                    " (:pair, :deployment, 'Person', 'John Smith', 'John Smith',"
                    " 'no_match', 'hard_negative', 'human-test')"
                ),
                {"pair": pair_id, "deployment": deployment_id},
            )

        command.upgrade(config=config, revision="p9_15_0036")
        with engine.connect() as connection:
            resolver_columns = set(
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns"
                        " WHERE table_schema = 'public'"
                        " AND table_name = 'resolver_versions'"
                    )
                ).scalars()
            )
            golden_columns = set(
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns"
                        " WHERE table_schema = 'public' AND table_name = 'golden_pairs'"
                    )
                ).scalars()
            )
            thresholds = connection.execute(
                text(
                    "SELECT thresholds FROM resolver_versions"
                    " WHERE deployment_id = :deployment"
                ),
                {"deployment": deployment_id},
            ).scalar_one()
            pair_count = connection.execute(
                text("SELECT count(*) FROM golden_pairs WHERE pair_id = :pair"),
                {"pair": pair_id},
            ).scalar_one()
            golden_index = connection.execute(
                text("SELECT to_regclass('public.ix_golden_type')")
            ).scalar_one()
            upgraded_comments = (
                connection.execute(
                    text(
                        "SELECT"
                        " col_description('resolver_versions'::regclass,"
                        " (SELECT attnum FROM pg_attribute"
                        "  WHERE attrelid = 'resolver_versions'::regclass"
                        "  AND attname = 'thresholds')) AS thresholds,"
                        " obj_description('resolver_versions'::regclass, 'pg_class')"
                        " AS resolver_table,"
                        " obj_description('golden_pairs'::regclass, 'pg_class')"
                        " AS golden_table"
                    )
                )
                .mappings()
                .one()
            )
        assert "thresholds" in resolver_columns
        assert "thresholds_by_type" not in resolver_columns
        assert "entity_type" not in golden_columns
        assert thresholds == {"t3_accept": 0.91, "t3_reject": 0.63}
        assert pair_count == 1
        assert golden_index is None
        assert upgraded_comments == {
            "thresholds": (
                "one global accept/reject band set, golden-set measured; "
                "starting points, not constants"
            ),
            "resolver_table": (
                "Versioned global resolution thresholds plus tier config and "
                "review-routing bands (D17/D22/D24/D96). Block-loose and "
                "decide-tight; thresholds are golden-set-measured starting points "
                "to be re-measured, never committed constants."
            ),
            "golden_table": (
                "Human-adjudicated ER evaluation pairs (D22/D95). Measures one "
                "global precision/recall curve plus blocking-stratum and "
                "deciding-tier diagnostics and is never used for training. "
                "Same-lemma non-matches are first-class rows; surfaces and "
                "contexts survive re-resolution."
            ),
        }

        command.downgrade(config=config, revision="p9_14_0035")
        with engine.connect() as connection:
            restored_thresholds = connection.execute(
                text(
                    "SELECT thresholds_by_type FROM resolver_versions"
                    " WHERE deployment_id = :deployment"
                ),
                {"deployment": deployment_id},
            ).scalar_one()
            restored_type = connection.execute(
                text("SELECT entity_type FROM golden_pairs WHERE pair_id = :pair"),
                {"pair": pair_id},
            ).scalar_one()
            restored_index = connection.execute(
                text("SELECT to_regclass('public.ix_golden_type')")
            ).scalar_one()
            restored_comments = (
                connection.execute(
                    text(
                        "SELECT"
                        " col_description('resolver_versions'::regclass,"
                        " (SELECT attnum FROM pg_attribute"
                        "  WHERE attrelid = 'resolver_versions'::regclass"
                        "  AND attname = 'thresholds_by_type')) AS thresholds,"
                        " obj_description('resolver_versions'::regclass, 'pg_class')"
                        " AS resolver_table,"
                        " obj_description('golden_pairs'::regclass, 'pg_class')"
                        " AS golden_table"
                    )
                )
                .mappings()
                .one()
            )
        assert restored_thresholds == {
            "default": {"t3_accept": 0.91, "t3_reject": 0.63}
        }
        assert restored_type == "Unknown"
        assert restored_index == "ix_golden_type"
        assert restored_comments == {
            "thresholds": (
                "per-entity-type accept/reject bands (golden-set-measured, D22) — "
                "starting points, not constants"
            ),
            "resolver_table": (
                "Versioned, per-type resolution thresholds + tier config + "
                "review-routing bands (D17/D22/D24). Block-loose/decide-tight; "
                "thresholds are golden-set-measured starting points to be "
                "re-measured, never committed constants."
            ),
            "golden_table": (
                "Human-adjudicated ER evaluation pairs (D22). Measures P/R and "
                "tunes per-type thresholds; never used for training. "
                "expected_blocking_tier supports blocking-stratified recall. "
                "Stored as surface+context so it survives re-resolution."
            ),
        }
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_entity_profile_migration_vacates_name_only_vectors() -> None:
    """I.4 cuts cached names, changes policy, and keeps downgrade fail-safe."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_15_0036")
    deployment_id = uuid4()
    entity_id = uuid4()
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:deployment, 'i4-migration', 'I.4 migration', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id, canonical_name,"
                    " normalized_name, profile_summary, embedding, embedding_model,"
                    " embedding_input_policy_version, embedding_text_hash) VALUES"
                    " (:entity, :deployment, 'Jan', 'jan', 'stale profile',"
                    " array_fill(0.5::real, ARRAY[1536])::vector, 'old-model',"
                    " 'entity-canonical-name-v1', 'old-hash')"
                ),
                {"entity": entity_id, "deployment": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO p1_search_channels (deployment_id, target, channel,"
                    " embedding_model, embedding_dimension,"
                    " embedding_input_policy_version, ready) VALUES"
                    " (:deployment, 'entities', 'semantic', 'old-model', 1536,"
                    " 'entity-canonical-name-v1', true)"
                ),
                {"deployment": deployment_id},
            )

        command.upgrade(config=config, revision="p9_16_0037")
        with engine.connect() as connection:
            cache = connection.execute(
                text(
                    "SELECT profile_summary, embedding, embedding_model,"
                    " embedding_input_policy_version, embedding_text_hash"
                    " FROM entities WHERE entity_id = :entity"
                ),
                {"entity": entity_id},
            ).one()
            channel = connection.execute(
                text(
                    "SELECT embedding_input_policy_version, ready"
                    " FROM p1_search_channels WHERE deployment_id = :deployment"
                    " AND target = 'entities' AND channel = 'semantic'"
                ),
                {"deployment": deployment_id},
            ).one()
            profile_indexes = {
                name: connection.execute(
                    text("SELECT to_regclass(:name)"), {"name": name}
                ).scalar_one()
                for name in (
                    "ix_observations_profile_salience",
                    "ix_relations_profile_subject_salience",
                    "ix_relations_profile_object_salience",
                )
            }
        assert tuple(cache) == (None, None, None, None, None)
        assert tuple(channel) == ("entity-profile-v2", False)
        assert all(value is not None for value in profile_indexes.values())

        command.downgrade(config=config, revision="p9_15_0036")
        with engine.connect() as connection:
            downgraded = connection.execute(
                text(
                    "SELECT embedding_input_policy_version, ready"
                    " FROM p1_search_channels WHERE deployment_id = :deployment"
                    " AND target = 'entities' AND channel = 'semantic'"
                ),
                {"deployment": deployment_id},
            ).one()
            dropped_indexes = tuple(
                connection.execute(
                    text("SELECT to_regclass(:name)"), {"name": name}
                ).scalar_one()
                for name in profile_indexes
            )
        assert tuple(downgraded) == ("entity-canonical-name-v1", False)
        assert dropped_indexes == (None, None, None)
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_resolution_uncertainty_migration_classifies_legacy_exclusions() -> None:
    """D99 retires old automatic negatives while preserving human authority."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_19_0040")
    deployment_id = uuid4()
    entity_ids = tuple(sorted((uuid4() for _ in range(4)), key=str))
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:deployment, 'd99-migration', 'D99 migration', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"deployment": deployment_id},
            )
            for ordinal, entity_id in enumerate(entity_ids):
                connection.execute(
                    text(
                        "INSERT INTO entities (entity_id, deployment_id,"
                        " canonical_name, normalized_name) VALUES"
                        " (:entity, :deployment, :name, :name)"
                    ),
                    {
                        "entity": entity_id,
                        "deployment": deployment_id,
                        "name": f"legacy-{ordinal}",
                    },
                )
            connection.execute(
                text(
                    "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                    " entity_id_high, reason, created_by) VALUES"
                    " (:deployment, :auto_low, :auto_high, 'old-auto', 'auto'),"
                    " (:deployment, :human_low, :human_high, 'human-review', 'human')"
                ),
                {
                    "deployment": deployment_id,
                    "auto_low": entity_ids[0],
                    "auto_high": entity_ids[1],
                    "human_low": entity_ids[2],
                    "human_high": entity_ids[3],
                },
            )

        command.upgrade(config=config, revision="p9_20_0041")
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT created_by::text, basis::text, is_effective"
                    " FROM resolution_exclusions ORDER BY created_by::text"
                )
            ).all()
            constraints = set(
                connection.execute(
                    text(
                        "SELECT conname FROM pg_constraint"
                        " WHERE conrelid = 'resolution_exclusions'::regclass"
                    )
                ).scalars()
            )
        assert rows == [("auto", "legacy_binary", False), ("human", "human", True)]
        assert {
            "ck_resolution_exclusions_legacy_inactive",
            "ck_resolution_exclusions_effective_retirement",
            "ck_resolution_exclusions_retirement",
        } <= constraints

        command.downgrade(config=config, revision="p9_19_0040")
        with engine.connect() as connection:
            columns = set(
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns"
                        " WHERE table_schema = 'public'"
                        " AND table_name = 'resolution_exclusions'"
                    )
                ).scalars()
            )
            actors = tuple(
                connection.execute(
                    text(
                        "SELECT created_by::text FROM resolution_exclusions"
                        " ORDER BY created_by::text"
                    )
                ).scalars()
            )
        assert "basis" not in columns
        assert actors == ("auto", "human")
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_coordinate_binding_downgrade_restores_prior_view_metadata() -> None:
    """The correction migration must leave exact p9.03 metadata on downgrade."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)

    def metadata() -> dict[str, tuple[str, str | None, str]]:
        """Read corrected view metadata that the downgrade must restore."""
        engine = create_engine(database_url)
        try:
            with engine.connect() as connection:
                rows = connection.execute(
                    text(
                        "SELECT n.nspname, c.relname,"
                        " pg_get_userbyid(c.relowner) AS owner,"
                        " obj_description(c.oid, 'pg_class') AS comment,"
                        " pg_get_viewdef(c.oid, true) AS definition"
                        " FROM pg_class AS c"
                        " JOIN pg_namespace AS n ON n.oid = c.relnamespace"
                        " WHERE (n.nspname = 'public'"
                        " AND c.relname IN"
                        " ('v_graph_survivor', 'v_memory_entity_survivor'))"
                        " OR (n.nspname = 'memory_v1'"
                        " AND c.relname = 'identity_events_visible')"
                    )
                ).mappings()
                return {
                    f"{row['nspname']}.{row['relname']}": (
                        str(row["owner"]),
                        None if row["comment"] is None else str(row["comment"]),
                        str(row["definition"]),
                    )
                    for row in rows
                }
        finally:
            engine.dispose()

    reset_database(config=config)
    command.upgrade(config=config, revision="p9_03_0024")
    expected = metadata()
    assert set(expected) == {
        "memory_v1.identity_events_visible",
        "public.v_graph_survivor",
        "public.v_memory_entity_survivor",
    }

    try:
        command.upgrade(config=config, revision="p9_27_0048")
        command.downgrade(config=config, revision="p9_03_0024")
        assert metadata() == expected
    finally:
        command.upgrade(config=config, revision="head")


def test_fresh_setup_runs_on_a_server_without_sql_pgq() -> None:
    """A fresh install reaches head on PostgreSQL 18 (D157).

    The reference server has no SQL/PGQ, so the test first proves it
    rejects ``CREATE PROPERTY GRAPH``. The migrations then create no property
    graph, and the live-graph catalog check passes.
    """
    from sqlalchemy.exc import ProgrammingError

    from rememberstack.spine.graph_catalog import graph_catalog_problems

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert (
                int(connection.execute(text("SHOW server_version_num")).scalar_one())
                // 10000
                == 18
            )
            with pytest.raises(ProgrammingError, match="syntax error"):
                connection.exec_driver_sql(
                    "CREATE PROPERTY GRAPH probe VERTEX TABLES (deployments)"
                )
            connection.rollback()
            assert (
                connection.execute(
                    text("SELECT count(*) FROM pg_class WHERE relkind = 'g'")
                ).scalar_one()
                == 0
            )
            assert graph_catalog_problems(connection=connection) == ()
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_citation_projection_migration_round_trips_graph_metadata() -> None:
    """p9_40 swaps the citation source in place and its downgrade restores p9_39.

    At p9_40 the projection carries the merged qualifiers and the helper
    expands it; the downgrade leaves the view, the helper and their grants
    exactly as p9_39 had them. The D98 catalog check flags the p9_39
    traversal and passes at head, where D182 (p9_80_0101) rewrote the helpers
    and the projection without the deployment.
    """
    from rememberstack.spine.graph_catalog import graph_catalog_problems

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)

    def metadata() -> dict[str, object]:
        """Read the objects the migration replaces, with owners and grants."""
        engine = create_engine(database_url)
        try:
            with engine.connect() as connection:
                return dict(
                    connection.execute(
                        text(
                            "SELECT"
                            " pg_get_viewdef('rememberstack_graph_internal."
                            "crossrefs_live'::regclass, true) AS view,"
                            " (SELECT relacl::text FROM pg_class WHERE oid ="
                            " 'rememberstack_graph_internal.crossrefs_live'"
                            "::regclass) AS view_acl,"
                            " p.prosrc AS helper, p.proconfig::text AS config,"
                            " p.proacl::text AS helper_acl,"
                            " obj_description(p.oid, 'pg_proc') AS comment,"
                            " pg_get_userbyid(p.proowner) AS owner"
                            " FROM pg_proc AS p"
                            " WHERE p.oid = 'memory_v1.graph_citation_path(uuid,"
                            " uuid, uuid, integer, integer, integer, integer,"
                            " integer)'::regprocedure"
                        )
                    )
                    .mappings()
                    .one()
                )
        finally:
            engine.dispose()

    def problems() -> tuple[str, ...]:
        """Run the semantic D98 catalog check."""
        engine = create_engine(database_url)
        try:
            with engine.connect() as connection:
                return graph_catalog_problems(connection=connection)
        finally:
            engine.dispose()

    reset_database(config=config)
    command.upgrade(config=config, revision="p9_39_0060")
    prior = metadata()
    assert "memory_v1.document_crossrefs_live" in str(prior["helper"])
    # the head catalog contract flags the p9_39 citation traversal and the
    # helper identities that D182 later changes
    prior_problems = problems()
    assert len(prior_problems) == 3
    assert prior_problems[0].startswith("helper identities expected")
    assert prior_problems[1].startswith(
        "helper contract mismatch for graph_citation_path"
    )
    assert prior_problems[2].startswith("citation projection columns expected")
    try:
        command.upgrade(config=config, revision="p9_40_0061")
        head = metadata()
        assert "bindings" in str(head["view"]) and "source_labels" in str(head["view"])
        assert "rememberstack_graph_internal.crossrefs_live" in str(head["helper"])
        assert "document_crossrefs_live" not in str(head["helper"])
        assert head["view_acl"] == prior["view_acl"]
        assert {
            key: head[key] for key in ("config", "helper_acl", "comment", "owner")
        } == {key: prior[key] for key in ("config", "helper_acl", "comment", "owner")}
        command.downgrade(config=config, revision="p9_39_0060")
        assert metadata() == prior
        assert problems() == prior_problems
    finally:
        command.upgrade(config=config, revision="head")
    assert problems() == ()


def test_d118_refuses_lossy_downgrade() -> None:
    """A downgrade cannot erase application receipts or restore false date semantics."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    # D182 (p9_80_0101) refuses every downgrade, so start below it.
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_75_0096")
    try:
        with pytest.raises(
            RuntimeError, match="explicitly reviewed restore/conversion"
        ):
            command.downgrade(config=config, revision="p9_27_0048")
        # D153 commits native revisions separately, including its concurrent
        # index phases. A failed older revision leaves its own schema intact;
        # it cannot undo earlier committed revisions in this invocation.
        assert _head_revision(database_url=database_url) == "p9_31_0052"
        engine = create_engine(database_url)
        try:
            with engine.connect() as connection:
                assert connection.exec_driver_sql(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.columns"
                    " WHERE table_schema='public' AND table_name='chunk_claims'"
                    " AND column_name='evidence_spans' AND is_nullable='NO')"
                ).scalar_one()
        finally:
            engine.dispose()
    finally:
        command.upgrade(config=config, revision="head")


def test_d122_refuses_a_populated_store() -> None:
    """The real migration refuses existing claims instead of converting them."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_31_0052")
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            deployment_id = uuid4()
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:deployment, 'd122-refuse', 'D122 refuse', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"deployment": deployment_id},
            )
            connection.execute(
                text(
                    """INSERT INTO claims(claim_id,deployment_id,doc_id,chunk_id,claim_text,
                    source_span,char_start,char_end,anchor_ok,window_membership_ok,
                    extractor_version)
                    VALUES(:claim,:deployment,:doc,:chunk,'populated store','populated store',
                    0,15,true,true,'test')"""
                ),
                {
                    "claim": uuid4(),
                    "deployment": deployment_id,
                    "doc": uuid4(),
                    "chunk": uuid4(),
                },
            )
        with pytest.raises(RuntimeError, match="do not convert a store"):
            command.upgrade(config=config, revision="p9_32_0053")
        assert _head_revision(database_url=database_url) == "p9_31_0052"
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d150_refuses_to_drop_staged_originals() -> None:
    """p9_46_0067 never drops the only copy of a staged managed original."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_45_0066")
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            # Only the staged row matters here, so its parent rows are skipped.
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(
                text(
                    """INSERT INTO managed_ingest_measurements (
                    measurement_id, deployment_id, doc_id, version_id,
                    ingest_attempt_id, org_id, project_id, opaque_lineage_id,
                    opaque_source_version_id, normalized_character_count,
                    canonical_source_bytes, document_version_disposition,
                    classifier_version, measurement_algorithm_version,
                    processing_profile_id, measured_at, convert_component_version,
                    lane, staged_content
                    ) VALUES (:m, :d, :doc, :v, 'ing', :org, :project, 'l', 's', 5,
                    5, 'new_version', 'c', 'a', 'doc-text-standard-v1', now(),
                    'e0', 'steady', 'bytes')"""
                ),
                {
                    "m": uuid4(),
                    "d": uuid4(),
                    "doc": uuid4(),
                    "v": uuid4(),
                    "org": uuid4(),
                    "project": uuid4(),
                },
            )
        with pytest.raises(Exception, match="holds staged originals"):
            command.upgrade(config=config, revision="p9_46_0067")
        assert _head_revision(database_url=database_url) == "p9_45_0066"
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


_BACKFILL_MIMES = (
    "text/markdown",
    "text/x-markdown",
    "text/html",
    "application/xhtml+xml",
    "application/pdf",
    "image/png",
    "audio/mpeg",
    "video/mp4",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.oasis.opendocument.text",
    "application/msword",
    "application/rtf",
    "application/vnd.ms-excel",
    "application/vnd.ms-powerpoint",
    "text/plain",
    "text/csv",
    "application/json",
    "application/octet-stream",
    "message/rfc822",
    "application/vnd.ms-outlook",
    "Text/HTML; charset=utf-8",
)
_D134_FAMILIES = {
    "text/markdown": "markdown",
    "text/x-markdown": "markdown",
    "text/html": "html",
    "application/xhtml+xml": "html",
    "application/pdf": "pdf",
    "image/png": "image",
    "audio/mpeg": "audio",
    "video/mp4": "video",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        "office"
    ),
    "application/vnd.oasis.opendocument.text": "office",
    "application/msword": "office",
    "application/rtf": "office",
    "application/vnd.ms-excel": "office",
    "application/vnd.ms-powerpoint": "office",
    "text/plain": "text",
    "text/csv": "text",
    "application/json": "other",
    "application/octet-stream": "other",
    "message/rfc822": "other",
    "application/vnd.ms-outlook": "other",
    "Text/HTML; charset=utf-8": "html",
}
"""The p9_35 (D134) family of each backfilled MIME, before D138 renamed them."""


def test_d134_backfills_metadata_and_names_for_existing_versions() -> None:
    """One metadata row per live-able version; D138 re-derives its family."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_34_0055")
    engine = create_engine(database_url)
    deployment_id = uuid4()
    versions: dict[str, tuple[object, object]] = {}
    forgotten_version = uuid4()
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:deployment, 'd134-backfill', 'D134 backfill', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"deployment": deployment_id},
            )
            for index, mime in enumerate((*_BACKFILL_MIMES, "text/plain")):
                doc_id, version_id = uuid4(), uuid4()
                forgotten = index == len(_BACKFILL_MIMES)
                content_hash = f"hash-{index}"
                connection.execute(
                    text(
                        "INSERT INTO content_objects (deployment_id, content_hash,"
                        " mime, raw_uri) VALUES (:d, :h, :mime, 'raw')"
                    ),
                    {"d": deployment_id, "h": content_hash, "mime": mime},
                )
                connection.execute(
                    text(
                        "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                        " source_ref, title) VALUES (:doc, :d, 'upload', :ref, :title)"
                    ),
                    {
                        "doc": doc_id,
                        "d": deployment_id,
                        "ref": content_hash,
                        # one lineage without a title gets no name row
                        "title": None if index == 1 else f"Doc {index}",
                    },
                )
                connection.execute(
                    text(
                        "INSERT INTO document_versions (version_id, deployment_id,"
                        " doc_id, content_hash, version_no, language, thread_ref,"
                        " published_at, source_modified_at) VALUES (:v, :d, :doc,"
                        " :h, 1, 'en', 'thread-1', '2025-01-02T00:00:00Z',"
                        " '2025-02-03T00:00:00Z')"
                    ),
                    {
                        "v": version_id,
                        "d": deployment_id,
                        "doc": doc_id,
                        "h": content_hash,
                    },
                )
                if forgotten:
                    forgotten_version = version_id
                    connection.execute(
                        text(
                            "INSERT INTO forget_manifests (forget_id, deployment_id,"
                            " doc_id, schema_version) VALUES (:f, :d, :doc, 1)"
                        ),
                        {"f": uuid4(), "d": deployment_id, "doc": doc_id},
                    )
                else:
                    versions[mime] = (version_id, doc_id)

        command.upgrade(config=config, revision="p9_35_0056")
        with engine.connect() as connection:
            rows = {
                row["version_id"]: row
                for row in connection.execute(
                    text("SELECT * FROM document_metadata")
                ).mappings()
            }
            names = {
                row["version_id"]: (
                    row["title"],
                    row["name_text"],
                    row["file_name"],
                    row["origin"],
                )
                for row in connection.execute(
                    text("SELECT * FROM document_names")
                ).mappings()
            }
        assert forgotten_version not in rows
        assert len(rows) == len(_BACKFILL_MIMES)
        for mime, (version_id, doc_id) in versions.items():
            row = rows[version_id]
            assert row["family"] == _D134_FAMILIES[mime], mime
            assert row["doc_id"] == doc_id
            assert row["language"] == "en"
            assert row["thread_ref"] == "thread-1"
            assert row["created_at"] == datetime(2025, 1, 2, tzinfo=timezone.utc)
            assert row["modified_at"] == datetime(2025, 2, 3, tzinfo=timezone.utc)
            assert row["file_name"] is None and row["source_path"] is None
            # the declared title was never recorded; the lineage title is a name
            assert row["title"] is None
            assert row["metadata_mapping_version"] == "backfill-p9_35"
        untitled = versions[_BACKFILL_MIMES[1]][0]
        assert untitled not in names
        titled = versions[_BACKFILL_MIMES[0]][0]
        # a legacy lineage title is marked as backfilled, not as observed
        assert names[titled] == ("Doc 0", "Doc 0", None, "backfill")
        assert len(names) == len(_BACKFILL_MIMES) - 1

        # D138 (p9_37) re-derives every family with the Python mapping and
        # its downgrade restores the D134 names
        def families() -> dict[object, str]:
            with engine.connect() as connection:
                return {
                    row[0]: row[1]
                    for row in connection.execute(
                        text("SELECT version_id, family FROM document_metadata")
                    )
                }

        command.upgrade(config=config, revision="p9_37_0058")
        upgraded = families()
        for mime, (version_id, _) in versions.items():
            assert upgraded[version_id] == family_for_mime(mime=mime), mime
        assert (
            upgraded[versions["application/msword"][0]] == "word"
            and upgraded[versions["application/json"][0]] == "config"
        )
        command.downgrade(config=config, revision="p9_35_0056")
        restored = families()
        for mime, (version_id, _) in versions.items():
            assert restored[version_id] == _D134_FAMILIES[mime], mime

        # a populated store refuses the lossy downgrade and stays at head
        with pytest.raises(RuntimeError, match="D134 downgrade requires"):
            command.downgrade(config=config, revision="p9_34_0055")
        assert _head_revision(database_url=database_url) == "p9_35_0056"
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM document_metadata"))
        # an empty store drops the three tables
        command.downgrade(config=config, revision="p9_34_0055")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT to_regclass('public.document_metadata')")
                ).scalar_one()
                is None
            )
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d134_own_document_name_span_downgrade_guard() -> None:
    """An empty span column drops; a recorded span refuses and stays intact."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_36_0057")
    engine = create_engine(database_url)
    claim_id = uuid4()

    def span_column_exists() -> bool:
        with engine.connect() as connection:
            return connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM information_schema.columns"
                    " WHERE table_name = 'claims'"
                    " AND column_name = 'own_document_name_span')"
                )
            ).scalar_one()

    try:
        # an unused column drops cleanly and re-adds on upgrade
        command.downgrade(config=config, revision="p9_35_0056")
        assert _head_revision(database_url=database_url) == "p9_35_0056"
        assert not span_column_exists()
        command.upgrade(config=config, revision="p9_36_0057")
        assert span_column_exists()

        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id,"
                    " claim_text, source_span, char_start, char_end, anchor_ok,"
                    " window_membership_ok, extractor_version,"
                    " own_document_name_span) VALUES (:c, :d, :doc, :chunk,"
                    " 'The report Audit_2025.pdf summarizes the audit.',"
                    " 'This report summarizes the audit.', 0, 33, true, true,"
                    " 'test-extractor', int4range(11, 25))"
                ),
                {"c": claim_id, "d": uuid4(), "doc": uuid4(), "chunk": uuid4()},
            )
        with pytest.raises(RuntimeError, match="own_document_name_span is recorded"):
            command.downgrade(config=config, revision="p9_35_0056")
        assert _head_revision(database_url=database_url) == "p9_36_0057"
        with engine.connect() as connection:
            stored = connection.execute(
                text(
                    "SELECT lower(own_document_name_span),"
                    " upper(own_document_name_span) FROM claims WHERE claim_id = :c"
                ),
                {"c": claim_id},
            ).one()
        assert tuple(stored) == (11, 25)
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d138_downgrade_guard_protects_search_only_readings() -> None:
    """An empty store downgrades; D138 readings refuse and stay intact."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    # D182 (p9_80_0101) refuses every downgrade, so start below it.
    command.upgrade(config=config, revision="p9_75_0096")
    engine = create_engine(database_url)

    def eligibility_column_exists() -> bool:
        with engine.connect() as connection:
            return connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM information_schema.columns"
                    " WHERE table_name = 'chunks'"
                    " AND column_name = 'extraction_eligible')"
                )
            ).scalar_one()

    try:
        # an empty store drops the columns and re-adds them on upgrade
        command.downgrade(config=config, revision="p9_36_0057")
        assert not eligibility_column_exists()
        command.upgrade(config=config, revision="p9_37_0058")
        assert eligibility_column_exists()

        deployment_id, doc_id, version_id = uuid4(), uuid4(), uuid4()
        representation_id, chunk_id = uuid4(), uuid4()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:d, 'd138-guard', 'D138 guard', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"d": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO content_objects (deployment_id, content_hash, mime,"
                    " raw_uri) VALUES (:d, 'hash-code', 'text/x-code', 'raw')"
                ),
                {"d": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                    " source_ref, title) VALUES (:doc, :d, 'upload', 'main', 'main')"
                ),
                {"doc": doc_id, "d": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO document_versions (version_id, deployment_id,"
                    " doc_id, content_hash, version_no) VALUES"
                    " (:v, :d, :doc, 'hash-code', 1)"
                ),
                {"v": version_id, "d": deployment_id, "doc": doc_id},
            )
            connection.execute(
                text(
                    "INSERT INTO document_metadata (deployment_id, version_id,"
                    " doc_id, family, metadata_mapping_version) VALUES"
                    " (:d, :v, :doc, 'markdown', 'test')"
                ),
                {"d": deployment_id, "v": version_id, "doc": doc_id},
            )
            connection.execute(
                text(
                    "INSERT INTO document_representations (representation_id,"
                    " deployment_id, version_id, route, status)"
                    " VALUES (:r, :d, :v, 'text', 'ready')"
                ),
                {"r": representation_id, "d": deployment_id, "v": version_id},
            )
            connection.execute(
                text(
                    "INSERT INTO chunks (chunk_id, deployment_id, doc_id, version_id,"
                    " representation_id, ordinal, block_start, block_end,"
                    " chunk_content_hash, extraction_input_hash, char_start,"
                    " char_end, chunker_version, extraction_eligible)"
                    " VALUES (:c, :d, :doc, :v, :r, 0, 0, 0, 'h', 'h', 0, 8,"
                    " 'test', false)"
                ),
                {
                    "c": chunk_id,
                    "d": deployment_id,
                    "doc": doc_id,
                    "v": version_id,
                    "r": representation_id,
                },
            )

        # an ineligible chunk refuses; revision and data stay intact
        with pytest.raises(RuntimeError, match="D138 downgrade requires"):
            command.downgrade(config=config, revision="p9_36_0057")
        assert _head_revision(database_url=database_url) == "p9_37_0058"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT extraction_eligible FROM chunks WHERE chunk_id = :c"),
                    {"c": chunk_id},
                ).scalar_one()
                is False
            )

        # a D138 reading refuses even before it is chunked: here a Markdown
        # file over 1 MB, a large_text profile whose family stays prose
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM chunks"))
        with pytest.raises(RuntimeError, match="D138 downgrade requires"):
            command.downgrade(config=config, revision="p9_36_0057")
        assert _head_revision(database_url=database_url) == "p9_37_0058"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT route FROM document_representations")
                ).scalar_one()
                == "text"
            )

        # a pre-D138 reading of the same prose file does not block
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE document_representations SET route = 'passthrough'")
            )
        command.downgrade(config=config, revision="p9_36_0057")
        assert not eligibility_column_exists()
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d159_upgrade_turns_d74_manifests_into_forget_records() -> None:
    """§5 test 13 (D74 part): complete stays complete; unfinished is hidden, queued."""
    import json

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_53_0074")
    engine = create_engine(database_url)
    deployment_id = uuid4()
    complete_doc, unfinished_doc = uuid4(), uuid4()
    complete_id, unfinished_id, preparing_id = uuid4(), uuid4(), uuid4()
    unfinished_version = uuid4()
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES (:d, 'd159-upgrade',"
                    " 'D159 upgrade', 'mem://raw', 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"d": deployment_id},
            )
            for doc_id, kind in ((complete_doc, "upload"), (unfinished_doc, "drive")):
                connection.execute(
                    text(
                        "INSERT INTO content_objects (deployment_id, content_hash,"
                        " mime, raw_uri) VALUES (:d, :h, 'text/plain', 'raw')"
                    ),
                    {"d": deployment_id, "h": f"hash-{doc_id}"},
                )
                connection.execute(
                    text(
                        "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                        " source_ref) VALUES (:doc, :d, :kind, :ref)"
                    ),
                    {"doc": doc_id, "d": deployment_id, "kind": kind, "ref": "file-1"},
                )
            connection.execute(
                text(
                    "INSERT INTO document_versions (version_id, deployment_id, doc_id,"
                    " content_hash, version_no) VALUES (:v, :d, :doc, :h, 1)"
                ),
                {
                    "v": unfinished_version,
                    "d": deployment_id,
                    "doc": unfinished_doc,
                    "h": f"hash-{unfinished_doc}",
                },
            )
            for forget_id, doc_id, status in (
                (complete_id, complete_doc, "complete"),
                (unfinished_id, unfinished_doc, "accepted"),
            ):
                manifest = {
                    "forget_id": str(forget_id),
                    "requested_at": "2026-11-01T00:00:00Z",
                    "fact_ids": [str(uuid4())],
                    "entity_ids": [],
                    "resolved_entity_ids": [],
                    "k_artifact_ids": [],
                    "object_keys": [f"{doc_id}/original.txt"],
                }
                connection.execute(
                    text(
                        "INSERT INTO forget_manifests (forget_id, deployment_id,"
                        " doc_id, schema_version, manifest_hash, manifest,"
                        " content_hashes, status, accepted_at, completed_at)"
                        " VALUES (:f, :d, :doc, 1, 'h', CAST(:m AS jsonb),"
                        " ARRAY[:hash], CAST(:status AS forget_manifest_status),"
                        " now(), CASE WHEN :status = 'complete' THEN now() END)"
                    ),
                    {
                        "f": forget_id,
                        "d": deployment_id,
                        "doc": doc_id,
                        "m": json.dumps(manifest),
                        "hash": f"hash-{doc_id}",
                        "status": status,
                    },
                )
            connection.execute(
                text(
                    "INSERT INTO forget_manifests (forget_id, deployment_id, doc_id,"
                    " schema_version) VALUES (:f, :d, :doc, 1)"
                ),
                {"f": preparing_id, "d": deployment_id, "doc": uuid4()},
            )
            # A queued D74 coordinator row is skipped, never run.
            connection.execute(
                text(
                    "INSERT INTO processing_state (processing_id, deployment_id,"
                    " target_kind, target_id, stage, component_version,"
                    " content_hash) VALUES (gen_random_uuid(), :d, 'document',"
                    " :doc, 'hard_forget', 'hard-forget-v1', 'h')"
                ),
                {"d": deployment_id, "doc": unfinished_doc},
            )

        command.upgrade(config=config, revision="p9_54_0075")

        with engine.connect() as connection:
            records = {
                row["forget_id"]: row
                for row in connection.execute(
                    text("SELECT * FROM forgets WHERE deployment_id = :d"),
                    {"d": deployment_id},
                ).mappings()
            }
            assert records[complete_id]["status"] == "complete"
            unfinished = records[unfinished_id]
            assert unfinished["status"] == "erasing"
            assert unfinished["version_ids"] == [unfinished_version]
            assert unfinished["content_hashes"] == [f"hash-{unfinished_doc}"]
            assert unfinished["source_identity_hash"] is not None
            # A key under the document's own prefix needs no locator.
            assert unfinished["collected"]["object_keys"] == []
            assert records[preparing_id]["status"] == "erasing"
            # The complete upload has an explicit, stable source_ref: an identity.
            assert records[complete_id]["source_identity_hash"] is not None
            hidden = connection.execute(
                text(
                    "SELECT d.deleted_at IS NOT NULL AND v.deleted_at IS NOT NULL"
                    " FROM documents d JOIN document_versions v USING (doc_id)"
                    " WHERE d.doc_id = :doc"
                ),
                {"doc": unfinished_doc},
            ).scalar_one()
            assert hidden
            work = {
                (row["target_kind"], row["status"])
                for row in connection.execute(
                    text(
                        "SELECT target_kind::text AS target_kind,"
                        " status::text AS status FROM processing_state"
                        " WHERE deployment_id = :d AND stage = 'forget'"
                    ),
                    {"d": deployment_id},
                ).mappings()
            }
            assert work == {("document", "skipped"), ("forget", "pending")}
            assert (
                connection.execute(
                    text("SELECT to_regclass('public.forget_manifests')")
                ).scalar_one()
                is None
            )
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d159_upgrade_guards_a_preparing_named_upload() -> None:
    """§5 test 13: a migrated `preparing` upload named plan.md refuses changed bytes."""
    from rememberstack.model import DocumentForgottenError
    from rememberstack.model import ForgetNotCompleteError
    from rememberstack.spine import ForgetCatalog

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_53_0074")
    engine = create_engine(database_url)
    deployment_id, doc_id = uuid4(), uuid4()
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES (:d, 'd159-plan',"
                    " 'D159 plan', 'mem://raw', 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"d": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO content_objects (deployment_id, content_hash, mime,"
                    " raw_uri) VALUES (:d, :h, 'text/markdown', 'raw')"
                ),
                {"d": deployment_id, "h": "a" * 64},
            )
            connection.execute(
                text(
                    "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                    " source_ref) VALUES (:doc, :d, 'upload', 'plan.md')"
                ),
                {"doc": doc_id, "d": deployment_id},
            )
            connection.execute(
                text(
                    "INSERT INTO document_versions (version_id, deployment_id, doc_id,"
                    " content_hash, version_no) VALUES (gen_random_uuid(), :d, :doc,"
                    " :h, 1)"
                ),
                {"d": deployment_id, "doc": doc_id, "h": "a" * 64},
            )
            # Preparing: D74 had stored no manifest and no identity hash yet.
            connection.execute(
                text(
                    "INSERT INTO forget_manifests (forget_id, deployment_id, doc_id,"
                    " schema_version) VALUES (gen_random_uuid(), :d, :doc, 1)"
                ),
                {"d": deployment_id, "doc": doc_id},
            )

        command.upgrade(config=config, revision="p9_54_0075")

        with pytest.raises(DocumentForgottenError):
            ForgetCatalog(engine=engine).guard_ingest(
                deployment_id=deployment_id,
                source_kind="upload",
                source_ref="plan.md",
                content_hash="b" * 64,
            )
        # A deliberate re-add waits until the upgraded forget leaves erasing.
        with pytest.raises(ForgetNotCompleteError):
            ForgetCatalog(engine=engine).guard_ingest(
                deployment_id=deployment_id,
                source_kind="upload",
                source_ref="plan.md",
                content_hash="b" * 64,
                allow_forgotten=True,
            )
        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT deleted_at IS NOT NULL FROM documents WHERE doc_id = :doc"
                ),
                {"doc": doc_id},
            ).scalar_one()
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


_INSERT_D162_SPLIT_CHUNK = text("""
    INSERT INTO chunks (
        chunk_id, deployment_id, doc_id, version_id, representation_id,
        ordinal, block_start, block_end, chunk_content_hash, extraction_input_hash,
        char_start, char_end, span_kind
    ) VALUES (gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),
              gen_random_uuid(),gen_random_uuid(),0,0,0,'fragment','extraction',0,1,'split')
    RETURNING chunk_id
""")


def test_d162_additive_span_kind_and_interrupted_partition_index() -> None:
    """Old writes keep the default and an interrupted concurrent build can resume."""
    from sqlalchemy.exc import DBAPIError

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_58_0079")
    engine = create_engine(database_url)
    legacy_insert = text("""
        INSERT INTO chunks (
            chunk_id, deployment_id, doc_id, version_id, representation_id,
            ordinal, block_start, block_end, chunk_content_hash, extraction_input_hash,
            char_start, char_end
        ) VALUES (gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),
                  gen_random_uuid(),gen_random_uuid(),0,0,0,'content','extraction',0,0)
        RETURNING chunk_id
    """)
    try:
        with engine.begin() as connection:
            legacy = connection.execute(legacy_insert).scalar_one()
        command.upgrade(config=config, revision="p9_59_0080")
        with engine.begin() as writer:
            after_column = writer.execute(legacy_insert).scalar_one()
            leaf, oid = writer.execute(
                text("""
                SELECT tableoid::regclass::text, tableoid::oid
                FROM chunks WHERE chunk_id=:id
            """),
                {"id": after_column},
            ).one()
            index = f"ix_chunks_split_version_{oid}"
            quote = engine.dialect.identifier_preparer.quote
            with engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as builder:
                builder.exec_driver_sql("SET lock_timeout = '100ms'")
                with pytest.raises(DBAPIError) as blocked:
                    builder.exec_driver_sql(
                        f"CREATE INDEX CONCURRENTLY {quote(index)} ON public.{quote(leaf)}"
                        " (version_id) WHERE span_kind='split'"
                    )
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT indisvalid FROM pg_index WHERE indexrelid=to_regclass(:name)"
                    ),
                    {"name": f"public.{index}"},
                ).scalar_one()
                is False
            )
        # The legacy writes name a deployment of their own on every row, which
        # D182 (p9_80_0101) refuses to drop; stop at the revision before it.
        command.upgrade(config=config, revision="p9_75_0096")
        with engine.begin() as connection:
            after_index = connection.execute(legacy_insert).scalar_one()
            assert (
                connection.execute(
                    text("""
                SELECT count(*) FROM chunks WHERE chunk_id=ANY(:ids) AND span_kind='whole'
               """),
                    {"ids": [legacy, after_column, after_index]},
                ).scalar_one()
                == 3
            )
            assert (
                connection.execute(
                    text("""
                SELECT i.indisvalid AND i.indisready
                FROM pg_index i WHERE indexrelid='public.ix_chunks_split_version'::regclass
            """)
                ).scalar_one()
                is True
            )
            split = connection.execute(_INSERT_D162_SPLIT_CHUNK).scalar_one()
        with pytest.raises(
            RuntimeError,
            match="D162 downgrade requires a database without split chunks",
        ):
            command.downgrade(config=config, revision="p9_58_0079")
        assert _head_revision(database_url=database_url) == "p9_59_0080"
        command.upgrade(config=config, revision="p9_75_0096")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT span_kind FROM chunks WHERE chunk_id=:id"),
                    {"id": split},
                ).scalar_one()
                == "split"
            )
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_d162_downgrade_sees_split_committed_during_lock_wait() -> None:
    """The downgrade guard takes a fresh snapshot once it holds the table lock."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_59_0080")
    config.set_main_option("sqlalchemy.isolation_level", "REPEATABLE READ")
    config.set_main_option("migration_lock_timeout_seconds", "15")
    engine = create_engine(database_url)
    blocked_by_writer = text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE relation = 'public.chunks'::regclass
              AND mode = 'AccessExclusiveLock' AND NOT granted
              AND :writer_pid = ANY(pg_blocking_pids(pid))
        )
    """)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with engine.connect() as writer, engine.connect() as observer:
                writer_pid = writer.exec_driver_sql(
                    "SELECT pg_backend_pid()"
                ).scalar_one()
                split = writer.execute(_INSERT_D162_SPLIT_CHUNK).scalar_one()
                pending = executor.submit(
                    command.downgrade, config=config, revision="p9_58_0079"
                )
                deadline = monotonic() + 5
                while not observer.execute(
                    blocked_by_writer, {"writer_pid": writer_pid}
                ).scalar_one():
                    assert monotonic() < deadline, (
                        "downgrade did not wait for the writer"
                    )
                    sleep(0.01)
                writer.commit()
            with pytest.raises(
                RuntimeError,
                match="D162 downgrade requires a database without split chunks",
            ):
                pending.result(timeout=10)
        assert _head_revision(database_url=database_url) == "p9_59_0080"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT span_kind FROM chunks WHERE chunk_id=:id"),
                    {"id": split},
                ).scalar_one()
                == "split"
            )
    finally:
        engine.dispose()
        # The split chunk names a deployment no row holds, which D182 refuses.
        head_config = _alembic_config(database_url=database_url)
        reset_database(config=head_config)
        command.upgrade(config=head_config, revision="head")


def test_d166_hub_guard_index_builds_online_resumes_and_refuses_offline_sql() -> None:
    """The partitioned membership index is built per leaf, resumes and rebuilds.

    An interrupted run is simulated by a parent created ``ON ONLY`` with one
    leaf already attached and another leaf left invalid by a failed concurrent
    build; the migration reuses the first, rebuilds the second and attaches
    every leaf, which makes the parent valid. Offline ``--sql`` is refused.
    """
    from sqlalchemy.exc import DBAPIError

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_63_0084")
    with pytest.raises(RuntimeError, match="requires an online migration"):
        command.upgrade(config=config, revision="p9_63_0084:p9_64_0085", sql=True)
    engine = create_engine(database_url)
    quote = engine.dialect.identifier_preparer.quote
    columns = "(deployment_id, entity_id, doc_id)"
    try:
        with engine.connect() as connection:
            leaves = connection.execute(
                text("""
                SELECT c.oid, c.relname FROM pg_inherits i
                JOIN pg_class c ON c.oid = i.inhrelid
                WHERE i.inhparent = 'public.document_entity_bindings'::regclass
                ORDER BY c.oid
            """)
            ).all()
        (done_oid, done_leaf), (stuck_oid, stuck_leaf) = leaves[0], leaves[1]
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as builder:
            builder.exec_driver_sql(
                "CREATE INDEX ix_document_entity_bindings_entity"
                f" ON ONLY public.document_entity_bindings {columns}"
            )
            done_index = f"ix_document_entity_bindings_entity_{done_oid}"
            builder.exec_driver_sql(
                f"CREATE INDEX CONCURRENTLY {quote(done_index)}"
                f" ON public.{quote(done_leaf)} {columns}"
            )
            builder.exec_driver_sql(
                "ALTER INDEX public.ix_document_entity_bindings_entity"
                f" ATTACH PARTITION public.{quote(done_index)}"
            )
            stuck_index = f"ix_document_entity_bindings_entity_{stuck_oid}"
            with engine.begin() as writer:
                writer.exec_driver_sql(
                    f"LOCK TABLE public.{quote(stuck_leaf)} IN ROW EXCLUSIVE MODE"
                )
                builder.exec_driver_sql("SET lock_timeout = '100ms'")
                with pytest.raises(DBAPIError) as blocked:
                    builder.exec_driver_sql(
                        f"CREATE INDEX CONCURRENTLY {quote(stuck_index)}"
                        f" ON public.{quote(stuck_leaf)} {columns}"
                    )
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT indisvalid FROM pg_index"
                        " WHERE indexrelid = to_regclass(:name)"
                    ),
                    {"name": f"public.{stuck_index}"},
                ).scalar_one()
                is False
            )
        # D182 (p9_80_0101) rebuilds these indexes without the deployment
        # column and refuses every downgrade: check them below it.
        command.upgrade(config=config, revision="p9_75_0096")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("""
                    SELECT i.indisvalid AND i.indisready FROM pg_index i
                    WHERE indexrelid =
                      'public.ix_document_entity_bindings_entity'::regclass
                """)
                ).scalar_one()
                is True
            )
            attached = connection.execute(
                text("""
                SELECT count(*) FROM pg_inherits
                WHERE inhparent =
                  'public.ix_document_entity_bindings_entity'::regclass
            """)
            ).scalar_one()
            assert attached == len(leaves) == 64
            assert (
                connection.execute(
                    text(
                        "SELECT indisvalid FROM pg_index"
                        " WHERE indexrelid = to_regclass(:name)"
                    ),
                    {"name": f"public.{stuck_index}"},
                ).scalar_one()
                is True
            )
        command.downgrade(config=config, revision="p9_63_0084")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT to_regclass('public.ix_document_entity_bindings_entity')"
                    )
                ).scalar_one()
                is None
            )
        command.upgrade(config=config, revision="head")
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d180_keyed_evidence_arms_build_online_resume_and_downgrade() -> None:
    """p9_81_0102 builds both evidence ``doc_id`` indexes, resumes an
    interrupted per-leaf build, rewrites the three evidence views and restores
    them.

    An interrupted run is simulated as in the D166 hub-guard test: the
    ``relation_evidence`` parent created ``ON ONLY`` with one leaf attached and
    another left invalid by a failed concurrent build, so that index resumes
    leaf by leaf. ``observation_evidence`` is empty and has no index, so it
    takes the one-statement path.
    """
    from sqlalchemy.exc import DBAPIError

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_80_0101")
    with pytest.raises(RuntimeError, match="indexes require an online migration"):
        command.upgrade(config=config, revision="p9_80_0101:p9_81_0102", sql=True)
    engine = create_engine(database_url)
    quote = engine.dialect.identifier_preparer.quote
    index = "ix_relation_evidence_doc"
    definitions = text(
        "SELECT pg_get_viewdef(CAST(name AS regclass)) FROM unnest(CAST(ARRAY["
        "'public.v_memory_fact_claim_live', 'public.v_memory_fact_source_qualified',"
        " 'memory_v1.evidence_lineage'] AS text[])) AS name"
    )
    try:
        with engine.connect() as connection:
            before = connection.execute(definitions).scalars().all()
            leaves = connection.execute(
                text("""
                SELECT c.oid, c.relname FROM pg_inherits i
                JOIN pg_class c ON c.oid = i.inhrelid
                WHERE i.inhparent = 'public.relation_evidence'::regclass
                ORDER BY c.oid
            """)
            ).all()
        (done_oid, done_leaf), (stuck_oid, stuck_leaf) = leaves[0], leaves[1]
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as builder:
            builder.exec_driver_sql(
                f"CREATE INDEX {index} ON ONLY public.relation_evidence (doc_id)"
            )
            done_index = f"{index}_{done_oid}"
            builder.exec_driver_sql(
                f"CREATE INDEX CONCURRENTLY {quote(done_index)}"
                f" ON public.{quote(done_leaf)} (doc_id)"
            )
            builder.exec_driver_sql(
                f"ALTER INDEX public.{index} ATTACH PARTITION public.{quote(done_index)}"
            )
            stuck_index = f"{index}_{stuck_oid}"
            with engine.begin() as writer:
                writer.exec_driver_sql(
                    f"LOCK TABLE public.{quote(stuck_leaf)} IN ROW EXCLUSIVE MODE"
                )
                builder.exec_driver_sql("SET lock_timeout = '100ms'")
                with pytest.raises(DBAPIError) as blocked:
                    builder.exec_driver_sql(
                        f"CREATE INDEX CONCURRENTLY {quote(stuck_index)}"
                        f" ON public.{quote(stuck_leaf)} (doc_id)"
                    )
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT indisvalid FROM pg_index"
                        " WHERE indexrelid = to_regclass(:name)"
                    ),
                    {"name": f"public.{stuck_index}"},
                ).scalar_one()
                is False
            )
        command.upgrade(config=config, revision="head")
        with engine.connect() as connection:
            for parent in (index, "ix_observation_evidence_doc"):
                assert (
                    connection.execute(
                        text(
                            "SELECT indisvalid AND indisready FROM pg_index"
                            " WHERE indexrelid = to_regclass(:name)"
                        ),
                        {"name": f"public.{parent}"},
                    ).scalar_one()
                    is True
                )
                attached = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_inherits"
                        " WHERE inhparent = to_regclass(:name)"
                    ),
                    {"name": f"public.{parent}"},
                ).scalar_one()
                assert attached == len(leaves) == 64
            after = connection.execute(definitions).scalars().all()
        # Each rewritten view gains a keyed lateral; the source-qualified view
        # already had lateral counts.
        assert all(
            new.count("LATERAL") > old.count("LATERAL")
            for old, new in zip(before, after, strict=True)
        )
        assert "OFFSET 0" in after[2]
        command.upgrade(config=config, revision="head")  # a rerun is a no-op
        command.downgrade(config=config, revision="p9_80_0101")
        with engine.connect() as connection:
            assert connection.execute(definitions).scalars().all() == before
            for parent in (index, "ix_observation_evidence_doc"):
                assert (
                    connection.execute(
                        text("SELECT to_regclass(:name)"), {"name": f"public.{parent}"}
                    ).scalar_one()
                    is None
                )
        command.upgrade(config=config, revision="head")
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d180_plain_sessions_of_every_role_read_with_jit_off() -> None:
    """p9_82_0103 makes JIT off the database's default, so a plain session as
    the engine's role or as the sandbox's read role reads without compiling.
    The downgrade removes the default and a rerun restores it.
    """
    import psycopg

    from rememberstack.profiles.selfhost import _provision_query_role_password
    from rememberstack.spine.migrations.versions.p9_02_0023_query_space_roles import (
        query_role_name,
    )

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    url = engine.url.set(drivername="postgresql")
    database_default = text(
        "SELECT count(*) FROM pg_db_role_setting setting"
        " JOIN pg_database d ON d.oid = setting.setdatabase"
        " WHERE d.datname = current_database() AND setting.setrole = 0"
        " AND 'jit=off' = ANY (setting.setconfig)"
    )

    def plain_jit(*, role: str | None) -> str:
        login = url if role is None else url.set(username=role)
        with psycopg.connect(login.render_as_string(hide_password=False)) as session:
            row = session.execute("SHOW jit").fetchone()
        assert row is not None
        return str(row[0])

    try:
        with psycopg.connect(url.render_as_string(hide_password=False)) as session:
            _provision_query_role_password(connection=session, engine=engine)
        assert plain_jit(role=None) == "off"
        assert plain_jit(role=query_role_name(str(url.database))) == "off"
        command.downgrade(config=config, revision="p9_81_0102")
        with engine.connect() as connection:
            assert connection.execute(database_default).scalar_one() == 0
        command.upgrade(config=config, revision="head")
        with engine.connect() as connection:
            assert connection.execute(database_default).scalar_one() == 1
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d180_carried_occurrence_check_is_planned_as_a_join() -> None:
    """p9_83_0104 moves the carried view's document condition into its
    occurrence ``EXISTS``'s ``WHERE``, so PostgreSQL joins the check instead of
    running it per claim as a subplan. The downgrade brings the subplan back
    and a rerun removes it again.
    """
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    engine = create_engine(database_url)
    plan = text(
        "EXPLAIN (COSTS OFF) SELECT claim_id FROM v_memory_claim_carried_periodised"
    )

    def subplans() -> int:
        with engine.connect() as connection:
            lines = connection.execute(plan).scalars().all()
        return sum("SubPlan" in line for line in lines)

    try:
        joined = subplans()
        command.downgrade(config=config, revision="p9_82_0103")
        assert subplans() > joined
        command.upgrade(config=config, revision="head")
        assert subplans() == joined
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d180_fact_claim_counts_downgrade_restores_the_fact_views() -> None:
    """p9_84_0105 appends two columns to ``facts_visible_history``. PostgreSQL
    cannot drop them in place, so the downgrade recreates the view and the four
    built on it; they come back with the same definitions, comments, owners
    and grants, and a rerun appends the columns again.
    """
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_83_0104")
    engine = create_engine(database_url)
    state = text(
        "SELECT c.relname, pg_get_userbyid(c.relowner) AS owner,"
        " (SELECT array_agg(item::text ORDER BY item::text)"
        "  FROM unnest(c.relacl) AS item) AS acl,"
        " pg_get_viewdef(c.oid) AS definition,"
        " obj_description(c.oid, 'pg_class') AS comment,"
        " (SELECT array_agg(a.attname || ':' || coalesce(col_description(c.oid,"
        "  a.attnum), '') || ':' || coalesce((SELECT string_agg(item::text, ','"
        "  ORDER BY item::text) FROM unnest(a.attacl) AS item), '')"
        "  ORDER BY a.attnum) FROM pg_attribute a"
        "  WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped)"
        " AS columns"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'memory_v1' AND c.relname IN ('facts_visible_history',"
        " 'facts_current', 'contradiction_members_current',"
        " 'graph_edges_current', 'graph_edges_visible_history')"
        " ORDER BY c.relname"
    )
    columns = text(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'memory_v1'"
        " AND table_name = 'facts_visible_history' ORDER BY ordinal_position"
    )
    try:
        with engine.connect() as connection:
            before = connection.execute(state).all()
        assert len(before) == 5
        command.upgrade(config=config, revision="head")
        with engine.connect() as connection:
            added = connection.execute(columns).scalars().all()[-2:]
        assert added == ["claim_count_current", "last_linked_at_current"]
        command.downgrade(config=config, revision="p9_83_0104")
        with engine.connect() as connection:
            assert connection.execute(state).all() == before
        command.upgrade(config=config, revision="head")
        with engine.connect() as connection:
            assert connection.execute(columns).scalars().all()[-2:] == added
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d166_downgrade_refuses_persisted_identity_work() -> None:
    """An empty store rolls back to p9_62_0083; recorded identity work refuses.

    The previous release reads every processing stage into its closed enum, so
    even a succeeded ``converge_identities`` slot would break it, and requests
    or verdicts cannot be re-derived without paid calls.
    """
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    # D182 (p9_80_0101) refuses every downgrade, so work below it.
    command.upgrade(config=config, revision="p9_75_0096")
    command.downgrade(config=config, revision="p9_62_0083")
    assert _head_revision(database_url=database_url) == "p9_62_0083"
    command.upgrade(config=config, revision="p9_75_0096")
    engine = create_engine(database_url)
    deployment_id = uuid4()
    rows = {
        "slot": (
            "INSERT INTO processing_state (processing_id, deployment_id,"
            " target_kind, target_id, stage, lane, component_version, content_hash,"
            " status) VALUES (:id, :d, 'identity_convergence', :id,"
            " 'converge_identities', NULL, 'v', 'v', 'succeeded')"
        ),
        "request": (
            "INSERT INTO identity_check_requests (deployment_id, entity_id)"
            " VALUES (:d, :id)"
        ),
        "generation": (
            "INSERT INTO identity_convergence_generations (deployment_id,"
            " generation, seeded_at) VALUES (:d, 'g', now())"
        ),
        "verdict": (
            "INSERT INTO identity_pair_verdicts (deployment_id, entity_id_low,"
            " entity_id_high, low_profile_hash, high_profile_hash, model,"
            " served_model, question_version, state_fingerprint, state_hash,"
            " choice, p_same, p_different, p_insufficient, confidence,"
            " nominated_by) VALUES (:d, :low, :high, 'h', 'h', 'jev-latest',"
            " 'jev', 'q', 'f', 's', 'insufficient', 0.1, 0.1, 0.8, 0.8,"
            " ARRAY['spelling'])"
        ),
    }
    low, high = sorted((uuid4(), uuid4()), key=lambda value: value.int)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:d, 'd166-downgrade', 'D166 downgrade', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"d": deployment_id},
            )
            for entity_id in (low, high):
                connection.execute(
                    text(
                        "INSERT INTO entities (entity_id, deployment_id,"
                        " canonical_name, normalized_name)"
                        " VALUES (:e, :d, 'Caroline', 'caroline')"
                    ),
                    {"e": entity_id, "d": deployment_id},
                )
        for label, statement in rows.items():
            with engine.begin() as connection:
                connection.execute(
                    text(statement),
                    {"d": deployment_id, "id": uuid4(), "low": low, "high": high},
                )
            with pytest.raises(
                RuntimeError,
                match=r"D166 downgrade refuses.*left at p9_63_0084 \(every later"
                r" revision was already downgraded\): run `upgrade head` again",
            ):
                command.downgrade(config=config, revision="p9_62_0083")
            # each revision commits on its own: the index revision rolled back,
            # the identity revision refused and kept its tables and rows
            assert _head_revision(database_url=database_url) == "p9_63_0084", label
            with engine.connect() as connection:
                assert (
                    connection.execute(
                        text(
                            "SELECT (SELECT count(*) FROM processing_state)"
                            " + (SELECT count(*) FROM identity_check_requests)"
                            " + (SELECT count(*) FROM identity_convergence_generations)"
                            " + (SELECT count(*) FROM identity_pair_verdicts)"
                        )
                    ).scalar_one()
                    == 1
                ), label
            with engine.begin() as connection:
                for table in (
                    "processing_state",
                    "identity_check_requests",
                    "identity_convergence_generations",
                    "identity_pair_verdicts",
                ):
                    connection.execute(text(f"DELETE FROM {table}"))
        command.downgrade(config=config, revision="p9_62_0083")
        assert _head_revision(database_url=database_url) == "p9_62_0083"
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d166_downgrade_sees_a_request_committed_during_its_lock_wait() -> None:
    """The guard fences request writers, then reads a fresh snapshot: a refresher
    whose request and slot were uncommitted when the downgrade started, and
    commit while it waits, refuse the downgrade instead of being dropped."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    # D182 (p9_80_0101) refuses every downgrade, so start below it.
    command.upgrade(config=config, revision="p9_75_0096")
    config.set_main_option("sqlalchemy.isolation_level", "REPEATABLE READ")
    config.set_main_option("migration_lock_timeout_seconds", "15")
    engine = create_engine(database_url)
    deployment_id, entity_id = uuid4(), uuid4()
    blocked_by_writer = text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE relation = 'public.identity_check_requests'::regclass
              AND mode = 'AccessExclusiveLock' AND NOT granted
              AND :writer_pid = ANY(pg_blocking_pids(pid))
        )
    """)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:d, 'd166-race', 'D166 race', 'mem://raw',"
                    " 'mem://artifacts', 'mem://corpusfs')"
                ),
                {"d": deployment_id},
            )
        # the index revision rolls back on its own first
        command.downgrade(config=config, revision="p9_63_0084")
        with ThreadPoolExecutor(max_workers=1) as executor:
            with engine.connect() as writer, engine.connect() as observer:
                writer_pid = writer.exec_driver_sql(
                    "SELECT pg_backend_pid()"
                ).scalar_one()
                # a refresher's commit transaction: request first, then the slot
                writer.execute(
                    text(
                        "INSERT INTO identity_check_requests (deployment_id,"
                        " entity_id) VALUES (:d, :e)"
                    ),
                    {"d": deployment_id, "e": entity_id},
                )
                writer.execute(
                    text(
                        "INSERT INTO processing_state (processing_id, deployment_id,"
                        " target_kind, target_id, stage, lane, component_version,"
                        " content_hash) VALUES (:p, :d, 'identity_convergence', :p,"
                        " 'converge_identities', NULL, 'v', 'v')"
                    ),
                    {"p": uuid4(), "d": deployment_id},
                )
                pending = executor.submit(
                    command.downgrade, config=config, revision="p9_62_0083"
                )
                deadline = monotonic() + 5
                while not observer.execute(
                    blocked_by_writer, {"writer_pid": writer_pid}
                ).scalar_one():
                    assert monotonic() < deadline, (
                        "downgrade did not wait for the writer"
                    )
                    sleep(0.01)
                writer.commit()
            with pytest.raises(RuntimeError, match="D166 downgrade refuses"):
                pending.result(timeout=10)
        assert _head_revision(database_url=database_url) == "p9_63_0084"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM identity_check_requests")
                ).scalar_one()
                == 1
            )
    finally:
        engine.dispose()
        reset_database(config=_alembic_config(database_url=database_url))
        command.upgrade(
            config=_alembic_config(database_url=database_url), revision="head"
        )


def _d166_seed(*, engine: Engine, slug: str) -> tuple[UUID, UUID, UUID]:
    """Insert a deployment and two entities (low, high); return their ids."""
    deployment_id = uuid4()
    low, high = sorted((uuid4(), uuid4()), key=lambda value: value.int)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                " artifacts_bucket, corpusfs_bucket) VALUES (:d, :slug, :slug,"
                " 'mem://raw', 'mem://artifacts', 'mem://corpusfs')"
            ),
            {"d": deployment_id, "slug": slug},
        )
        for entity_id in (low, high):
            connection.execute(
                text(
                    "INSERT INTO entities (entity_id, deployment_id,"
                    " canonical_name, normalized_name)"
                    " VALUES (:e, :d, 'Caroline', 'caroline')"
                ),
                {"e": entity_id, "d": deployment_id},
            )
    return deployment_id, low, high


def _d166_column(*, engine: Engine, table: str, column: str) -> RowMapping | None:
    """The column's not-null flag, default and comment, or None when absent."""
    with engine.connect() as connection:
        return (
            connection.execute(
                text("""
                SELECT a.attnotnull AS not_null,
                       pg_get_expr(d.adbin, d.adrelid) AS default_value,
                       col_description(a.attrelid, a.attnum) AS comment
                FROM pg_attribute a
                LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = CAST(:table AS regclass) AND a.attname = :column
                  AND NOT a.attisdropped
            """),
                {"table": f"public.{table}", "column": column},
            )
            .mappings()
            .one_or_none()
        )


def test_d166_outcome_log_and_seed_target_downgrade() -> None:
    """The outcome columns obey the outcome/guard check; a seed target may
    have ``seeded_at`` NULL; the downgrade deletes the generation rows,
    restores ``seeded_at NOT NULL`` and drops the outcome log."""
    from sqlalchemy.exc import IntegrityError

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    # D182 (p9_80_0101) refuses every downgrade, so start below it.
    command.upgrade(config=config, revision="p9_75_0096")
    engine = create_engine(database_url)
    verdict = (
        "INSERT INTO identity_pair_verdicts (deployment_id, entity_id_low,"
        " entity_id_high, low_profile_hash, high_profile_hash, model,"
        " served_model, question_version, state_fingerprint, state_hash, choice,"
        " p_same, p_different, p_insufficient, confidence, nominated_by, outcome,"
        " guard_kind, guard_bar, outcome_at) VALUES (:d, :low, :high, 'h', 'h',"
        " 'jev-1.14', 'typesafe/jev-1.14', 'q', 'f', 's', 'same', 0.97, 0.02,"
        " 0.01, 0.97, ARRAY['spelling'], :outcome, :kind, :bar, :at)"
    )
    try:
        deployment_id, low, high = _d166_seed(engine=engine, slug="d166-outcomes")
        values = {"d": deployment_id, "low": low, "high": high}
        now = datetime.now(tz=timezone.utc)
        for outcome, kind, bar, at in (
            ("guard_merged", "hub", None, now),  # a guarded merge needs its bar
            ("merged", "hub", None, now),  # a guard kind only on guard outcomes
            ("guard_refused", None, None, now),  # a refusal names its guard
            ("would_merge", "closure", None, now),  # guarded dry run needs a bar
            ("guard_refused", "hub", 1.5, now),  # the bar lies in (0, 1]
            ("no_action", None, None, None),  # a time exactly with an outcome
            ("vetoed", None, None, now),  # not an outcome
        ):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(
                    text(verdict),
                    {**values, "outcome": outcome, "kind": kind, "bar": bar, "at": at},
                )
        with engine.begin() as connection:
            connection.execute(
                text(verdict),
                {
                    **values,
                    "outcome": "guard_refused",
                    "kind": "hub",
                    "bar": None,
                    "at": now,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO identity_convergence_generations (deployment_id,"
                    " generation) VALUES (:d, 'target')"
                ),
                {"d": deployment_id},
            )
        command.downgrade(config=config, revision="p9_68_0089")
        assert _head_revision(database_url=database_url) == "p9_68_0089"
        seeded = _d166_column(
            engine=engine, table="identity_convergence_generations", column="seeded_at"
        )
        assert seeded is not None
        assert seeded["not_null"] is True
        assert seeded["comment"] == "When the seed of this generation completed."
        assert (
            _d166_column(
                engine=engine, table="identity_pair_verdicts", column="outcome"
            )
            is None
        )
        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM identity_convergence_generations),"
                    " (SELECT count(*) FROM identity_pair_verdicts)"
                )
            ).one() == (0, 1)
        command.upgrade(config=config, revision="head")
        seeded = _d166_column(
            engine=engine, table="identity_convergence_generations", column="seeded_at"
        )
        assert seeded is not None
        assert seeded["not_null"] is False
        backoffs = _d166_column(
            engine=engine, table="identity_check_requests", column="outage_backoffs"
        )
        assert backoffs is not None
        assert (backoffs["not_null"], backoffs["default_value"]) == (True, "0")
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_d166_outcome_indexes_build_online_resume_and_refuse_offline_sql() -> None:
    """Both partial indexes are built concurrently, an invalid leftover of an
    interrupted build is replaced, offline ``--sql`` is refused both ways and
    the downgrade drops them concurrently."""
    from sqlalchemy.exc import DBAPIError

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_71_0092")
    with pytest.raises(
        RuntimeError,
        match="D166 identity indexes require an online migration.*offline --sql mode",
    ):
        command.upgrade(config=config, revision="p9_71_0092:p9_72_0093", sql=True)
    engine = create_engine(database_url)
    definitions = text(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"
        " AND indexname IN ('ix_identity_pair_verdicts_guard_refused',"
        " 'ix_merge_events_reversed_by')"
    )
    validity = text(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"
    )
    try:
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as builder:
            with engine.begin() as writer:
                writer.exec_driver_sql(
                    "LOCK TABLE public.merge_events IN ROW EXCLUSIVE MODE"
                )
                builder.exec_driver_sql("SET lock_timeout = '100ms'")
                with pytest.raises(DBAPIError) as blocked:
                    builder.exec_driver_sql(
                        "CREATE INDEX CONCURRENTLY ix_merge_events_reversed_by"
                        " ON public.merge_events (reversed_by)"
                        " WHERE reversed_by IS NOT NULL"
                    )
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with engine.connect() as connection:
            assert (
                connection.execute(
                    validity, {"name": "public.ix_merge_events_reversed_by"}
                ).scalar_one()
                is False
            )
        # D182 (p9_80_0101) rebuilds the guard index without the deployment
        # column and refuses every downgrade: check the D166 build below it.
        command.upgrade(config=config, revision="p9_75_0096")
        with engine.connect() as connection:
            assert {
                str(name): str(definition)
                for name, definition in connection.execute(definitions)
            } == {
                "ix_identity_pair_verdicts_guard_refused": (
                    "CREATE INDEX ix_identity_pair_verdicts_guard_refused"
                    " ON public.identity_pair_verdicts USING btree"
                    " (deployment_id, entity_id_low, entity_id_high)"
                    " WHERE (outcome = 'guard_refused'::text)"
                ),
                "ix_merge_events_reversed_by": (
                    "CREATE INDEX ix_merge_events_reversed_by ON public.merge_events"
                    " USING btree (reversed_by) WHERE (reversed_by IS NOT NULL)"
                ),
            }
            for name in (
                "ix_identity_pair_verdicts_guard_refused",
                "ix_merge_events_reversed_by",
            ):
                assert (
                    connection.execute(
                        validity, {"name": f"public.{name}"}
                    ).scalar_one()
                    is True
                )
        command.upgrade(config=config, revision="p9_75_0096")  # a rerun is a no-op
        with pytest.raises(
            RuntimeError,
            match="D166 identity indexes require an online migration.*offline --sql",
        ):
            command.downgrade(config=config, revision="p9_72_0093:p9_71_0092", sql=True)
        command.downgrade(config=config, revision="p9_71_0092")
        with engine.connect() as connection:
            assert connection.execute(definitions).all() == []
        command.upgrade(config=config, revision="head")
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d166_merge_list_index_builds_online_resumes_and_refuses_offline_sql() -> None:
    """``ix_merge_events_recent`` is built concurrently, an invalid leftover is
    replaced, offline ``--sql`` is refused both ways and the downgrade drops it."""
    from sqlalchemy.exc import DBAPIError

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_72_0093")
    with pytest.raises(
        RuntimeError,
        match="D166 merge list index requires an online migration.*offline --sql",
    ):
        command.upgrade(config=config, revision="p9_72_0093:p9_73_0094", sql=True)
    engine = create_engine(database_url)
    definition = text(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public'"
        " AND indexname = 'ix_merge_events_recent'"
    )
    validity = text(
        "SELECT indisvalid FROM pg_index"
        " WHERE indexrelid = to_regclass('public.ix_merge_events_recent')"
    )
    try:
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as builder:
            with engine.begin() as writer:
                writer.exec_driver_sql(
                    "LOCK TABLE public.merge_events IN ROW EXCLUSIVE MODE"
                )
                builder.exec_driver_sql("SET lock_timeout = '100ms'")
                with pytest.raises(DBAPIError) as blocked:
                    builder.exec_driver_sql(
                        "CREATE INDEX CONCURRENTLY ix_merge_events_recent"
                        " ON public.merge_events"
                        " (deployment_id, decided_at DESC, merge_id DESC)"
                    )
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with engine.connect() as connection:
            assert connection.execute(validity).scalar_one() is False
        # D182 (p9_80_0101) rebuilds the index without the deployment column
        # and refuses every downgrade: check the D166 build below it.
        command.upgrade(config=config, revision="p9_75_0096")
        with engine.connect() as connection:
            assert connection.execute(definition).scalar_one() == (
                "CREATE INDEX ix_merge_events_recent ON public.merge_events"
                " USING btree (deployment_id, decided_at DESC, merge_id DESC)"
            )
            assert connection.execute(validity).scalar_one() is True
        command.upgrade(config=config, revision="p9_75_0096")  # a rerun is a no-op
        with pytest.raises(
            RuntimeError,
            match="D166 merge list index requires an online migration.*offline --sql",
        ):
            command.downgrade(config=config, revision="p9_73_0094:p9_72_0093", sql=True)
        command.downgrade(config=config, revision="p9_72_0093")
        with engine.connect() as connection:
            assert connection.execute(definition).all() == []
        command.upgrade(config=config, revision="head")
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


def test_d180_review_support_index_builds_online_and_serves_the_probes() -> None:
    """``ix_review_support_open`` is built concurrently, an invalid leftover is
    replaced, offline ``--sql`` is refused both ways, the downgrade drops it, and
    the fact view's support probe and the HTTP support flags both use it."""
    from sqlalchemy.exc import DBAPIError

    from rememberstack.surfaces.query_engine import _OPEN_SUPPORT_FLAGS

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_75_0096")
    with pytest.raises(
        RuntimeError,
        match="D180 review support index requires an online migration.*offline --sql",
    ):
        command.upgrade(config=config, revision="p9_75_0096:p9_76_0097", sql=True)
    engine = create_engine(database_url)
    definition = text(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public'"
        " AND indexname = 'ix_review_support_open'"
    )
    validity = text(
        "SELECT indisvalid FROM pg_index"
        " WHERE indexrelid = to_regclass('public.ix_review_support_open')"
    )
    try:
        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as builder:
            with engine.begin() as writer:
                writer.exec_driver_sql(
                    "LOCK TABLE public.review_queue IN ROW EXCLUSIVE MODE"
                )
                builder.exec_driver_sql("SET lock_timeout = '100ms'")
                with pytest.raises(DBAPIError) as blocked:
                    builder.exec_driver_sql(
                        "CREATE INDEX CONCURRENTLY ix_review_support_open"
                        " ON public.review_queue"
                        " ((candidate ->> 'fact_id'), (candidate ->> 'fact_kind'))"
                        " WHERE item_kind = 'support_withdrawn'"
                        " AND status IN ('pending', 'deferred')"
                    )
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with engine.connect() as connection:
            assert connection.execute(validity).scalar_one() is False
        command.upgrade(config=config, revision="p9_76_0097")
        with engine.connect() as connection:
            assert (
                "ix_review_support_open" in connection.execute(definition).scalar_one()
            )
            assert connection.execute(validity).scalar_one() is True
        command.upgrade(config=config, revision="p9_76_0097")  # a rerun is a no-op
        with pytest.raises(
            RuntimeError,
            match="D180 review support index requires an online migration.*offline --sql",
        ):
            command.downgrade(config=config, revision="p9_76_0097:p9_75_0096", sql=True)
        # The downgrade drops only its own index, never another object that
        # took the name, and tolerates the index being gone already.
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX public.ix_review_support_open")
            connection.exec_driver_sql(
                "CREATE INDEX ix_review_support_open ON public.review_queue (status)"
            )
        with pytest.raises(RuntimeError, match="belongs to a different object"):
            command.downgrade(config=config, revision="p9_75_0096")
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX public.ix_review_support_open")
        command.downgrade(config=config, revision="p9_75_0096")
        command.upgrade(config=config, revision="p9_76_0097")
        command.downgrade(config=config, revision="p9_75_0096")
        with engine.connect() as connection:
            assert connection.execute(definition).all() == []
        # The probes run at head, whose views and engine SQL D182 rewrote.
        command.upgrade(config=config, revision="head")
        with engine.begin() as connection:
            # Make every alternative unattractive, so the plan shows whether
            # the index is eligible for each probe at all.
            connection.exec_driver_sql("SET LOCAL enable_seqscan = off")
            connection.exec_driver_sql("SET LOCAL enable_bitmapscan = off")
            view_plan = "\n".join(
                connection.exec_driver_sql(
                    "EXPLAIN (COSTS OFF) SELECT support_state_current"
                    " FROM public.v_memory_fact_source_qualified"
                    " WHERE fact_kind = 'observation'"
                    " AND fact_id = '00000000-0000-0000-0000-000000000001'"
                ).scalars()
            )
            flags_plan = "\n".join(
                connection.execute(
                    text("EXPLAIN (COSTS OFF) " + str(_OPEN_SUPPORT_FLAGS)),
                    {
                        "fact_kind": "relation",
                        "fact_ids": ["00000000-0000-0000-0000-000000000001"],
                    },
                ).scalars()
            )
        # Both probes imply the partial predicate. On this empty table the
        # view's EXISTS is hashed once per statement, so only the batch probe
        # shows the fact keys as an index condition.
        assert "ix_review_support_open" in view_plan, view_plan
        assert "ix_review_support_open" in flags_plan, flags_plan
        assert any(
            "Index Cond" in line and "fact_id" in line
            for line in flags_plan.splitlines()
        ), flags_plan
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"


# --- D166 slice 2: transactional revisions (§8.4 schema and migration) --------

_D166_SLICE2_REVISIONS = (
    # revision, its down revision, the module, the hot tables it alters
    (
        "p9_69_0090",
        "p9_68_0089",
        "p9_69_0090_identity_verdict_outcomes.py",
        ("identity_pair_verdicts", "identity_convergence_generations"),
    ),
    (
        "p9_70_0091",
        "p9_69_0090",
        "p9_70_0091_identity_outage_backoffs.py",
        ("identity_check_requests",),
    ),
    (
        "p9_71_0092",
        "p9_70_0091",
        "p9_71_0092_identity_review_comments.py",
        (
            "resolution_exclusions",
            "merge_events",
            "resolution_decisions",
            "resolver_versions",
            "review_queue",
        ),
    ),
)

_D166_OUTAGE_COMMENT = (
    "D166 §4.3: uncounted outage exponent, reset on success, a counted failure"
    " or a re-request"
)


def _revision_comments(*, module: str) -> dict[str, str | None]:
    """The ``COMMENT ON`` targets a revision sets, with the texts it sets."""
    import importlib.util

    if module.startswith("p9_70_0091"):
        return {"COLUMN identity_check_requests.outage_backoffs": _D166_OUTAGE_COMMENT}
    spec = importlib.util.spec_from_file_location(
        f"_d166_{module[:-3]}", _VERSIONS / module
    )
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return {target: texts[0] for target, texts in loaded._COMMENTS.items()}


def _comment(*, engine: Engine, target: str) -> str | None:
    """The current text of one ``TABLE t`` or ``COLUMN t.c`` comment."""
    kind, _, name = target.partition(" ")
    with engine.connect() as connection:
        if kind == "TABLE":
            return connection.execute(
                text("SELECT obj_description(CAST(:t AS regclass), 'pg_class')"),
                {"t": f"public.{name}"},
            ).scalar_one()
        table, _, column = name.partition(".")
        return connection.execute(
            text(
                "SELECT col_description(a.attrelid, a.attnum) FROM pg_attribute a"
                " WHERE a.attrelid = CAST(:t AS regclass) AND a.attname = :c"
                " AND NOT a.attisdropped"
            ),
            {"t": f"public.{table}", "c": column},
        ).scalar()


def _relfilenodes(*, engine: Engine, tables: tuple[str, ...]) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            table: int(
                connection.execute(
                    text(
                        "SELECT relfilenode FROM pg_class"
                        " WHERE oid = CAST(:t AS regclass)"
                    ),
                    {"t": f"public.{table}"},
                ).scalar_one()
            )
            for table in tables
        }


def _seed_identity_rows(*, engine: Engine, slug: str) -> tuple[UUID, UUID, UUID]:
    """A deployment, two entities and one row in every hot identity table."""
    deployment_id, low, high = _d166_seed(engine=engine, slug=slug)
    values = {"d": deployment_id, "low": low, "high": high}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO identity_pair_verdicts (deployment_id, entity_id_low,"
                " entity_id_high, low_profile_hash, high_profile_hash, model,"
                " served_model, question_version, state_fingerprint, state_hash,"
                " choice, p_same, p_different, p_insufficient, confidence,"
                " nominated_by) VALUES (:d, :low, :high, 'h', 'h', 'jev-1.14',"
                " 'typesafe/jev-1.14', 'q', 'f', 's', 'different', 0.05, 0.9,"
                " 0.05, 0.9, ARRAY['spelling'])"
            ),
            values,
        )
        connection.execute(
            text(
                "INSERT INTO identity_check_requests (deployment_id, entity_id)"
                " VALUES (:d, :low)"
            ),
            values,
        )
        connection.execute(
            text(
                "INSERT INTO resolution_exclusions (deployment_id, entity_id_low,"
                " entity_id_high, reason, created_by, basis, is_effective)"
                " VALUES (:d, :low, :high, 'test', 'auto', 'pair_different', true)"
            ),
            values,
        )
        connection.execute(
            text(
                "INSERT INTO merge_events (merge_id, deployment_id, survivor_id,"
                " absorbed_id, pre_merge_membership_snapshot, decided_by)"
                " VALUES (:m, :d, :low, :high, '{}'::jsonb, 'auto')"
            ),
            {**values, "m": uuid4()},
        )
        connection.execute(
            text(
                "INSERT INTO identity_convergence_generations (deployment_id,"
                " generation, seeded_at) VALUES (:d, 'g', now())"
            ),
            values,
        )
    return deployment_id, low, high


def test_d166_slice2_revisions_rewrite_nothing_and_set_their_comments() -> None:
    """§8.4, §15 item 16: each slice-2 transactional revision leaves the
    relfilenode of every table it alters unchanged (no rewrite), adds the
    verdict checks ``NOT VALID``, sets exactly its comment texts, and its
    downgrade restores the previous ones."""
    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_68_0089")
    engine = create_engine(database_url)
    try:
        _seed_identity_rows(engine=engine, slug="d166-rewrite")
        previous: dict[str, dict[str, str | None]] = {}
        for revision, _, module, tables in _D166_SLICE2_REVISIONS:
            expected = _revision_comments(module=module)
            previous[revision] = {
                target: _comment(engine=engine, target=target) for target in expected
            }
            nodes = _relfilenodes(engine=engine, tables=tables)
            command.upgrade(config=config, revision=revision)
            assert _relfilenodes(engine=engine, tables=tables) == nodes, revision
            assert {
                target: _comment(engine=engine, target=target) for target in expected
            } == expected, revision
        with engine.connect() as connection:
            checks = {
                str(name): bool(validated)
                for name, validated in connection.execute(
                    text(
                        "SELECT conname, convalidated FROM pg_constraint"
                        " WHERE conrelid = 'public.identity_pair_verdicts'::regclass"
                        " AND conname IN ('identity_pair_verdicts_outcome_check',"
                        " 'identity_pair_verdicts_guard_kind_check',"
                        " 'ck_identity_pair_verdicts_outcome_guard')"
                    )
                )
            }
        assert checks == {
            "identity_pair_verdicts_outcome_check": False,
            "identity_pair_verdicts_guard_kind_check": False,
            "ck_identity_pair_verdicts_outcome_guard": False,
        }
        for revision, down, module, _ in reversed(_D166_SLICE2_REVISIONS):
            command.downgrade(config=config, revision=down)
            assert {
                target: _comment(engine=engine, target=target)
                for target in _revision_comments(module=module)
            } == previous[revision], revision
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")
    assert _head_revision(database_url=database_url) == "p9_86_0107"


@pytest.mark.parametrize(
    ("revision", "down", "waits_on"),
    [
        ("p9_69_0090", "p9_68_0089", "identity_pair_verdicts"),
        ("p9_70_0091", "p9_69_0090", "identity_check_requests"),
        ("p9_71_0092", "p9_70_0091", None),
    ],
)
def test_d166_slice2_revisions_retry_behind_a_merge_without_deadlock(
    revision: str, down: str, waits_on: str | None
) -> None:
    """§8.4, D161: a transaction holding row locks on every hot identity
    table, as a merge transaction does, delays a revision that alters one of
    them: under a low ``lock_timeout`` the revision fails with ``55P03`` and
    the env retries it; while it waits it holds no other hot-table lock, so
    the holder keeps writing all of them with no ``40P01``, and the retry
    succeeds once the holder commits. The comment-only revision takes
    ``SHARE UPDATE EXCLUSIVE``, which no row lock conflicts with: it never
    waits for the holder."""
    database_url = _database_url()
    # no ini file: its logging configuration would drop the retry observer
    config = Config()
    config.set_main_option("script_location", str(_VERSIONS.parent))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision=down)
    config.set_main_option("migration_lock_timeout_seconds", "1")
    engine = create_engine(database_url)
    retried = Event()
    resume = Event()
    messages: list[str] = []

    class ObserveRetry(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            messages.append(record.getMessage())
            if "SQLSTATE 55P03" in record.getMessage() and not retried.is_set():
                retried.set()
                assert resume.wait(timeout=30)

    notice = ObserveRetry()
    logger = logging.getLogger("alembic.runtime.migration")
    logger.addHandler(notice)
    waiting = text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE relation = CAST(:table AS regclass)
              AND mode = 'AccessExclusiveLock' AND NOT granted
              AND :holder = ANY(pg_blocking_pids(pid))
        )
    """)
    try:
        deployment_id, low, high = _seed_identity_rows(
            engine=engine, slug=f"d166-lock-{revision.replace('_', '-')}"
        )
        values = {"d": deployment_id, "low": low, "high": high}
        with (
            ThreadPoolExecutor(max_workers=1) as executor,
            engine.connect() as holder,
            engine.connect() as observer,
        ):
            holder_pid = holder.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            # a merge transaction's row locks: entities ascending, then the
            # verdict row, the requests, merge events and exclusions
            for statement in (
                "SELECT entity_id FROM entities WHERE deployment_id = :d"
                " AND entity_id IN (:low, :high) ORDER BY entity_id"
                " FOR NO KEY UPDATE",
                "SELECT 1 FROM identity_pair_verdicts WHERE deployment_id = :d"
                " FOR UPDATE",
                "SELECT 1 FROM identity_check_requests WHERE deployment_id = :d"
                " FOR UPDATE",
                "SELECT 1 FROM merge_events WHERE deployment_id = :d FOR UPDATE",
                "SELECT 1 FROM resolution_exclusions WHERE deployment_id = :d"
                " FOR UPDATE",
            ):
                holder.execute(text(statement), values)
            pending = executor.submit(command.upgrade, config=config, revision=revision)
            if waits_on is None:
                pending.result(timeout=30)  # finished beside the open holder
            else:
                deadline = monotonic() + 10
                while not observer.execute(
                    waiting, {"table": f"public.{waits_on}", "holder": holder_pid}
                ).scalar_one():
                    assert not pending.done(), pending.exception()
                    assert monotonic() < deadline, "the revision never waited"
                    sleep(0.01)
            # the holder keeps writing every hot identity table, as a merge
            # does, while the revision waits (or after it finished)
            for statement in (
                "UPDATE entities SET mention_count = mention_count + 1"
                " WHERE deployment_id = :d AND entity_id IN (:low, :high)",
                "UPDATE identity_pair_verdicts SET p_same = p_same"
                " WHERE deployment_id = :d",
                "UPDATE identity_check_requests SET retry_after = now()"
                " WHERE deployment_id = :d",
                "INSERT INTO merge_events (merge_id, deployment_id, survivor_id,"
                " absorbed_id, pre_merge_membership_snapshot, decided_by)"
                " VALUES (gen_random_uuid(), :d, :high, :low, '{}'::jsonb, 'human')",
                "UPDATE resolution_exclusions SET reason = 'explicit:keep_apart',"
                " created_by = 'human', basis = 'human' WHERE deployment_id = :d",
            ):
                holder.execute(text(statement), values)
            if waits_on is not None:
                assert retried.wait(timeout=30), "the revision never timed out"
                assert not pending.done()
            holder.commit()
            resume.set()
            pending.result(timeout=60)
        assert _head_revision(database_url=database_url) == revision
        retries = [message for message in messages if "SQLSTATE 55P03" in message]
        assert bool(retries) is (waits_on is not None)
        assert not any("40P01" in message for message in messages)
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM merge_events WHERE deployment_id = :d"),
                    values,
                ).scalar_one()
                == 2
            )
    finally:
        resume.set()
        logger.removeHandler(notice)
        engine.dispose()
        reset_database(config=_alembic_config(database_url=database_url))
        command.upgrade(
            config=_alembic_config(database_url=database_url), revision="head"
        )


@pytest.mark.parametrize(
    ("start", "target"), [("p9_68_0089", "p9_69_0090"), ("p9_69_0090", "p9_68_0089")]
)
def test_p9_69_0090_takes_the_generations_table_before_the_verdicts(
    start: str, target: str
) -> None:
    """§8.4, §12: both directions of ``p9_69_0090`` lock the generations table
    before the verdicts table, the order inspect reads them in. A reader that
    read the generations table delays the revision, which then holds no
    verdicts lock, so the reader reads the verdicts and commits with no
    ``40P01``, and the revision completes."""
    database_url = _database_url()
    config = Config()
    config.set_main_option("script_location", str(_VERSIONS.parent))
    config.set_main_option("sqlalchemy.url", database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision=start)
    config.set_main_option("migration_lock_timeout_seconds", "30")
    engine = create_engine(database_url)
    waiting = text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE relation = CAST('public.identity_convergence_generations' AS regclass)
              AND mode = 'AccessExclusiveLock' AND NOT granted
              AND :reader = ANY(pg_blocking_pids(pid))
        )
    """)
    migrate = command.upgrade if target > start else command.downgrade
    try:
        with (
            ThreadPoolExecutor(max_workers=1) as executor,
            engine.connect() as reader,
            engine.connect() as observer,
        ):
            reader_pid = reader.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            reader.exec_driver_sql("SET lock_timeout = '10s'")
            # inspect's order: the requests, the generations, then the verdicts
            reader.execute(text("SELECT count(*) FROM identity_check_requests"))
            reader.execute(
                text("SELECT count(*) FROM identity_convergence_generations")
            )
            pending = executor.submit(migrate, config=config, revision=target)
            deadline = monotonic() + 10
            while not observer.execute(waiting, {"reader": reader_pid}).scalar_one():
                assert not pending.done(), pending.exception()
                assert monotonic() < deadline, "the revision never waited"
                sleep(0.01)
            reader.execute(text("SELECT count(*) FROM identity_pair_verdicts"))
            reader.commit()
            pending.result(timeout=60)
        assert _head_revision(database_url=database_url) == target
    finally:
        engine.dispose()
        reset_database(config=_alembic_config(database_url=database_url))
        command.upgrade(
            config=_alembic_config(database_url=database_url), revision="head"
        )


def test_d166_a_previous_release_worker_keeps_working_on_the_d166_schema() -> None:
    """§8.4, §15 item 16 (D160 expand-only): after upgrading through the last
    D166 revision, the statements slice 1 issued still succeed: its verdict
    upsert without the outcome columns (insert and fenced update), its request
    upsert, its ``pair_different`` link upsert and its merge-event insert.

    D182 (p9_80_0101) ends this compatibility on purpose: its rows and keys no
    longer carry the deployment these statements name, so the proof stops at
    the revision before it."""
    import json

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_75_0096")
    engine = create_engine(database_url)
    # slice 1's verdict write (p9_63_0084 columns only), as its apply
    # statement's ``written`` step issued it
    slice1_verdict_upsert = text("""
        INSERT INTO identity_pair_verdicts (
          deployment_id, entity_id_low, entity_id_high, low_profile_hash,
          high_profile_hash, model, served_model, question_version,
          state_fingerprint, state_hash, choice, p_same, p_different,
          p_insufficient, confidence, orders_asked, nominated_by, decided_at
        )
        SELECT :d, :low, :high, 'h-low', 'h-high', 'jev-latest', 'typesafe/jev',
               'identity-pair-2026.10', 'f', :state, :choice, 0.05, 0.9, 0.05,
               0.9, 1, string_to_array('spelling,vector', ','), now()
        ON CONFLICT (deployment_id, entity_id_low, entity_id_high) DO UPDATE SET
          low_profile_hash = EXCLUDED.low_profile_hash,
          high_profile_hash = EXCLUDED.high_profile_hash,
          model = EXCLUDED.model,
          served_model = EXCLUDED.served_model,
          question_version = EXCLUDED.question_version,
          state_fingerprint = EXCLUDED.state_fingerprint,
          state_hash = EXCLUDED.state_hash,
          choice = EXCLUDED.choice,
          p_same = EXCLUDED.p_same,
          p_different = EXCLUDED.p_different,
          p_insufficient = EXCLUDED.p_insufficient,
          confidence = EXCLUDED.confidence,
          orders_asked = EXCLUDED.orders_asked,
          nominated_by = EXCLUDED.nominated_by,
          decided_at = EXCLUDED.decided_at
        WHERE identity_pair_verdicts.decided_at = CAST(:observed AS timestamptz)
        RETURNING decided_at
    """)
    slice1_request_upsert = text("""
        INSERT INTO identity_check_requests (deployment_id, entity_id)
        SELECT :d, ids.entity_id
        FROM unnest(CAST(:entity_ids AS uuid[])) AS ids(entity_id)
        ORDER BY ids.entity_id
        ON CONFLICT (deployment_id, entity_id) DO UPDATE
          SET request_seq = nextval('identity_check_request_seq'),
              failed_attempts = 0, last_error_code = NULL,
              retry_after = now(), parked_at = NULL
    """)
    slice1_link_upsert = text("""
        INSERT INTO resolution_exclusions (
          deployment_id, entity_id_low, entity_id_high, reason, created_by,
          basis, is_effective
        )
        SELECT :d, :low, :high, 'pair_different', 'auto', 'pair_different', true
        ON CONFLICT (deployment_id, entity_id_low, entity_id_high) DO UPDATE SET
          reason = EXCLUDED.reason,
          created_by = EXCLUDED.created_by,
          basis = EXCLUDED.basis,
          is_effective = true,
          source_decision_id = NULL,
          source_resolver_version = NULL,
          retired_at = NULL,
          retired_by_decision_id = NULL
        WHERE resolution_exclusions.basis <> 'human'
    """)
    slice1_merge_event = text("""
        INSERT INTO merge_events (
            merge_id, deployment_id, survivor_id, absorbed_id, trigger_lemmas,
            evidence, blast_radius, pre_merge_membership_snapshot, decided_by
        ) VALUES (
            :merge_id, :d, :survivor_id, :absorbed_id, :trigger_lemmas,
            CAST(:evidence AS jsonb), :blast_radius, CAST(:snapshot AS jsonb),
            :decided_by
        )
    """)
    try:
        deployment_id, low, high = _d166_seed(engine=engine, slug="d166-previous")
        values = {"d": deployment_id, "low": low, "high": high}
        with engine.begin() as connection:
            inserted = connection.execute(
                slice1_verdict_upsert,
                {**values, "state": "s1", "choice": "different", "observed": None},
            ).scalar_one()
            # this release recorded an outcome on the row meanwhile
            connection.execute(
                text(
                    "UPDATE identity_pair_verdicts SET outcome = 'pair_different',"
                    " outcome_at = now() WHERE deployment_id = :d"
                ),
                values,
            )
        with engine.begin() as connection:
            updated = connection.execute(
                slice1_verdict_upsert,
                {**values, "state": "s2", "choice": "same", "observed": inserted},
            ).scalar_one_or_none()
            assert updated is not None  # the fenced update matched the row
            connection.execute(
                slice1_request_upsert, {**values, "entity_ids": [low, high]}
            )
            connection.execute(
                text(
                    "UPDATE identity_check_requests SET outage_backoffs = 2"
                    " WHERE deployment_id = :d"
                ),
                values,
            )
            connection.execute(
                slice1_request_upsert, {**values, "entity_ids": [low, high]}
            )
            connection.execute(slice1_link_upsert, values)
            connection.execute(
                slice1_merge_event,
                {
                    **values,
                    "merge_id": uuid4(),
                    "survivor_id": low,
                    "absorbed_id": high,
                    "trigger_lemmas": [],
                    "evidence": json.dumps({"basis": "identity_pair_verdict"}),
                    "blast_radius": 1,
                    "snapshot": json.dumps({"mentions_by_entity": {}}),
                    "decided_by": "auto",
                },
            )
        with engine.connect() as connection:
            verdict = (
                connection.execute(
                    text(
                        "SELECT state_hash, choice, outcome FROM identity_pair_verdicts"
                        " WHERE deployment_id = :d"
                    ),
                    values,
                )
                .mappings()
                .one()
            )
            # the previous release does not know the outcome columns: its
            # replacement keeps the predecessor's outcome (§6), which this
            # release corrects or re-asks
            assert dict(verdict) == {
                "state_hash": "s2",
                "choice": "same",
                "outcome": "pair_different",
            }
            backoffs = connection.execute(
                text(
                    "SELECT array_agg(outage_backoffs ORDER BY entity_id)"
                    " FROM identity_check_requests WHERE deployment_id = :d"
                ),
                values,
            ).scalar_one()
            assert backoffs == [2, 2]  # a previous-release upsert does not reset it
            assert connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM resolution_exclusions"
                    "        WHERE deployment_id = :d AND basis = 'pair_different'),"
                    " (SELECT count(*) FROM merge_events WHERE deployment_id = :d"
                    "        AND reversed_by IS NULL)"
                ),
                values,
            ).one() == (1, 1)
    finally:
        engine.dispose()
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


# --- D167: the document-t0-v2 binding contract (p9_74_0095) -----------------


def test_d167_contract_column_shared_upsert_and_explicit_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Existing rows read as v1; the trigger and the shared upsert apply the
    §3.1.2 derivation; ``ix_resdec_explicit`` is valid on every partition, also
    after an interrupted first build; offline ``--sql`` is refused; the
    downgrade restores the v1 trigger.

    D182 (p9_80_0101) later drops the deployment argument and key column and
    refuses every downgrade, so the D167 proofs run at ``p9_75_0096``; the
    final upgrade takes the populated store through D182 to head."""
    from sqlalchemy.exc import DBAPIError

    database_url = _database_url()
    config = _alembic_config(database_url=database_url)
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_73_0094")
    with pytest.raises(RuntimeError, match="offline --sql mode"):
        command.upgrade(config=config, revision="p9_73_0094:p9_74_0095", sql=True)
    engine = create_engine(database_url)
    deployment, doc = uuid4(), uuid4()
    entities = [uuid4() for _ in range(3)]
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deployments (deployment_id, slug, name, raw_bucket,"
                    " artifacts_bucket, corpusfs_bucket) VALUES"
                    " (:d, 'd167', 'D167', 'mem://r', 'mem://a', 'mem://c')"
                ),
                {"d": deployment},
            )
            connection.execute(
                text(
                    "INSERT INTO documents (doc_id, deployment_id, source_kind,"
                    " source_ref) VALUES (:doc, :d, 'test', 'd167')"
                ),
                {"doc": doc, "d": deployment},
            )
            for entity in entities:
                connection.execute(
                    text(
                        "INSERT INTO entities (entity_id, deployment_id,"
                        " canonical_name, normalized_name)"
                        " VALUES (:e, :d, 'Jan', 'jan')"
                    ),
                    {"e": entity, "d": deployment},
                )
            connection.execute(
                text(
                    "INSERT INTO document_entity_bindings (deployment_id, doc_id,"
                    " canonical_lemma, entity_id) VALUES (:d, :doc, 'jan', :e)"
                ),
                {"d": deployment, "doc": doc, "e": entities[0]},
            )
        # A real first run interrupted inside the concurrent leaf builds: a
        # writer holds the newest partition, so its build waits and times out.
        with engine.connect() as connection:
            leaf_name = connection.execute(
                text(
                    "SELECT inhrelid::regclass::text FROM pg_inherits"
                    " WHERE inhparent = 'public.resolution_decisions'::regclass"
                    " ORDER BY inhrelid DESC LIMIT 1"
                )
            ).scalar_one()
        with engine.begin() as writer:
            writer.exec_driver_sql(f"LOCK TABLE {leaf_name} IN ROW EXCLUSIVE MODE")
            monkeypatch.setenv("PGOPTIONS", "-c lock_timeout=200ms")
            with pytest.raises(DBAPIError):
                command.upgrade(config=config, revision="p9_75_0096")
            monkeypatch.delenv("PGOPTIONS")
        assert _head_revision(database_url=database_url) == "p9_73_0094"
        with engine.connect() as connection:
            # nothing but the index build ran, and it stopped part-way
            assert not connection.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.columns"
                    " WHERE table_name = 'document_entity_bindings'"
                    " AND column_name = 'recorded_contract')"
                )
            ).scalar_one()
            assert connection.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_index i"
                    " JOIN pg_class c ON c.oid = i.indexrelid"
                    " WHERE c.relname LIKE 'ix_resdec_explicit_%' AND NOT i.indisvalid)"
                )
            ).scalar_one()
        command.upgrade(config=config, revision="p9_75_0096")  # resumes the build
        command.upgrade(config=config, revision="p9_75_0096")  # a rerun is a no-op
        upsert = text(
            "SELECT upsert_document_entity_binding(:d, :doc, 'jan', :e, :contract,"
            " CAST(:anchor AS uuid), CAST(:at AS timestamptz))"
        )
        row = text(
            "SELECT recorded_contract, anchor_decision_id FROM document_entity_bindings"
            " WHERE entity_id = :e"
        )
        now = datetime.now(timezone.utc)
        v1_anchor, v2_anchor = uuid4(), uuid4()

        def apply(
            entity: UUID, contract: str, anchor: UUID | None, at: datetime | None = None
        ) -> tuple[str, UUID]:
            with engine.begin() as connection:
                connection.execute(
                    upsert,
                    {
                        "d": deployment,
                        "doc": doc,
                        "e": entity,
                        "contract": contract,
                        "anchor": anchor,
                        "at": (at or now) if anchor else None,
                    },
                )
                result = connection.execute(row, {"e": entity}).one()
            return str(result[0]), result[1]

        assert apply(entities[0], "document-t0-v1", v1_anchor) == (
            "document-t0-v1",
            v1_anchor,
        )
        # a rise from v1 clears the v1 anchor; a v2 anchor replaces any anchor
        assert apply(entities[0], "explicit", None) == ("explicit", None)
        assert apply(entities[0], "document-t0-v2", v2_anchor) == (
            "explicit",
            v2_anchor,
        )
        # an explicit write keeps a v2 anchor; a v1 anchor never touches it
        assert apply(entities[0], "explicit", None) == ("explicit", v2_anchor)
        assert apply(entities[0], "document-t0-v1", v1_anchor) == (
            "explicit",
            v2_anchor,
        )
        assert apply(entities[1], "document-t0-v2", v2_anchor) == (
            "document-t0-v2",
            v2_anchor,
        )
        # an older v2 anchor committing later never displaces a newer one
        older = uuid4()
        assert apply(
            entities[1], "document-t0-v2", older, now - timedelta(seconds=1)
        ) == ("document-t0-v2", v2_anchor)
        with pytest.raises(Exception, match="unknown document binding contract"):
            apply(entities[2], "document-t0-v3", None)

        with engine.connect() as connection:
            leaves, valid_leaves, parent_valid = connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM pg_inherits"
                    "        WHERE inhparent = 'public.resolution_decisions'::regclass),"
                    " (SELECT count(*) FROM pg_inherits attached"
                    "  JOIN pg_index leaf ON leaf.indexrelid = attached.inhrelid"
                    "  WHERE attached.inhparent = 'public.ix_resdec_explicit'::regclass"
                    "    AND leaf.indisvalid),"
                    " (SELECT indisvalid FROM pg_index"
                    "  WHERE indexrelid = 'public.ix_resdec_explicit'::regclass)"
                )
            ).one()
            definition = connection.execute(
                text("SELECT pg_get_indexdef('public.ix_resdec_explicit'::regclass)")
            ).scalar_one()
        assert leaves > 0 and valid_leaves == leaves and parent_valid is True
        assert definition == (
            "CREATE INDEX ix_resdec_explicit ON ONLY public.resolution_decisions"
            " USING btree (deployment_id, decided_at, decision_id)"
            " WHERE (decided_by = 'human'::decision_actor)"
        )

        with pytest.raises(RuntimeError, match="online downgrade"):
            command.downgrade(config=config, revision="p9_74_0095:p9_73_0094", sql=True)
        command.downgrade(config=config, revision="p9_73_0094")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT count(*) FROM information_schema.columns"
                        " WHERE table_name = 'document_entity_bindings'"
                        " AND column_name = 'recorded_contract'"
                    )
                ).scalar_one()
                == 0
            )
            assert (
                connection.execute(
                    text("SELECT to_regclass('public.ix_resdec_explicit')")
                ).scalar_one()
                is None
            )
            assert (
                "document-t0-v1"
                in connection.execute(
                    text(
                        "SELECT prosrc FROM pg_proc"
                        " WHERE proname = 'maintain_document_entity_binding'"
                    )
                ).scalar_one()
            )
        command.upgrade(config=config, revision="head")
    finally:
        engine.dispose()
    assert _head_revision(database_url=database_url) == "p9_86_0107"
