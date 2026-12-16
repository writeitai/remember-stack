"""D155 real-PostgreSQL selection and pure export; no store publication."""

from collections.abc import Iterator
from dataclasses import replace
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

from rememberstack.core.corpus_export import corpus_suffix
from rememberstack.core.corpus_export import corpus_type
from rememberstack.core.corpus_export import CorpusDocument
from rememberstack.core.corpus_export import render_navigation
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine.corpus_export import CorpusReaderCatalog
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers.corpus_export import load_document_export
from tests.corpus_export_support import authority
from tests.corpus_export_support import AuthorityStore
from tests.corpus_export_support import digest
from tests.corpus_export_support import files_only_document
from tests.database_reset import reset_database
from tests.database_reset import truncate_data

_DEPLOYMENT_ID = UUID(int=1)


def _config() -> Config:
    config = Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", load_database_settings().sqlalchemy_url())
    return config


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    try:
        config = _config()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for D155 selection proofs")
    reset_database(config=config)
    command.upgrade(config=config, revision="head")
    database = create_engine(load_database_settings().sqlalchemy_url())
    try:
        yield database
    finally:
        database.dispose()


def _seed(engine: Engine, source: CorpusDocument) -> None:
    """One served lineage and explicit immutable E0 inventory addresses."""
    params = {
        "doc": source.doc_id,
        "v": source.version_id,
        "r": source.representation_id,
        "g": source.structure_generation_id,
        "raw": source.raw_uri,
        "mime": source.mime,
        "hash": source.content_hash,
        "md": source.markdown_uri,
        "mh": source.markdown_hash,
        "manifest": source.conversion_uri,
        "sh": source.manifest_hash,
        "pageindex": source.pageindex_uri,
        "title": source.title,
        "lineage_title": source.lineage_title,
        "filename": source.file_name,
        "family": source.family,
        "route": source.route,
        "date": source.source_date,
        "version_no": source.version_no,
        "placement": source.placement_path,
        "summary": source.root_summary,
        "source_kind": source.source_kind,
        "source_ref": source.source_ref or str(source.doc_id),
    }
    statements = (
        """INSERT INTO documents (doc_id, source_kind, source_ref, title)
        VALUES (:doc, :source_kind, :source_ref, :lineage_title) ON CONFLICT DO NOTHING""",
        """INSERT INTO content_objects (content_hash, mime, byte_size, raw_uri)
        VALUES (:hash, :mime, 100, :raw) ON CONFLICT DO NOTHING""",
        """INSERT INTO document_versions (version_id, doc_id, content_hash,
        version_no, status, source_modified_at) VALUES (:v, :doc, :hash, :version_no, 'ready', :date)""",
        """INSERT INTO document_metadata (version_id, doc_id, family, title,
        file_name, metadata_mapping_version) VALUES (:v, :doc, :family, :title, :filename, 'test')""",
        """INSERT INTO document_representations (representation_id, version_id,
        route, converter_name, converter_version, blockizer_version, markdown_uri, markdown_hash,
        conversion_uri, manifest_hash, blocks_uri, meta_uri, pageindex_uri, status)
        VALUES (:r, :v, :route, 'test', 'test', 'test', :md, :mh, :manifest, :sh,
        'private/blocks.json', 'private/meta.json', 'legacy/stale-pageindex.json', 'ready')""",
        """INSERT INTO document_structure_generations (structure_generation_id,
        doc_id, version_id, representation_id, skeleton_version, skeleton_hash,
        skeleton_producer_family, roles_version, summary_version, placement_version,
        route_tag, candidate_skeleton_hash, stats_version, stats, pageindex_uri)
        VALUES (:g, :doc, :v, :r, 'test', 'test', 'N/A', 'test', 'test', 'test',
        'parser', 'test', 'test', '{}'::jsonb, :pageindex)""",
        """INSERT INTO document_sections (section_id, doc_id, version_id,
        representation_id, structure_generation_id, node_path, block_start, block_end,
        role, char_start, char_end, ordinal, summary, placement_path, title)
        VALUES (:g, :doc, :v, :r, :g, '0', 0, 0, 'body', 0, 10, 0, :summary, :placement, :title)""",
        "UPDATE document_representations SET current_structure_generation_id = :g WHERE representation_id = :r",
        "UPDATE document_versions SET current_representation_id = :r WHERE version_id = :v",
        "UPDATE documents SET current_version_id = :v WHERE doc_id = :doc",
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement), params)


def _seed_files_only(
    engine: Engine, source: CorpusDocument, *, processing: str = "files_only"
) -> None:
    """One served unconverted files_only lineage with no representation rows."""
    assert not source.has_representation
    params = {
        "doc": source.doc_id,
        "v": source.version_id,
        "raw": source.raw_uri,
        "mime": source.mime,
        "hash": source.content_hash,
        "byte_size": source.byte_size if source.byte_size is not None else 100,
        "title": source.title,
        "lineage_title": source.lineage_title,
        "filename": source.file_name,
        "family": source.family,
        "date": source.source_date,
        "version_no": source.version_no,
        "source_kind": source.source_kind,
        "source_ref": source.source_ref or str(source.doc_id),
        "processing": processing,
    }
    statements = (
        """INSERT INTO documents (doc_id, source_kind, source_ref, title)
        VALUES (:doc, :source_kind, :source_ref, :lineage_title) ON CONFLICT DO NOTHING""",
        """INSERT INTO content_objects (content_hash, mime, byte_size, raw_uri)
        VALUES (:hash, :mime, :byte_size, :raw) ON CONFLICT DO NOTHING""",
        """INSERT INTO document_versions (version_id, doc_id, content_hash,
        version_no, status, processing, source_modified_at)
        VALUES (:v, :doc, :hash, :version_no, 'ready', :processing, :date)""",
        """INSERT INTO document_metadata (version_id, doc_id, family, title,
        file_name, metadata_mapping_version) VALUES (:v, :doc, :family, :title, :filename, 'test')""",
        "UPDATE documents SET current_version_id = :v WHERE doc_id = :doc",
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement), params)


@pytest.fixture()
def corpus(engine: Engine, request: pytest.FixtureRequest):
    source, artifacts, raw = authority(**getattr(request, "param", {}))
    with engine.begin() as connection:
        truncate_data(connection=connection)
    DeploymentBootstrapper(engine=engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="d155-reader",
            name="D155 reader proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpus",
        )
    )
    _seed(engine, source)
    return source, artifacts, raw


def _select(engine: Engine, *, doc_id: UUID | None = None) -> list[CorpusDocument]:
    with CorpusReaderCatalog(engine=engine).documents(doc_id=doc_id) as rows:
        return list(rows)


@pytest.mark.parametrize("new_status", ["ingesting", "converting", "failed", "parked"])
def test_served_v1_is_the_whole_reading_while_v2_is_stored(
    engine: Engine, corpus, new_status: str
) -> None:
    source, artifacts, _ = corpus
    before = load_document_export(_select(engine)[0], artifact_store=artifacts)
    pending_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("""INSERT INTO content_objects
            (content_hash, mime, byte_size, raw_uri)
            VALUES (:h, 'video/mp4', 200, 'registered-upload/v2-never-read')"""),
            {"h": digest(b"v2 original")},
        )
        connection.execute(
            text("""INSERT INTO document_versions
            (doc_id, version_id, content_hash, version_no, status)
            VALUES (:doc, :v, :h, 2, CAST(:status AS document_status))"""),
            {
                "doc": source.doc_id,
                "v": pending_id,
                "h": digest(b"v2 original"),
                "status": "ingesting" if new_status == "parked" else new_status,
            },
        )
        connection.execute(
            text("""INSERT INTO document_metadata
            (doc_id, version_id, family, title, file_name, metadata_mapping_version)
            VALUES (:doc, :v, 'media', 'New pending title', 'pending.mp4', 'test')"""),
            {"doc": source.doc_id, "v": pending_id},
        )
        if new_status == "parked":
            connection.execute(
                text("""INSERT INTO processing_state (processing_id,
                target_kind, target_id, stage, component_version, content_hash, status, defer_reason)
                VALUES (:p, 'document_version', :v, 'convert', 'test', 'test-hash', 'pending', 'no_route')"""),
                {"p": uuid4(), "v": pending_id},
            )
        connection.execute(
            text(
                "UPDATE documents SET title = 'Pending lineage title' WHERE doc_id = :doc"
            ),
            {"doc": source.doc_id},
        )
    selected = _select(engine)
    assert len(selected) == 1 and selected[0].version_id == source.version_id
    after = load_document_export(selected[0], artifact_store=artifacts)
    assert after.path == before.path
    assert after.revision == before.revision and after.files == before.files
    assert after.document.display_title == source.title
    assert {
        file.path: file
        for file in after.files
        if file.path not in {"document.json", "_index.md"}
    } == {
        file.path: file
        for file in before.files
        if file.path not in {"document.json", "_index.md"}
    }
    assert pending_id.hex.encode() not in b"".join(render_navigation(selected).values())
    assert not any("v2" in path for path in artifacts.reads)


def test_active_representation_and_structure_only(engine: Engine, corpus) -> None:
    source, artifacts, _ = corpus
    stale_id, other_rep = uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("""INSERT INTO document_representations
            (representation_id, version_id, route, status, markdown_uri)
            VALUES (:r, :v, 'other', 'ready', 'stale/markdown.md')"""),
            {"r": other_rep, "v": source.version_id},
        )
        connection.execute(
            text("""INSERT INTO document_structure_generations
            (structure_generation_id, doc_id, version_id, representation_id,
             skeleton_version, skeleton_hash, skeleton_producer_family, route_tag,
             candidate_skeleton_hash, stats_version, stats, pageindex_uri)
            VALUES (:g, :doc, :v, :r, 'stale', 'stale', 'N/A', 'parser', 'stale',
             'test', '{}'::jsonb, 'stale/pageindex.json')"""),
            {
                "g": stale_id,
                "doc": source.doc_id,
                "v": source.version_id,
                "r": source.representation_id,
            },
        )
        connection.execute(
            text("""INSERT INTO document_sections (section_id,
            doc_id, version_id, representation_id, structure_generation_id, node_path,
            block_start, block_end, role, char_start, char_end, ordinal, summary, placement_path)
            VALUES (:s, :doc, :v, :r, :g, '0', 0, 0, 'body', 0, 10, 0, 'STALE SUMMARY', 'stale-topic')"""),
            {
                "s": uuid4(),
                "doc": source.doc_id,
                "v": source.version_id,
                "r": source.representation_id,
                "g": stale_id,
            },
        )
    selected = _select(engine)[0]
    assert selected.structure_generation_id == source.structure_generation_id
    assert selected.representation_id == source.representation_id
    export = load_document_export(selected, artifact_store=artifacts)
    assert selected.pageindex_uri == source.pageindex_uri
    assert "stale" not in export.path
    assert b"STALE SUMMARY" not in b"".join(render_navigation([selected]).values())


@pytest.mark.parametrize(
    "unavailable", ["raw_only", "deleted_lineage", "deleted_version", "purged_original"]
)
def test_no_folder_without_live_served_reading(
    engine: Engine, corpus, unavailable: str
) -> None:
    source, _, _ = corpus
    statements = {
        "raw_only": "UPDATE documents SET current_version_id = NULL WHERE doc_id = :id",
        "deleted_lineage": "UPDATE documents SET deleted_at = now() WHERE doc_id = :id",
        "deleted_version": "UPDATE document_versions SET deleted_at = now() WHERE doc_id = :id",
        "purged_original": "UPDATE content_objects SET purged_at = now()",
    }
    with engine.begin() as connection:
        connection.execute(text(statements[unavailable]), {"id": source.doc_id})
    assert _select(engine) == []
    assert _select(engine, doc_id=source.doc_id) == []


def test_intentional_null_topic_has_no_topic_folder_and_no_model_work(
    engine: Engine, corpus
) -> None:
    source, artifacts, _ = corpus
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_sections SET placement_path = NULL WHERE section_id = :g"
            ),
            {"g": source.structure_generation_id},
        )
    selected = _select(engine)[0]
    first = load_document_export(selected, artifact_store=artifacts)
    assert first.path.startswith("pdf/annual-report--")
    assert first == load_document_export(_select(engine)[0], artifact_store=artifacts)
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM processing_state")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(text("SELECT count(*) FROM cost_ledger")).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT corpus_published_revision FROM documents")
            ).scalar_one()
            is None
        )


def test_suffix_survives_actual_metadata_scrub_without_stored_suffix(
    engine: Engine, corpus
) -> None:
    source, _, _ = corpus
    suffix = corpus_suffix(_select(engine)[0].doc_id)
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM document_metadata WHERE doc_id = :doc"),
            {"doc": source.doc_id},
        )
        connection.execute(
            text("""UPDATE documents SET title = NULL, source_ref = NULL,
            source_uri = NULL, deleted_at = now(), current_version_id = NULL WHERE doc_id = :doc"""),
            {"doc": source.doc_id},
        )
    assert _select(engine) == []
    assert corpus_suffix(source.doc_id) == suffix
    with engine.connect() as connection:
        names = set(
            connection.execute(
                text("""SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'documents'""")
            ).scalars()
        )
    assert not any("suffix" in name for name in names)


def test_read_is_repeatable(engine: Engine, corpus) -> None:
    source, _, _ = corpus
    catalog = CorpusReaderCatalog(engine=engine)
    with catalog.documents() as rows:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE document_metadata SET title = 'Later title' WHERE version_id = :v"
                ),
                {"v": source.version_id},
            )
        assert next(rows).display_title == source.display_title
    assert _select(engine)[0].display_title == "Later title"
    assert _select(engine, doc_id=UUID(int=9999)) == []


def test_attachment_type_uses_its_own_format(engine: Engine, corpus) -> None:
    source, _, _ = corpus
    attachment = replace(
        source,
        doc_id=uuid4(),
        version_id=uuid4(),
        representation_id=uuid4(),
        structure_generation_id=uuid4(),
        source_kind="gmail",
        title="Attached PDF",
    )
    _seed(engine, attachment)
    generation = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("""INSERT INTO document_reference_generations
            (generation_id, doc_id, version_id, origin, representation_id,
             crossref_version, input_hash, status)
            VALUES (:g, :doc, :v, 'extracted', :r, 'test', 'test', 'active')"""),
            {
                "g": generation,
                "doc": source.doc_id,
                "v": source.version_id,
                "r": source.representation_id,
            },
        )
        connection.execute(
            text("""INSERT INTO document_crossrefs (crossref_id,
            from_doc_id, from_version_id, generation_id, to_doc_id, kind, origin)
            VALUES (:id, :doc, :v, :g, :attachment, 'attaches', 'extracted')"""),
            {
                "id": uuid4(),
                "doc": source.doc_id,
                "v": source.version_id,
                "g": generation,
                "attachment": attachment.doc_id,
            },
        )
    selected = _select(engine, doc_id=attachment.doc_id)[0]
    assert corpus_type(selected) == "pdf"
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_reference_generations SET status = 'superseded' WHERE generation_id = :g"
            ),
            {"g": generation},
        )
    assert _select(engine, doc_id=attachment.doc_id)[0] == selected
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE documents SET deleted_at = now() WHERE doc_id = :doc"),
            {"doc": source.doc_id},
        )
    assert _select(engine, doc_id=attachment.doc_id)[0] == selected


def test_schema_change_is_only_nullable_marker_and_cleanup_paths(
    engine: Engine,
) -> None:
    def shape():
        with engine.connect() as connection:
            return set(
                connection.execute(
                    text("""SELECT table_schema, table_name, column_name,
                data_type, udt_name, is_nullable, column_default FROM information_schema.columns
                WHERE table_schema IN ('public', 'memory_v1')""")
                ).tuples()
            )

    config = _config()
    # D182 cannot be downgraded: compare the corpus revisions on a fresh schema.
    reset_database(config=config)
    command.upgrade(config=config, revision="p9_52_0073")
    try:
        after = shape()
        command.downgrade(config=config, revision="p9_48_0069")
        before = shape()
        assert after - before == {
            (
                "public",
                "documents",
                "corpus_published_revision",
                "text",
                "text",
                "YES",
                None,
            ),
            ("public", "documents", "corpus_paths", "ARRAY", "_text", "YES", None),
        }
        assert before - after == set()
        command.upgrade(config=config, revision="p9_52_0073")
        assert shape() == after
    finally:
        reset_database(config=config)
        command.upgrade(config=config, revision="head")


def test_files_only_selection_and_promotion_boundary_in_pg(
    engine: Engine, corpus
) -> None:
    """D185: select served files_only docs, keep them live through promotion and metadata merge."""
    from rememberstack.core.corpus_export import desired_export_revision
    from rememberstack.model.document_metadata import DocumentMetadata
    from rememberstack.spine.document_metadata import merge_converter_metadata_on

    raw_bytes = b"session transcript\n"
    stored = files_only_document(
        doc_id=uuid4(),
        version_id=uuid4(),
        content_hash=digest(raw_bytes),
        byte_size=len(raw_bytes),
    )
    _seed_files_only(engine, stored)
    selected = _select(engine, doc_id=stored.doc_id)
    assert len(selected) == 1
    assert not selected[0].has_representation
    assert selected[0].byte_size == len(raw_bytes)
    assert selected[0].corpus_pinned_path is None
    initial_revision = desired_export_revision(selected[0])
    artifacts = AuthorityStore()
    export = load_document_export(selected[0], artifact_store=artifacts)
    assert artifacts.reads == []
    assert {f.path for f in export.files} == {
        "original.txt",
        "document.json",
        "_index.md",
    }

    # Promotion starting BEFORE first publication (corpus_pinned_path still NULL) keeps
    # the served version selectable even through converting/failed transitions.
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET processing = 'sources', status = 'converting' "
                "WHERE version_id = :v"
            ),
            {"v": stored.version_id},
        )
    before_pin_promo = _select(engine, doc_id=stored.doc_id)
    assert len(before_pin_promo) == 1
    assert not before_pin_promo[0].has_representation

    # Pin and publish marker, then simulate converter metadata merge during structuring
    # (before current_representation_id commits): marker, title, and revision stay stable.
    pinned = selected[0].path
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET corpus_pinned_path = :p, corpus_published_revision = :rev "
                "WHERE doc_id = :doc"
            ),
            {"p": pinned, "rev": initial_revision, "doc": stored.doc_id},
        )
        merge_converter_metadata_on(
            connection=connection,
            version_id=stored.version_id,
            metadata=DocumentMetadata(title="Converter Extracted Title"),
            mapping_version="test",
        )
    during_structuring = _select(engine, doc_id=stored.doc_id)
    assert len(during_structuring) == 1
    assert during_structuring[0].path == pinned
    assert during_structuring[0].title is None
    assert during_structuring[0].corpus_published_revision == initial_revision
    assert desired_export_revision(during_structuring[0]) == initial_revision

    # An ingesting version with no representation is NOT selected even if lineage has a pin.
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET status = 'ingesting' WHERE version_id = :v"
            ),
            {"v": stored.version_id},
        )
    assert _select(engine, doc_id=stored.doc_id) == []
