"""WP-1.1 acceptance: one document end to end through the minimal E0 chain.

Upload → ingest (raw bytes + rows + convert work, atomically) → convert
(document.md + blocks.json + representation) → structure (synthetic root +
currency flip). Proven against real PostgreSQL and a local-FS object store.
"""

from collections.abc import Callable
from collections.abc import Iterator
from datetime import datetime
from datetime import UTC
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID
from uuid import uuid4

from alembic import command
from alembic.config import Config
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters import MarkitdownConverter
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import NoopCostMeter
from rememberstack.core import blockize
from rememberstack.core import BLOCKIZER_VERSION
from rememberstack.core import ConversionRouter
from rememberstack.core import Converter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07B
from rememberstack.model import ClaimedWork
from rememberstack.model import ConversionCoverage
from rememberstack.model import ConversionResult
from rememberstack.model import ConverterManifest
from rememberstack.model import ConverterUsageEvent
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DerivationRange
from rememberstack.model import DerivedAsset
from rememberstack.model import DocumentUpload
from rememberstack.model import EffectivePeriodConflictError
from rememberstack.model import EffectiveTimeNotSupportedError
from rememberstack.model import IngestedVersion
from rememberstack.model import ManifestComponent
from rememberstack.model import ObjectKey
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import PageDimensions
from rememberstack.model import PageLocator
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingTarget
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import RunResultOutcome
from rememberstack.model import SectionTreeRecord
from rememberstack.model import SkeletonStats
from rememberstack.model import SnappedSection
from rememberstack.model import SourceMapEntry
from rememberstack.model import StructureRouteTag
from rememberstack.model import VersionKeyConflictError
from rememberstack.spine import ChunkCatalog
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import ForgetCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import ConvertHandler
from rememberstack.workers import e0
from rememberstack.workers import E0_CONVERT_VERSION
from rememberstack.workers import E0_STRUCTURE_VERSION
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import StructureHandler
from rememberstack.workers import StructurerSettings
from rememberstack.workers import SummarySettings
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from tests.database_reset import reset_database
from tests.discards import discard_items
from tests.discards import run_discards

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("60000000-0000-0000-0000-000000000001")
_FIXTURES = _ROOT / "src" / "tests" / "core" / "fixtures"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_MARKDOWN_SOURCE = "# Quarterly report\n\nRevenue grew nine percent.\n\n- steady\n"
_PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF"
_PNG_BYTES = b"\x89PNG\r\n\x1a\nimage"
_JPEG_BYTES = b"\xff\xd8\xff\xe0image"
_MP3_BYTES = b"ID3\x04\x00\x00\x00\x00\x00\x00"
_MP4_BYTES = b"\x00\x00\x00\x10ftypisom\x00\x00\x00\x00"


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
    """Give every proof a fresh deployment (all E0 rows FK onto it)."""
    with database_engine.begin() as connection:
        connection.execute(statement=text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="e0-chain-test",
            name="E0 chain proofs",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


_SCAN_MARKDOWN = "# Scan\n\nHello from page one.\n"


class _FakeScanConverter:
    """A stand-in media route: full D65 envelope from deterministic fake OCR."""

    name = "fake-scan"
    version = "fake-scan-1"

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Emit Markdown plus source map, one page image, and a total manifest."""
        del content, mime
        return ConversionResult(
            document_md=_SCAN_MARKDOWN,
            usage_events=(
                ConverterUsageEvent(
                    call_key="ocr",
                    usage=ProviderCallUsage(
                        model_name="fake-ocr-model",
                        tokens_in=0,
                        tokens_out=0,
                        cost_usd=Decimal("0.004"),
                        latency_ms=12,
                    ),
                ),
            ),
            manifest=ConverterManifest(
                components=(
                    ManifestComponent(
                        name="fake-ocr", version="1", execution="library-local"
                    ),
                ),
                coverage=ConversionCoverage(policy="all-pages", complete=True),
                derivation_ranges=(
                    DerivationRange(
                        start=0,
                        end=len(_SCAN_MARKDOWN),
                        derivation_kind="ocr",
                        evidence_mode="source_expression",
                        confidence=0.98,
                    ),
                ),
                page_dimensions=(
                    PageDimensions(page=1, width=720, height=1018, dpi=87),
                ),
            ),
            source_map=(
                SourceMapEntry(
                    start=0,
                    end=len(_SCAN_MARKDOWN),
                    locators=(PageLocator(page=1, precision="page"),),
                    region_kind="title",
                ),
            ),
            derived_assets=(
                DerivedAsset(
                    name="pages/page-0001.png",
                    kind="page_image",
                    media_type="image/png",
                    content=b"fake-png-bytes",
                    locators=(PageLocator(page=1, precision="page"),),
                    description="Fake page render",
                ),
            ),
        )


class _UnlabeledConverter:
    """A buggy route: non-empty Markdown with no derivation labeling (§5)."""

    name = "unlabeled"
    version = "unlabeled-1"

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Return text while omitting the total labeling the contract requires."""
        del content, mime
        return ConversionResult(
            document_md="unlabeled text\n",
            manifest=ConverterManifest(
                components=(
                    ManifestComponent(
                        name="unlabeled", version="1", execution="library-local"
                    ),
                ),
                coverage=ConversionCoverage(policy="none", complete=True),
                derivation_ranges=(),
            ),
        )


class _InvalidEnvelopeConverter:
    """A buggy route whose envelope models refuse to construct."""

    name = "invalid-envelope"
    version = "invalid-1"

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Raise pydantic ValidationError from inside envelope construction."""
        del content, mime
        return ConversionResult(
            document_md="text\n",
            manifest=ConverterManifest(
                components=(
                    ManifestComponent(
                        name="bad", version="1", execution="library-local"
                    ),
                ),
                coverage=ConversionCoverage(policy="p", complete=True),
                derivation_ranges=(
                    DerivationRange(
                        start=0,
                        end=5,
                        derivation_kind="ocr",
                        evidence_mode="source_expression",
                    ),
                ),
            ),
            derived_assets=(
                DerivedAsset(
                    name="../escape.png",
                    kind="page_image",
                    media_type="image/png",
                    content=b"x",
                ),
            ),
        )


class _TransientlyFailingConverter:
    """A provider route whose backend never recovers within the attempt limit."""

    name = "always-transient"
    version = "transient-1"

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Raise a plain (retryable) provider failure on every attempt."""
        del content, mime
        raise RuntimeError("provider unavailable")


class _E0Rig:
    """One composed E0 chain: ingestor, worker, stores, and the spine handles."""

    def __init__(self, *, engine: Engine, root: Path) -> None:
        """Compose the full minimal chain over one database and one store root."""
        self.engine = engine
        self.raw_store = LocalFSObjectStore(root=root / "raw")
        self.artifact_store = LocalFSObjectStore(root=root / "artifacts")
        self.catalog = DocumentCatalog(engine=engine)
        self.ledger = WorkLedger(
            engine=engine,
            settings=WorkLedgerSettings(
                retry_backoff_base_s=0.0, retry_backoff_max_s=0.0
            ),
        )
        # One table feeds both the D117 scheduling table and the router, the
        # way a real deployment's `conversion_routes` does. Duplicating it
        # would let the harness prove a divergence production cannot have.
        markitdown = MarkitdownConverter()
        routes: dict[str, Converter] = {
            "text/markdown": MarkdownPassthroughConverter(),
            "text/plain": MarkdownPassthroughConverter(),
            "text/html": markitdown,
            _DOCX: markitdown,
            "application/pdf": _FakeScanConverter(),
            "image/png": _UnlabeledConverter(),
            "audio/mpeg": _InvalidEnvelopeConverter(),
            "video/mp4": _TransientlyFailingConverter(),
            "application/x-fake-scan": _FakeScanConverter(),
            "application/x-unlabeled": _UnlabeledConverter(),
            "application/x-invalid-envelope": _InvalidEnvelopeConverter(),
            "application/x-transient": _TransientlyFailingConverter(),
        }
        self.ingestor = UploadIngestor(
            catalog=self.catalog,
            raw_store=self.raw_store,
            admission=ForgetCatalog(engine=engine),
            routable_mimes=frozenset(routes),
        )
        router = ConversionRouter(routes=routes)
        registry = HandlerRegistry()
        registry.register(
            stage=PipelineStage.CONVERT,
            handler=ConvertHandler(
                catalog=self.catalog,
                raw_store=self.raw_store,
                artifact_store=self.artifact_store,
                router=router,
            ),
        )
        registry.register(
            stage=PipelineStage.STRUCTURE,
            handler=StructureHandler(
                catalog=self.catalog, artifact_store=self.artifact_store
            ),
        )
        self.worker = Worker(ledger=self.ledger, registry=registry)

    def run(self, *, stage: PipelineStage) -> RunResultOutcome:
        """Run at most one unit of the stage on the steady lane."""
        return self.worker.run_one(
            deployment_id=_DEPLOYMENT_ID, stage=stage, lane=ProcessingLane.STEADY
        ).outcome

    def row(self, *, sql: str, params: dict[str, object]) -> dict[str, object]:
        """Fetch exactly one row as a plain dict."""
        with self.engine.connect() as connection:
            return dict(connection.execute(text(sql), params).mappings().one())


@pytest.fixture()
def rig(database_engine: Engine, tmp_path: Path) -> _E0Rig:
    """A fresh composed chain per proof."""
    return _E0Rig(engine=database_engine, root=tmp_path)


def test_markdown_document_end_to_end(rig: _E0Rig) -> None:
    """The WP-1.1 acceptance: doc → document.md + blocks.json + rows, all ready."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="report.md",
            mime="text/markdown",
            content=_MARKDOWN_SOURCE.encode("utf-8"),
        ),
    )
    assert ingested.created

    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert rig.run(stage=PipelineStage.STRUCTURE) is RunResultOutcome.SUCCEEDED

    version = rig.row(
        sql="SELECT * FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert version["status"] == "ready"
    assert version["current_representation_id"] is not None

    representation = rig.row(
        sql="SELECT * FROM document_representations WHERE representation_id = :rid",
        params={"rid": version["current_representation_id"]},
    )
    assert representation["status"] == "ready"
    assert representation["route"] == "passthrough"
    assert representation["blockizer_version"] == BLOCKIZER_VERSION

    markdown = rig.artifact_store.read_bytes(
        key=ObjectKey(str(representation["markdown_uri"]))
    ).decode("utf-8")
    assert markdown == _MARKDOWN_SOURCE

    blocks_doc = json.loads(
        rig.artifact_store.read_bytes(key=ObjectKey(str(representation["blocks_uri"])))
    )
    expected = blockize(document_md=_MARKDOWN_SOURCE)
    assert blocks_doc["blockizer_version"] == BLOCKIZER_VERSION
    assert blocks_doc["block_count"] == len(expected)
    assert [b["block_hash"] for b in blocks_doc["blocks"]] == [
        block.block_hash for block in expected
    ]

    section = rig.row(
        sql="SELECT * FROM document_sections WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert section["role"] == "body"
    assert section["node_path"] == "0"
    assert section["char_start"] == 0
    assert section["char_end"] == len(_MARKDOWN_SOURCE)
    assert section["block_end"] == len(expected) - 1

    lineage = rig.row(
        sql="SELECT * FROM documents WHERE doc_id = :doc_id",
        params={"doc_id": ingested.doc_id},
    )
    assert lineage["current_version_id"] == ingested.version_id
    assert lineage["title"] == "report"

    raw = rig.raw_store.read_bytes(
        key=ObjectKey(f"{ingested.doc_id}/{ingested.content_hash}/original.md")
    )
    assert raw == _MARKDOWN_SOURCE.encode("utf-8")


def test_initial_bulk_ingest_can_enter_the_backfill_lane(rig: _E0Rig) -> None:
    """An initial corpus load uses the normal ingest chain on its separate lane."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="archive.md",
            mime="text/markdown",
            content=b"# Archive\n\nHistorical material.\n",
        ),
        lane=ProcessingLane.BACKFILL,
    )

    assert (
        rig.ledger.claim_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.CONVERT,
            lane=ProcessingLane.STEADY,
        )
        is None
    )
    claimed = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.CONVERT,
        lane=ProcessingLane.BACKFILL,
    )
    assert isinstance(claimed, ClaimedWork)
    assert claimed.target_id == ingested.version_id


def test_identical_bytes_reingested_are_a_no_op(rig: _E0Rig) -> None:
    """The D55 content-hash no-op: same bytes → same lineage, version, and work."""
    upload = DocumentUpload(
        filename="report.md",
        mime="text/markdown",
        content=_MARKDOWN_SOURCE.encode("utf-8"),
    )
    first = rig.ingestor.ingest(deployment_id=_DEPLOYMENT_ID, upload=upload)
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert rig.run(stage=PipelineStage.STRUCTURE) is RunResultOutcome.SUCCEEDED

    second = rig.ingestor.ingest(deployment_id=_DEPLOYMENT_ID, upload=upload)
    assert not second.created
    assert second.doc_id == first.doc_id
    assert second.version_id == first.version_id

    counts = rig.row(
        sql="""
        SELECT (SELECT count(*) FROM documents) AS lineages,
               (SELECT count(*) FROM document_versions) AS versions,
               (SELECT count(*) FROM document_representations) AS representations
        """,
        params={},
    )
    assert counts == {"lineages": 1, "versions": 1, "representations": 1}
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.NO_WORK


def test_html_document_converts_through_markitdown(rig: _E0Rig) -> None:
    """The markitdown route: html in, clean Markdown out, route recorded."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="notes.html",
            mime="text/html",
            content=b"<html><body><h1>Atlas kickoff</h1><p>Notes body.</p></body></html>",
        ),
    )
    assert ingested.parked is None
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert rig.run(stage=PipelineStage.STRUCTURE) is RunResultOutcome.SUCCEEDED

    version = rig.row(
        sql="SELECT * FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    representation = rig.row(
        sql="SELECT * FROM document_representations WHERE representation_id = :rid",
        params={"rid": version["current_representation_id"]},
    )
    assert representation["route"] == "markitdown"
    markdown = rig.artifact_store.read_bytes(
        key=ObjectKey(str(representation["markdown_uri"]))
    ).decode("utf-8")
    assert "# Atlas kickoff" in markdown
    assert "Notes body." in markdown


def test_media_envelope_persists_source_map_and_derived_assets(rig: _E0Rig) -> None:
    """A full D65 envelope lands as sidecars: source_map.json, media/, manifest."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="scan.pdf", mime="application/pdf", content=_PDF_BYTES
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED

    representation = rig.row(
        sql="""
        SELECT * FROM document_representations
        WHERE version_id = :version_id AND route = 'fake-scan'
        """,
        params={"version_id": ingested.version_id},
    )
    manifest = json.loads(
        rig.artifact_store.read_bytes(
            key=ObjectKey(str(representation["conversion_uri"]))
        )
    )
    assert manifest["route"] == "fake-scan"
    assert manifest["components"] == [
        {"name": "fake-ocr", "version": "1", "execution": "library-local"}
    ]
    assert manifest["coverage"] == {"policy": "all-pages", "complete": True, "gaps": []}
    (labeled,) = manifest["derivation_ranges"]
    assert labeled["derivation_kind"] == "ocr"
    assert labeled["end"] == len(_SCAN_MARKDOWN)
    assert labeled["confidence"] == 0.98
    assert manifest["page_dimensions"] == [
        {"page": 1, "width": 720.0, "height": 1018.0, "dpi": 87.0, "unit": "px"}
    ]

    assert manifest["source_map"]["entry_count"] == 1
    source_map = json.loads(
        rig.artifact_store.read_bytes(key=ObjectKey(manifest["source_map"]["uri"]))
    )
    (entry,) = source_map["entries"]
    assert entry["locators"] == [{"kind": "page", "page": 1, "precision": "page"}]
    assert entry["region_kind"] == "title"

    (asset,) = manifest["derived_assets"]
    assert asset["name"] == "pages/page-0001.png"
    assert asset["media_type"] == "image/png"
    assert asset["description"] == "Fake page render"

    ledger_row = rig.row(
        sql="""
        SELECT model_name, tier, cost_usd, outcome FROM cost_ledger
        WHERE call_key = 'convert:ocr'
        """,
        params={},
    )
    assert ledger_row["model_name"] == "fake-ocr-model"
    assert ledger_row["tier"] == "fake-scan"
    assert ledger_row["outcome"] == "ok"
    stored = rig.artifact_store.read_bytes(key=ObjectKey(asset["uri"]))
    assert stored == b"fake-png-bytes"
    assert asset["sha256"] == hashlib.sha256(stored).hexdigest()


def test_unlabeled_converter_output_dead_letters(rig: _E0Rig) -> None:
    """Total labeling (§5) is enforced at the seam: a silent route is a bug."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="silent.png", mime="image/png", content=_PNG_BYTES
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.DEAD_LETTERED
    version = rig.row(
        sql="SELECT status, error FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert version["status"] == "failed"
    assert "labeled" in str(version["error"])


def test_invalid_envelope_models_dead_letter_as_converter_bug(rig: _E0Rig) -> None:
    """Envelope ValidationError is deterministic — dead-letter, never retry."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="broken.mp3", mime="audio/mpeg", content=_MP3_BYTES
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.DEAD_LETTERED
    version = rig.row(
        sql="SELECT status, error FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert version["status"] == "failed"
    assert "invalid envelope" in str(version["error"])


def test_exhausted_provider_retries_finalize_the_version(rig: _E0Rig) -> None:
    """When retryable convert attempts run out, the version stops claiming
    in-flight work and records the terminal failure (never stuck converting)."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="flaky.mp4", mime="video/mp4", content=_MP4_BYTES
        ),
    )
    outcome = rig.run(stage=PipelineStage.CONVERT)
    for _ in range(20):
        if outcome is not RunResultOutcome.RETRY_SCHEDULED:
            break
        outcome = rig.run(stage=PipelineStage.CONVERT)
    assert outcome is RunResultOutcome.DEAD_LETTERED
    version = rig.row(
        sql="SELECT status, error FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert version["status"] == "failed"
    assert "convert terminated" in str(version["error"])


def test_docx_document_converts_through_markitdown(rig: _E0Rig) -> None:
    """A Word file converts locally: the image ships markitdown's docx extra."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="plan.docx",
            mime=_DOCX,
            content=(_FIXTURES / "tiny.docx").read_bytes(),
        ),
    )
    assert ingested.parked is None
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert rig.run(stage=PipelineStage.STRUCTURE) is RunResultOutcome.SUCCEEDED
    version = rig.row(
        sql="SELECT * FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    representation = rig.row(
        sql="SELECT * FROM document_representations WHERE representation_id = :rid",
        params={"rid": version["current_representation_id"]},
    )
    assert representation["route"] == "markitdown"
    markdown = rig.artifact_store.read_bytes(
        key=ObjectKey(str(representation["markdown_uri"]))
    ).decode("utf-8")
    assert "Quarterly plan" in markdown


def test_unroutable_mime_is_stored_and_parked_never_dead_lettered(rig: _E0Rig) -> None:
    """D117: the document lands, its convert work parks, the DLQ stays empty."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="blob.jpg", mime="image/jpeg", content=_JPEG_BYTES
        ),
    )
    # the ingest response says so at once, so a client can tell its user
    assert ingested.parked == "no_route"
    work = rig.row(
        sql="""
        SELECT status, defer_reason, attempts, last_error FROM processing_state
        WHERE target_id = :version_id AND stage = 'convert'
        """,
        params={"version_id": ingested.version_id},
    )
    assert work["status"] == "pending"
    assert str(work["defer_reason"]) == "no_route"
    # the point of parking rather than failing: nothing was tried, so nothing
    # is recorded as broken and no attempt budget was spent
    assert work["attempts"] == 0
    assert work["last_error"] is None
    version = rig.row(
        sql="SELECT status, error FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert version["status"] != "failed"
    assert version["error"] is None
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.NO_WORK

    duplicate = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="blob.jpg", mime="image/jpeg", content=_JPEG_BYTES
        ),
    )
    assert duplicate.created is False
    assert duplicate.version_id == ingested.version_id
    work_count = rig.row(
        sql="SELECT count(*) AS count FROM processing_state WHERE target_id=:id AND stage='convert'",
        params={"id": ingested.version_id},
    )
    assert work_count["count"] == 1
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.NO_WORK


def _ingestor_with_routes(rig: _E0Rig, routable: frozenset[str]) -> UploadIngestor:
    """An ingestor for the same spine whose route table differs from the rig's."""
    return UploadIngestor(
        catalog=rig.catalog,
        raw_store=rig.raw_store,
        admission=ForgetCatalog(engine=rig.engine),
        routable_mimes=routable,
    )


def test_parked_reports_the_work_row_after_a_route_is_added(rig: _E0Rig) -> None:
    """A route added but not yet resumed: an identical re-ingest is still parked."""
    upload = DocumentUpload(filename="late.txt", mime="text/plain", content=b"late")
    first = _ingestor_with_routes(rig, frozenset()).ingest(
        deployment_id=_DEPLOYMENT_ID, upload=upload
    )
    assert first.parked == "no_route"
    again = _ingestor_with_routes(rig, frozenset({"text/plain"})).ingest(
        deployment_id=_DEPLOYMENT_ID, upload=upload
    )
    assert again.created is False
    assert again.parked == "no_route"


def test_parked_is_null_for_converted_work_after_a_route_is_removed(
    rig: _E0Rig,
) -> None:
    """Already-converted bytes stay unparked even if their route is gone now."""
    upload = DocumentUpload(filename="done.txt", mime="text/plain", content=b"done")
    first = rig.ingestor.ingest(deployment_id=_DEPLOYMENT_ID, upload=upload)
    assert first.parked is None
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    again = _ingestor_with_routes(rig, frozenset()).ingest(
        deployment_id=_DEPLOYMENT_ID, upload=upload
    )
    assert again.created is False
    assert again.parked is None


def test_resuming_after_a_route_is_registered_releases_only_matching_backlog(
    rig: _E0Rig,
) -> None:
    """One added route resumes its own backlog and leaves other MIME parked."""
    parked_ingestor = UploadIngestor(
        catalog=rig.catalog,
        raw_store=rig.raw_store,
        admission=ForgetCatalog(engine=rig.engine),
        routable_mimes=frozenset(),
    )
    ingested = parked_ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(filename="late.txt", mime="text/plain", content=b"late"),
    )
    other = parked_ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="later.jpg", mime="image/jpeg", content=_JPEG_BYTES
        ),
    )
    assert (
        rig.ledger.resume_no_route(
            deployment_id=_DEPLOYMENT_ID, routable_mimes=frozenset()
        )
        == ()
    )
    released = rig.ledger.resume_no_route(
        deployment_id=_DEPLOYMENT_ID, routable_mimes={"text/plain"}
    )
    assert len(released) == 1
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert rig.run(stage=PipelineStage.STRUCTURE) is RunResultOutcome.SUCCEEDED
    version = rig.row(
        sql="SELECT current_version_id FROM documents WHERE doc_id = :doc_id",
        params={"doc_id": ingested.doc_id},
    )
    assert version["current_version_id"] == ingested.version_id
    work = rig.row(
        sql="SELECT defer_reason, attempts FROM processing_state WHERE target_id = :id AND stage = 'convert'",
        params={"id": other.version_id},
    )
    assert work["defer_reason"] == "no_route" and work["attempts"] == 0
    assert (
        rig.ledger.resume_no_route(
            deployment_id=_DEPLOYMENT_ID, routable_mimes={"text/plain"}
        )
        == ()
    )


def test_routable_content_mime_is_first_write_wins(rig: _E0Rig) -> None:
    """A second lineage with identical bytes schedules against stored MIME.

    The receipt reports the MIME that applies, so the caller can see its own
    declaration was not taken.
    """
    rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="first.txt", mime="text/plain", content=b"same bytes"
        ),
    )
    observed = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="drive",
        source_ref="second",
        upload=DocumentUpload(
            filename="second.bin", mime="application/x-unknown", content=b"same bytes"
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    work = rig.row(
        sql="SELECT defer_reason, attempts FROM processing_state WHERE target_id = :id AND stage = 'convert'",
        params={"id": observed.version_id},
    )
    assert work["defer_reason"] is None
    assert work["attempts"] == 0
    assert observed.mime == "text/plain"
    assert rig.catalog.convert_source(version_id=observed.version_id).mime == (
        "text/plain"
    )


def test_resending_parked_bytes_with_a_routable_mime_releases_them(rig: _E0Rig) -> None:
    """G31: a file first sent as an unrouted type is fixed by re-sending it.

    Identical bytes keep one content row, so without this the first
    declaration would park them forever. Every parked conversion of those
    bytes is released, and the new MIME is the one conversion uses.
    """
    parked = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="notes", mime="application/x-unknown", content=b"# Notes\n"
        ),
    )
    other_lineage = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="drive",
        source_ref="notes",
        upload=DocumentUpload(
            filename="notes", mime="application/x-unknown", content=b"# Notes\n"
        ),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    # D138: an unrecognized declaration is not taken; the bytes are text
    assert parked.mime == "text/x-other-text"

    resent = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="notes.md", mime="text/markdown", content=b"# Notes\n"
        ),
    )
    assert resent.created is False
    assert resent.version_id == parked.version_id
    assert resent.mime == "text/markdown"
    for version_id in (parked.version_id, other_lineage.version_id):
        work = rig.row(
            sql="SELECT defer_reason, attempts FROM processing_state WHERE target_id = :id AND stage = 'convert'",
            params={"id": version_id},
        )
        assert work["defer_reason"] is None
        assert work["attempts"] == 0
        assert rig.catalog.convert_source(version_id=version_id).mime == (
            "text/markdown"
        )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED

    # A later unrouted declaration never takes the MIME back.
    again = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="notes", mime="application/x-unknown", content=b"# Notes\n"
        ),
    )
    assert again.mime == "text/markdown"


def test_receipt_reports_the_lineage_settings_in_force(rig: _E0Rig) -> None:
    """G31: title and versioning mode are set by the first ingest, and said so."""
    first = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="drive",
        source_ref="plan",
        upload=DocumentUpload(
            filename="plan.md", mime="text/markdown", content=b"v1", title="Plan"
        ),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    assert (first.title, first.versioning_mode) == ("Plan", "snapshot")
    second = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="drive",
        source_ref="plan",
        upload=DocumentUpload(
            filename="plan.md", mime="text/markdown", content=b"v2", title="New"
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    assert second.created is True
    assert (second.title, second.versioning_mode) == ("Plan", "snapshot")


@pytest.mark.parametrize("prior_attempts", [0, 2])
def test_a_released_row_whose_route_is_still_missing_reparks(
    rig: _E0Rig, prior_attempts: int
) -> None:
    """A stale worker configuration parks before I/O without using an attempt."""
    admitting_gate = UploadIngestor(
        catalog=rig.catalog,
        raw_store=rig.raw_store,
        admission=ForgetCatalog(engine=rig.engine),
        routable_mimes=frozenset({"image/jpeg"}),
    )
    ingested = admitting_gate.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="blob.jpg", mime="image/jpeg", content=_JPEG_BYTES
        ),
    )
    if prior_attempts:
        with rig.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE processing_state SET attempts=:attempts, last_error='earlier provider failure' WHERE target_id=:id AND stage='convert'"
                ),
                {"attempts": prior_attempts, "id": ingested.version_id},
            )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.NO_ROUTE_PARKED

    work = rig.row(
        sql="""
        SELECT status, defer_reason, attempts, last_error FROM processing_state
        WHERE target_id = :version_id AND stage = 'convert'
        """,
        params={"version_id": ingested.version_id},
    )
    assert work["status"] == "pending"
    assert work["defer_reason"] == "no_route"
    assert work["attempts"] == prior_attempts
    assert work["last_error"] == (
        "earlier provider failure" if prior_attempts else None
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.NO_WORK

    version = rig.row(
        sql="SELECT status, error FROM document_versions WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert version["status"] == "converting"
    assert version["error"] is None


class _MimeSwapRouter(ConversionRouter):
    """A router that lets an ingest land after the worker read the MIME."""

    def __init__(self, *, routes: dict[str, Converter], swap: object) -> None:
        """Run `swap` once, between the MIME read and the route decision."""
        super().__init__(routes=routes)
        self._swap = swap

    def converter_for(self, *, mime: str) -> Converter:
        """Let the concurrent ingest commit, then decide on the stale MIME."""
        swap, self._swap = self._swap, None
        if callable(swap):
            swap()
        return super().converter_for(mime=mime)


def test_mime_replaced_mid_claim_is_not_stranded_as_no_route(rig: _E0Rig) -> None:
    """G31 review: a running claim that read the old unrouted MIME must not
    park after an ingest replaced it with a routable one — that ingest only
    releases *pending* parked rows, so the park would never be released.
    """
    admitting_gate = UploadIngestor(
        catalog=rig.catalog,
        raw_store=rig.raw_store,
        admission=ForgetCatalog(engine=rig.engine),
        routable_mimes=frozenset({"text/x-other-text"}),
    )
    first = admitting_gate.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="notes", mime="application/x-unknown", content=b"# Notes\n"
        ),
    )

    def resend_as_markdown() -> None:
        resent = rig.ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="notes.md", mime="text/markdown", content=b"# Notes\n"
            ),
        )
        assert resent.mime == "text/markdown"

    routes: dict[str, Converter] = {"text/markdown": MarkdownPassthroughConverter()}
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.CONVERT,
        handler=ConvertHandler(
            catalog=rig.catalog,
            raw_store=rig.raw_store,
            artifact_store=rig.artifact_store,
            router=_MimeSwapRouter(routes=routes, swap=resend_as_markdown),
        ),
    )
    # The first claim reads the stale MIME and finds no route after the ingest
    # replaced it. It must return to the queue unparked, not strand.
    stale = Worker(ledger=rig.ledger, registry=registry)
    assert (
        stale.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.CONVERT,
            lane=ProcessingLane.STEADY,
        ).outcome
        is RunResultOutcome.NO_ROUTE_PARKED
    )
    work = rig.row(
        sql="SELECT status, defer_reason, attempts FROM processing_state WHERE target_id = :id AND stage = 'convert'",
        params={"id": first.version_id},
    )
    assert work["status"] == "pending"
    assert work["defer_reason"] is None
    assert work["attempts"] == 0
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED


@pytest.mark.parametrize(
    "first_blockizer_version",
    (BLOCKIZER_VERSION_07, BLOCKIZER_VERSION_07B, BLOCKIZER_VERSION),
    ids=("07", "07b", "07c"),
)
def test_retried_convert_replays_the_stored_representation(
    rig: _E0Rig, first_blockizer_version: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lost handoff replays the committed reading without paying for OCR twice."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="scan.pdf", mime="application/pdf", content=_PDF_BYTES
        ),
    )
    converter = _FakeScanConverter()
    convert = Mock(wraps=converter.convert)
    monkeypatch.setattr(converter, "convert", convert)
    handler = ConvertHandler(
        catalog=rig.catalog,
        raw_store=rig.raw_store,
        artifact_store=rig.artifact_store,
        router=ConversionRouter(routes={"application/pdf": converter}),
    )
    work = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.CONVERT,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(work, ClaimedWork)
    assert work.component_version == E0_CONVERT_VERSION
    assert work.attempt == 1
    with monkeypatch.context() as legacy:
        legacy.setattr(e0, "BLOCKIZER_VERSION", first_blockizer_version)
        first = handler.handle(work=work, meter=NoopCostMeter())
    assert (
        rig.ledger.fail(
            processing_id=work.processing_id,
            attempt=work.attempt,
            error="handoff interrupted",
            retryable=True,
        )
        is not None
    )
    retry = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.CONVERT,
        lane=ProcessingLane.STEADY,
        processing_id=work.processing_id,
    )
    assert isinstance(retry, ClaimedWork) and retry.attempt == 2
    replay = handler.handle(work=retry, meter=NoopCostMeter())
    first_payload = first.follow_up[0].payload
    assert first_payload is not None
    assert replay.follow_up[0].payload == first_payload
    convert.assert_called_once()

    representation = rig.row(
        sql="SELECT representation_id, blockizer_version FROM document_representations"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert (
        str(representation["representation_id"]) == first_payload["representation_id"]
    )
    assert representation["blockizer_version"] == first_blockizer_version


def test_stale_structure_never_overwrites_the_live_representation(rig: _E0Rig) -> None:
    """Codex review: the pointer swap is first-writer-wins — sections and the
    live-reading pointer can never disagree about the coordinate system."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="report.md",
            mime="text/markdown",
            content=_MARKDOWN_SOURCE.encode("utf-8"),
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert rig.run(stage=PipelineStage.STRUCTURE) is RunResultOutcome.SUCCEEDED
    version = rig.row(
        sql="SELECT current_representation_id FROM document_versions"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    live = version["current_representation_id"]

    from uuid import uuid4

    from rememberstack.model import SyntheticRootRecord
    from rememberstack.workers import E0_STRUCTURE_VERSION

    stale_rep = uuid4()
    with rig.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO document_representations (representation_id,"
                " deployment_id, version_id, route, status)"
                " VALUES (:rid, :dep, :vid, 'passthrough', 'structuring')"
            ),
            {"rid": stale_rep, "dep": _DEPLOYMENT_ID, "vid": ingested.version_id},
        )
    rig.catalog.record_synthetic_root(
        record=SyntheticRootRecord(
            deployment_id=_DEPLOYMENT_ID,
            doc_id=ingested.doc_id,
            version_id=ingested.version_id,
            representation_id=stale_rep,
            block_count=3,
            markdown_chars=len(_MARKDOWN_SOURCE),
            title="stale",
            structurer_version=E0_STRUCTURE_VERSION,
        )
    )
    after = rig.row(
        sql="SELECT current_representation_id FROM document_versions"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert after["current_representation_id"] == live
    section = rig.row(
        sql="SELECT s.representation_id FROM document_sections s"
        " JOIN document_representations r"
        " ON r.representation_id = s.representation_id"
        " AND r.current_structure_generation_id = s.structure_generation_id"
        " JOIN document_versions v"
        " ON v.current_representation_id = r.representation_id"
        " WHERE s.version_id = :version_id AND s.node_path = '0'",
        params={"version_id": ingested.version_id},
    )
    assert section["representation_id"] == live


def test_empty_document_gets_an_empty_root_span(rig: _E0Rig) -> None:
    """Codex review: zero blocks persist as the empty inclusive range 0..-1."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(filename="empty.md", mime="text/markdown", content=b""),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert rig.run(stage=PipelineStage.STRUCTURE) is RunResultOutcome.SUCCEEDED
    section = rig.row(
        sql="SELECT block_start, block_end, char_start, char_end, role"
        " FROM document_sections WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert section == {
        "block_start": 0,
        "block_end": -1,
        "char_start": 0,
        "char_end": 0,
        "role": "body",
    }


_STRUCTURED_SOURCE = "\n\n".join(
    (
        "# Field report",
        "The survey covered twelve sites.",
        "Each site was visited twice.",
        "## Findings",
        "Nine sites showed erosion.",
        "Three sites were stable.",
        "## Recommendations",
        "Revisit eroded sites yearly.",
        "Publish the dataset.",
    )
)


def _structure_worker(
    rig: _E0Rig, provider: object, *, summary_model: str = "summary/test"
) -> Worker:
    """A worker whose structure stage runs the full LLM route."""
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.STRUCTURE,
        handler=StructureHandler(
            catalog=rig.catalog,
            artifact_store=rig.artifact_store,
            model_provider=provider,  # type: ignore[arg-type]
            settings=StructurerSettings(min_blocks_for_llm=3),
            summary_settings=SummarySettings(model=summary_model),
        ),
    )
    return Worker(ledger=rig.ledger, registry=registry)


def _structure_work(
    *, version_id: UUID, representation_id: UUID, content_hash: str
) -> ClaimedWork:
    return ClaimedWork(
        processing_id=uuid4(),
        deployment_id=_DEPLOYMENT_ID,
        target_kind=ProcessingTarget.DOCUMENT_VERSION,
        target_id=version_id,
        stage=PipelineStage.STRUCTURE,
        component_version=E0_STRUCTURE_VERSION,
        content_hash=content_hash,
        lane=ProcessingLane.STEADY,
        attempt=1,
        payload={
            "version_id": str(version_id),
            "representation_id": str(representation_id),
        },
    )


def test_full_structure_route_persists_summaries_and_root_placement(
    rig: _E0Rig,
) -> None:
    """D79 parser rows, summaries, placement, sidecar, and P3 source query."""
    provider = FakeModelProvider(
        generate_payloads={
            "SkeletonCheckResponse": {"verdict": "coherent"},
            "RoleClassificationResponse": {"assignments": []},
            "SectionSummaryResponse": {"summary": "A section orientation line."},
            "RootSummaryPlacementResponse": {
                "summary": "A field report about erosion.",
                "placement_path": "/field-research/erosion/",
            },
        }
    )
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="survey.md",
            mime="text/markdown",
            content=_STRUCTURED_SOURCE.encode("utf-8"),
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    worker = _structure_worker(rig, provider)
    outcome = worker.run_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    ).outcome
    assert outcome is RunResultOutcome.SUCCEEDED

    with rig.engine.connect() as connection:
        sections = (
            connection.execute(
                text(
                    "SELECT node_path, parent_section_id, section_id, title,"
                    " role::text AS role, block_start, block_end, summary,"
                    " placement_path"
                    " FROM document_sections WHERE version_id = :version_id"
                    " ORDER BY ordinal"
                ),
                {"version_id": ingested.version_id},
            )
            .mappings()
            .all()
        )
        structurer = connection.execute(
            text(
                "SELECT structurer_name FROM document_representations"
                " WHERE version_id = :version_id"
            ),
            {"version_id": ingested.version_id},
        ).scalar_one()
    assert [row["node_path"] for row in sections] == ["0", "0.0", "0.0.0", "0.0.1"]
    root, report, findings, recommendations = sections
    assert root["summary"] == "A field report about erosion."
    assert root["placement_path"] == "/field-research/erosion/"
    assert report["parent_section_id"] == root["section_id"]
    assert findings["parent_section_id"] == report["section_id"]
    assert recommendations["parent_section_id"] == report["section_id"]
    assert findings["role"] == "results"
    assert recommendations["role"] == "body"
    assert findings["block_end"] == recommendations["block_start"] - 1
    assert structurer == "parser"

    representation = rig.row(
        sql="SELECT blocks_uri, pageindex_uri FROM document_representations"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    sidecar = json.loads(
        rig.artifact_store.read_bytes(
            key=ObjectKey(str(representation["pageindex_uri"]))
        )
    )
    assert sidecar["placement"] == "/field-research/erosion/"
    assert sidecar["generations"]["summary"] is not None
    assert sidecar["generations"]["placement"] is not None
    assert all(section["summary"] for section in sidecar["sections"])
    assert all(section["summary_cache_key"] for section in sidecar["sections"])
    assert len(sidecar["sections"]) == 4
    # The live corpus selector reads this active generation's persisted facts.
    from rememberstack.spine.corpus_export import CorpusReaderCatalog

    with CorpusReaderCatalog(engine=rig.engine).documents(
        deployment_id=_DEPLOYMENT_ID
    ) as documents:
        selected = list(documents)
    assert len(selected) == 1 and selected[0].doc_id == ingested.doc_id
    assert selected[0].root_summary == "A field report about erosion."
    assert selected[0].placement_path == "/field-research/erosion/"


def test_failed_checker_is_explicit_and_fail_open_on_the_parser(rig: _E0Rig) -> None:
    """A dead checker is provider_error, never false coherence or fallback."""

    class _DeadProvider:
        def generate(self, *, request: object, response_type: object) -> object:
            raise ConnectionError("model gateway down")

        def embed(self, *, request: object) -> object:
            raise NotImplementedError

    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="survey.md",
            mime="text/markdown",
            content=_STRUCTURED_SOURCE.encode("utf-8"),
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    worker = _structure_worker(rig, _DeadProvider())
    outcome = worker.run_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    ).outcome
    assert outcome is RunResultOutcome.SUCCEEDED
    section = rig.row(
        sql="SELECT count(*) AS count FROM document_sections s"
        " JOIN document_representations r"
        " ON r.current_structure_generation_id = s.structure_generation_id"
        " WHERE s.version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert section == {"count": 4}
    check = rig.row(
        sql="SELECT check_outcome::text AS outcome"
        " FROM document_skeleton_checks WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    assert check == {"outcome": "provider_error"}
    representation = rig.row(
        sql="SELECT representation_id FROM document_representations"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    checks = rig.catalog.skeleton_checks(
        representation_id=representation["representation_id"]  # type: ignore[arg-type]
    )
    assert len(checks) == 1
    assert checks[0].check_outcome == "provider_error"
    assert checks[0].provider_failure is not None
    degraded = rig.row(
        sql="SELECT g.summary_version, g.placement_version, s.summary,"
        " s.placement_path FROM document_representations r"
        " JOIN document_structure_generations g"
        " ON g.structure_generation_id = r.current_structure_generation_id"
        " JOIN document_sections s"
        " ON s.structure_generation_id = g.structure_generation_id"
        " AND s.node_path = '0'"
        " WHERE r.representation_id = :representation_id",
        params={"representation_id": representation["representation_id"]},
    )
    assert degraded == {
        "summary_version": None,
        "placement_version": None,
        "summary": None,
        "placement_path": None,
    }


def test_summary_cache_recomputes_only_edited_leaf_and_ancestors(rig: _E0Rig) -> None:
    """Two lineage versions: one edited leaf misses; its sibling cache-hits."""
    summary_calls: list[str] = []

    def route(prompt: str, response_type: str) -> dict[str, object]:
        if response_type == "SkeletonCheckResponse":
            return {"verdict": "coherent"}
        if response_type == "RoleClassificationResponse":
            return {"assignments": []}
        path = (
            "0"
            if response_type == "RootSummaryPlacementResponse"
            else prompt.split("Section path: ", 1)[1].splitlines()[0]
        )
        summary_calls.append(path)
        edited = "EDITED" in prompt or "revised" in prompt
        if response_type == "RootSummaryPlacementResponse":
            return {
                "summary": (
                    "Revised field report." if edited else "Original field report."
                ),
                "placement_path": "/field-research/erosion/",
            }
        if path == "0.0.1":
            return {
                "summary": (
                    "Recommendations revised."
                    if edited
                    else "Original recommendations."
                )
            }
        if path == "0.0":
            return {
                "summary": (
                    "Field report revised." if edited else "Original field report."
                )
            }
        return {"summary": "Stable findings."}

    provider = FakeModelProvider(generate_router=route)
    worker = _structure_worker(rig, provider, summary_model="summary/cache-proof")

    first = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="watched_directory",
        source_ref="reports/erosion.md",
        upload=DocumentUpload(
            filename="erosion.md",
            mime="text/markdown",
            content=_STRUCTURED_SOURCE.encode("utf-8"),
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref="v1",
        sync_cycle_id=None,
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert (
        worker.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.STRUCTURE,
            lane=ProcessingLane.STEADY,
        ).outcome
        is RunResultOutcome.SUCCEEDED
    )
    assert set(summary_calls[:2]) == {"0.0.0", "0.0.1"}
    assert summary_calls[2:] == ["0.0", "0"]

    summary_calls.clear()
    edited_source = _STRUCTURED_SOURCE.replace(
        "Publish the dataset.", "Publish the EDITED dataset."
    )
    second = rig.ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="watched_directory",
        source_ref="reports/erosion.md",
        upload=DocumentUpload(
            filename="erosion.md",
            mime="text/markdown",
            content=edited_source.encode("utf-8"),
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref="v2",
        sync_cycle_id=None,
    )
    assert second.doc_id == first.doc_id
    assert second.version_id != first.version_id
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    assert (
        worker.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.STRUCTURE,
            lane=ProcessingLane.STEADY,
        ).outcome
        is RunResultOutcome.SUCCEEDED
    )

    assert summary_calls == ["0.0.1", "0.0", "0"]
    rows = rig.row(
        sql="SELECT count(*) AS generations,"
        " count(*) FILTER (WHERE summary_version IS NOT NULL) AS complete"
        " FROM document_structure_generations WHERE doc_id = :doc_id",
        params={"doc_id": first.doc_id},
    )
    assert rows == {"generations": 2, "complete": 2}


def test_complete_runs_with_different_outputs_keep_first_generation_truth(
    rig: _E0Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Input/seat identity collides even when two full providers disagree."""

    def provider(marker: str) -> FakeModelProvider:
        def route(prompt: str, response_type: str) -> dict[str, object]:
            if response_type == "SkeletonCheckResponse":
                return {"verdict": "coherent"}
            if response_type == "RoleClassificationResponse":
                return {"assignments": []}
            if response_type == "RootSummaryPlacementResponse":
                return {
                    "summary": f"{marker} root summary.",
                    "placement_path": f"/field-research/{marker}/",
                }
            path = prompt.split("Section path: ", 1)[1].splitlines()[0]
            return {"summary": f"{marker} summary for {path}."}

        return FakeModelProvider(generate_router=route)

    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="identity.md",
            mime="text/markdown",
            content=_STRUCTURED_SOURCE.encode("utf-8"),
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    representation = rig.row(
        sql="SELECT representation_id FROM document_representations"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    representation_id = representation["representation_id"]
    work = _structure_work(
        version_id=ingested.version_id,
        representation_id=representation_id,  # type: ignore[arg-type]
        content_hash=ingested.content_hash,
    )
    first_handler = StructureHandler(
        catalog=rig.catalog,
        artifact_store=rig.artifact_store,
        model_provider=provider("first"),
        settings=StructurerSettings(min_blocks_for_llm=3),
        summary_settings=SummarySettings(model="summary/identity-proof"),
    )
    first_handler.handle(work=work, meter=NoopCostMeter())
    first_current = rig.row(
        sql="SELECT current_structure_generation_id, pageindex_uri"
        " FROM document_representations"
        " WHERE representation_id = :representation_id",
        params={"representation_id": representation_id},
    )
    first_generation_id = first_current["current_structure_generation_id"]

    # Simulate two attempts that both observed no generation, with the first
    # attempt's PostgreSQL commit surviving but its sidecar write missing.
    rig.artifact_store.purge_objects(
        keys=(ObjectKey(str(first_current["pageindex_uri"])),), prefixes=()
    )
    monkeypatch.setattr(
        rig.catalog, "current_section_tree", lambda *, representation_id: None
    )
    monkeypatch.setattr(rig.catalog, "summary_cache_sidecars", lambda *, doc_id: ())
    second_handler = StructureHandler(
        catalog=rig.catalog,
        artifact_store=rig.artifact_store,
        model_provider=provider("different"),
        settings=StructurerSettings(min_blocks_for_llm=3),
        summary_settings=SummarySettings(model="summary/identity-proof"),
    )
    second_handler.handle(work=work, meter=NoopCostMeter())

    rows = rig.row(
        sql="SELECT count(*) AS generations,"
        " min(structure_generation_id::text) AS generation_id"
        " FROM document_structure_generations"
        " WHERE representation_id = :representation_id",
        params={"representation_id": representation_id},
    )
    assert rows == {"generations": 1, "generation_id": str(first_generation_id)}
    with rig.engine.connect() as connection:
        summaries = connection.execute(
            text(
                "SELECT summary FROM document_sections"
                " WHERE structure_generation_id = :generation_id"
                " ORDER BY ordinal"
            ),
            {"generation_id": first_generation_id},
        ).scalars()
        assert all(str(summary).startswith("first ") for summary in summaries)
    repaired_sidecar = json.loads(
        rig.artifact_store.read_bytes(
            key=ObjectKey(str(first_current["pageindex_uri"]))
        )
    )
    assert repaired_sidecar["structure_generation_id"] == str(first_generation_id)
    assert all(
        str(section["summary"]).startswith("first ")
        for section in repaired_sidecar["sections"]
    )


def test_identical_handler_replay_rewrites_missing_sidecar_without_calls(
    rig: _E0Rig,
) -> None:
    """A same-seat retry replays the first generation's stored output."""
    provider = FakeModelProvider(
        generate_payloads={
            "SkeletonCheckResponse": {"verdict": "coherent"},
            "RoleClassificationResponse": {"assignments": []},
            "SectionSummaryResponse": {"summary": "Replay section summary."},
            "RootSummaryPlacementResponse": {
                "summary": "Replay root summary.",
                "placement_path": "/field-research/replay/",
            },
        }
    )
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="replay.md",
            mime="text/markdown",
            content=_STRUCTURED_SOURCE.encode("utf-8"),
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    representation = rig.row(
        sql="SELECT representation_id FROM document_representations"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    representation_id = representation["representation_id"]
    handler = StructureHandler(
        catalog=rig.catalog,
        artifact_store=rig.artifact_store,
        model_provider=provider,
        settings=StructurerSettings(min_blocks_for_llm=3),
        summary_settings=SummarySettings(model="summary/replay-proof"),
    )
    work = _structure_work(
        version_id=ingested.version_id,
        representation_id=representation_id,  # type: ignore[arg-type]
        content_hash=ingested.content_hash,
    )
    handler.handle(work=work, meter=NoopCostMeter())
    current = rig.row(
        sql="SELECT current_structure_generation_id, pageindex_uri"
        " FROM document_representations"
        " WHERE representation_id = :representation_id",
        params={"representation_id": representation_id},
    )
    first_generation_id = current["current_structure_generation_id"]
    first_call_count = len(provider.generated_requests)
    sidecar_key = ObjectKey(str(current["pageindex_uri"]))
    rig.artifact_store.purge_objects(keys=(sidecar_key,), prefixes=())

    handler.handle(work=work, meter=NoopCostMeter())

    assert len(provider.generated_requests) == first_call_count
    after = rig.row(
        sql="SELECT current_structure_generation_id,"
        " (SELECT count(*) FROM document_structure_generations"
        "  WHERE representation_id = :representation_id) AS generations"
        " FROM document_representations"
        " WHERE representation_id = :representation_id",
        params={"representation_id": representation_id},
    )
    assert after == {
        "current_structure_generation_id": first_generation_id,
        "generations": 1,
    }
    replayed_sidecar = json.loads(rig.artifact_store.read_bytes(key=sidecar_key))
    assert replayed_sidecar["structure_generation_id"] == str(first_generation_id)
    assert all(section["summary_cache_key"] for section in replayed_sidecar["sections"])


def test_degraded_sidecar_repairs_only_failed_branch_and_ancestors(rig: _E0Rig) -> None:
    """A failed mid-tree node preserves and later reuses its independent peers."""
    source = "\n\n".join(
        (
            "# Broken branch",
            "Broken branch preamble.",
            "## Successful child",
            "Successful child body.",
            "# Healthy sibling",
            "Healthy sibling body.",
        )
    )
    first_calls: list[str] = []

    def failing_route(prompt: str, response_type: str) -> dict[str, object]:
        if response_type == "SkeletonCheckResponse":
            return {"verdict": "coherent"}
        if response_type == "RoleClassificationResponse":
            return {"assignments": []}
        path = (
            "0"
            if response_type == "RootSummaryPlacementResponse"
            else prompt.split("Section path: ", 1)[1].splitlines()[0]
        )
        first_calls.append(path)
        if path == "0.0":
            raise ProviderCallError("only the branch summary fails")
        if response_type == "RootSummaryPlacementResponse":
            return {"summary": "Unexpected root.", "placement_path": "/unexpected/"}
        return {"summary": f"Stable summary for {path}."}

    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="partial.md", mime="text/markdown", content=source.encode("utf-8")
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    first_worker = _structure_worker(
        rig,
        FakeModelProvider(generate_router=failing_route),
        summary_model="summary/repair-proof",
    )
    assert (
        first_worker.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.STRUCTURE,
            lane=ProcessingLane.STEADY,
        ).outcome
        is RunResultOutcome.SUCCEEDED
    )
    representation = rig.row(
        sql="SELECT representation_id, current_structure_generation_id,"
        " pageindex_uri FROM document_representations"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    degraded_generation_id = representation["current_structure_generation_id"]
    with rig.engine.connect() as connection:
        degraded_rows = (
            connection.execute(
                text(
                    "SELECT node_path, summary, placement_path"
                    " FROM document_sections"
                    " WHERE structure_generation_id = :generation_id"
                    " ORDER BY ordinal"
                ),
                {"generation_id": degraded_generation_id},
            )
            .mappings()
            .all()
        )
        degraded_slots = (
            connection.execute(
                text(
                    "SELECT summary_version, placement_version"
                    " FROM document_structure_generations"
                    " WHERE structure_generation_id = :generation_id"
                ),
                {"generation_id": degraded_generation_id},
            )
            .mappings()
            .one()
        )
    by_path = {row["node_path"]: row for row in degraded_rows}
    assert first_calls[0] == "0.0.0"
    assert set(first_calls[1:]) == {"0.0", "0.1"}
    assert by_path["0.0.0"]["summary"] == "Stable summary for 0.0.0."
    assert by_path["0.1"]["summary"] == "Stable summary for 0.1."
    assert by_path["0.0"]["summary"] is None
    assert by_path["0"]["summary"] is None
    assert all(row["placement_path"] is None for row in degraded_rows)
    assert dict(degraded_slots) == {"summary_version": None, "placement_version": None}
    degraded_sidecar = json.loads(
        rig.artifact_store.read_bytes(
            key=ObjectKey(str(representation["pageindex_uri"]))
        )
    )
    degraded_sidecar_by_path = {
        section["node_path"]: section for section in degraded_sidecar["sections"]
    }
    assert degraded_sidecar["generations"]["summary"] is None
    assert degraded_sidecar["generations"]["placement"] is None
    assert degraded_sidecar_by_path["0.0"]["summary"] is None
    assert degraded_sidecar_by_path["0"]["summary"] is None
    assert degraded_sidecar_by_path["0.0.0"]["summary_cache_key"]
    assert degraded_sidecar_by_path["0.1"]["summary_cache_key"]

    repair_calls: list[str] = []

    def healthy_route(prompt: str, response_type: str) -> dict[str, object]:
        path = (
            "0"
            if response_type == "RootSummaryPlacementResponse"
            else prompt.split("Section path: ", 1)[1].splitlines()[0]
        )
        repair_calls.append(path)
        if response_type == "RootSummaryPlacementResponse":
            return {
                "summary": "Repaired root summary.",
                "placement_path": "/field-research/repaired/",
            }
        return {"summary": f"Repaired summary for {path}."}

    StructureHandler(
        catalog=rig.catalog,
        artifact_store=rig.artifact_store,
        model_provider=FakeModelProvider(generate_router=healthy_route),
        settings=StructurerSettings(min_blocks_for_llm=3),
        summary_settings=SummarySettings(model="summary/repair-proof"),
    ).handle(
        work=_structure_work(
            version_id=ingested.version_id,
            representation_id=representation["representation_id"],  # type: ignore[arg-type]
            content_hash=ingested.content_hash,
        ),
        meter=NoopCostMeter(),
    )

    assert repair_calls == ["0.0", "0"]
    repaired = rig.row(
        sql="SELECT r.current_structure_generation_id, g.summary_version,"
        " g.placement_version, s.summary, s.placement_path,"
        " (SELECT count(*) FROM document_structure_generations"
        "  WHERE representation_id = r.representation_id) AS generations"
        " FROM document_representations r"
        " JOIN document_structure_generations g"
        " ON g.structure_generation_id = r.current_structure_generation_id"
        " JOIN document_sections s"
        " ON s.structure_generation_id = g.structure_generation_id"
        " AND s.node_path = '0'"
        " WHERE r.representation_id = :representation_id",
        params={"representation_id": representation["representation_id"]},
    )
    assert repaired["current_structure_generation_id"] != degraded_generation_id
    assert repaired["summary_version"] is not None
    assert repaired["placement_version"] is not None
    assert repaired["summary"] == "Repaired root summary."
    assert repaired["placement_path"] == "/field-research/repaired/"
    assert repaired["generations"] == 2


def test_summary_seat_swap_copies_skeleton_and_moves_pointer(
    rig: _E0Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A D70 swap mints summary/placement only; parser/check/roles are replayed."""

    def provider(marker: str) -> FakeModelProvider:
        def route(prompt: str, response_type: str) -> dict[str, object]:
            if response_type == "SkeletonCheckResponse":
                return {"verdict": "coherent"}
            if response_type == "RoleClassificationResponse":
                return {"assignments": []}
            if response_type == "RootSummaryPlacementResponse":
                return {
                    "summary": f"{marker} root summary.",
                    "placement_path": f"/field-research/{marker}/",
                }
            path = prompt.split("Section path: ", 1)[1].splitlines()[0]
            return {"summary": f"{marker} summary for {path}."}

        return FakeModelProvider(generate_router=route)

    first_provider = provider("alpha")
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="survey.md",
            mime="text/markdown",
            content=_STRUCTURED_SOURCE.encode("utf-8"),
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    first_worker = _structure_worker(
        rig, first_provider, summary_model="summary/model-alpha"
    )
    assert (
        first_worker.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.STRUCTURE,
            lane=ProcessingLane.STEADY,
        ).outcome
        is RunResultOutcome.SUCCEEDED
    )
    representation = rig.row(
        sql="SELECT representation_id, current_structure_generation_id"
        " FROM document_representations WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    first_generation = representation["current_structure_generation_id"]

    def parser_must_not_run(**kwargs: object) -> object:
        del kwargs
        raise AssertionError("summary-seat swap re-parsed the representation")

    monkeypatch.setattr(
        "rememberstack.workers.e0.parse_heading_skeleton", parser_must_not_run
    )
    second_provider = provider("beta")
    StructureHandler(
        catalog=rig.catalog,
        artifact_store=rig.artifact_store,
        model_provider=second_provider,
        settings=StructurerSettings(min_blocks_for_llm=3),
        summary_settings=SummarySettings(model="summary/model-beta"),
    ).handle(
        work=ClaimedWork(
            processing_id=uuid4(),
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.DOCUMENT_VERSION,
            target_id=ingested.version_id,
            stage=PipelineStage.STRUCTURE,
            component_version=E0_STRUCTURE_VERSION,
            content_hash=ingested.content_hash,
            lane=ProcessingLane.STEADY,
            attempt=1,
            payload={
                "version_id": str(ingested.version_id),
                "representation_id": str(representation["representation_id"]),
            },
        ),
        meter=NoopCostMeter(),
    )

    with rig.engine.connect() as connection:
        generations = (
            connection.execute(
                text(
                    "SELECT structure_generation_id, skeleton_version,"
                    " skeleton_hash, skeleton_producer_family,"
                    " skeleton_check_version, roles_version, summary_version,"
                    " placement_version, selecting_check_id, route_tag::text,"
                    " candidate_skeleton_hash, stats_version, stats"
                    " FROM document_structure_generations"
                    " WHERE representation_id = :representation_id"
                    " ORDER BY created_at, structure_generation_id"
                ),
                {"representation_id": representation["representation_id"]},
            )
            .mappings()
            .all()
        )
        section_rows = (
            connection.execute(
                text(
                    "SELECT structure_generation_id, node_path, title,"
                    " role::text AS role, block_start, block_end, char_start,"
                    " char_end, ordinal, heading_level, normalized_title, summary,"
                    " placement_path FROM document_sections"
                    " WHERE representation_id = :representation_id"
                    " ORDER BY structure_generation_id, ordinal"
                ),
                {"representation_id": representation["representation_id"]},
            )
            .mappings()
            .all()
        )
        current = connection.execute(
            text(
                "SELECT current_structure_generation_id"
                " FROM document_representations"
                " WHERE representation_id = :representation_id"
            ),
            {"representation_id": representation["representation_id"]},
        ).scalar_one()

    assert len(generations) == 2
    assert generations[0]["structure_generation_id"] == first_generation
    assert generations[1]["structure_generation_id"] == current
    assert current != first_generation
    unchanged_generation_fields = (
        "skeleton_version",
        "skeleton_hash",
        "skeleton_producer_family",
        "skeleton_check_version",
        "roles_version",
        "selecting_check_id",
        "route_tag",
        "candidate_skeleton_hash",
        "stats_version",
        "stats",
    )
    assert {key: generations[0][key] for key in unchanged_generation_fields} == {
        key: generations[1][key] for key in unchanged_generation_fields
    }
    assert generations[0]["summary_version"] != generations[1]["summary_version"]
    assert generations[0]["placement_version"] != generations[1]["placement_version"]

    by_generation: dict[object, list[dict[str, object]]] = {}
    for row in section_rows:
        by_generation.setdefault(row["structure_generation_id"], []).append(dict(row))
    first_sections = by_generation[first_generation]
    second_sections = by_generation[current]
    skeleton_role_fields = (
        "node_path",
        "title",
        "role",
        "block_start",
        "block_end",
        "char_start",
        "char_end",
        "ordinal",
        "heading_level",
        "normalized_title",
    )
    assert [
        {key: row[key] for key in skeleton_role_fields} for row in first_sections
    ] == [{key: row[key] for key in skeleton_role_fields} for row in second_sections]
    assert {str(row["summary"]) for row in first_sections} != {
        str(row["summary"]) for row in second_sections
    }
    assert second_sections[0]["placement_path"] == "/field-research/beta/"
    consumed = ChunkCatalog(engine=rig.engine).chunk_source(
        representation_id=representation["representation_id"]  # type: ignore[arg-type]
    )
    assert [section.summary for section in consumed.sections] == [
        row["summary"] for row in second_sections
    ]
    assert not {row["summary"] for row in first_sections}.intersection(
        section.summary for section in consumed.sections
    )
    assert not any(
        request.model != "summary/model-beta"
        for request in second_provider.generated_requests
    )


def test_retried_tree_write_returns_the_first_attempts_truth(rig: _E0Rig) -> None:
    """Codex review: a retry whose (fresher) LLM proposal differs must not
    win — rows keep the first tree, the catalog returns it, and the sidecar
    is derived from that persisted truth."""
    ingested = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="report.md",
            mime="text/markdown",
            content=_STRUCTURED_SOURCE.encode("utf-8"),
        ),
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.SUCCEEDED
    representation = rig.row(
        sql="SELECT representation_id FROM document_representations"
        " WHERE version_id = :version_id",
        params={"version_id": ingested.version_id},
    )
    representation_id = representation["representation_id"]
    generation_id = uuid4()
    stats = SkeletonStats(
        stats_version="test",
        section_count=0,
        duplicate_title_ratio=None,
        max_title_multiplicity=None,
        sibling_duplicate_ratio=None,
        level_jump_count=None,
        numbering_coverage=None,
        numbering_inversions=None,
        numbering_scheme_switches=None,
        tiny_section_ratio=None,
        zero_direct_body_ratio=None,
        oversized_leaf_ratio=None,
        heading_density=None,
        title_length_p50=None,
        title_length_p95=None,
        long_title_ratio=None,
        low_letter_ratio=None,
        empty_title_ratio=None,
        max_sibling_fanout=None,
    )

    def _record(title: str) -> SectionTreeRecord:
        return SectionTreeRecord(
            deployment_id=_DEPLOYMENT_ID,
            doc_id=ingested.doc_id,
            version_id=ingested.version_id,
            representation_id=representation_id,  # type: ignore[arg-type]
            structure_generation_id=generation_id,
            sections=(
                SnappedSection(
                    node_path="0",
                    parent_path=None,
                    title=title,
                    role="body",
                    block_start=0,
                    block_end=8,
                    char_start=0,
                    char_end=len(_STRUCTURED_SOURCE),
                    summary="",
                    ordinal=0,
                    normalized_title=title,
                ),
            ),
            placement_path=f"/{title}/",
            structurer_name="pageindex_llm",
            structurer_version="test-structurer",
            skeleton_version="test-skeleton",
            skeleton_hash="first-hash",
            skeleton_producer_family="N/A",
            skeleton_check_version=None,
            roles_version="test-role",
            selecting_check_id=None,
            route_tag=StructureRouteTag.LEGACY,
            candidate_skeleton_hash="first-hash",
            stats_version="test",
            stats=stats,
            pageindex_uri="test/pageindex.json",
        )

    first = rig.catalog.record_section_tree(record=_record("first"))
    retry_input = _record("second")
    retry_input = retry_input.model_copy(
        update={
            "sections": (
                *retry_input.sections,
                SnappedSection(
                    node_path="0.0",
                    parent_path="0",
                    title="retry-only child",
                    role="body",
                    block_start=1,
                    block_end=8,
                    char_start=1,
                    char_end=len(_STRUCTURED_SOURCE),
                    summary="",
                    ordinal=1,
                    heading_level=1,
                    normalized_title="retry-only child",
                ),
            ),
            "skeleton_hash": "retry-hash",
            "candidate_skeleton_hash": "retry-hash",
        }
    )
    retry = rig.catalog.record_section_tree(record=retry_input)
    assert first.sections[0].title == "first"
    assert [section.title for section in retry.sections] == ["first"]
    assert retry.placement_path == "/first/"
    assert retry.skeleton_hash == "first-hash"


@pytest.mark.parametrize("tombstone", ["version", "lineage", "content"])
def test_resume_does_not_release_deleted_or_purged_sources(
    rig: _E0Rig, tombstone: str
) -> None:
    """A new converter never resurrects explicitly removed originals."""
    version = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="removed.jpg", mime="image/jpeg", content=_JPEG_BYTES
        ),
    )
    statements = {
        "version": "UPDATE document_versions SET deleted_at=now() WHERE version_id=:id",
        "lineage": "UPDATE documents SET deleted_at=now() WHERE doc_id=(SELECT doc_id FROM document_versions WHERE version_id=:id)",
        "content": "UPDATE content_objects SET purged_at=now() WHERE (deployment_id,content_hash)=(SELECT deployment_id,content_hash FROM document_versions WHERE version_id=:id)",
    }
    with rig.engine.begin() as connection:
        connection.execute(text(statements[tombstone]), {"id": version.version_id})
    assert version.mime is not None
    assert (
        rig.ledger.resume_no_route(
            deployment_id=_DEPLOYMENT_ID, routable_mimes={str(version.mime)}
        )
        == ()
    )
    assert rig.run(stage=PipelineStage.CONVERT) is RunResultOutcome.NO_WORK


class _FlakyObjectStore(LocalFSObjectStore):
    """LocalFSObjectStore that injects one transient ObjectStoreUnavailableError."""

    def __init__(
        self,
        *,
        root: Path,
        fail_after_write_once: bool = False,
        fail_purge_once: bool = False,
    ) -> None:
        super().__init__(root=root)
        self._fail_after_write_once = fail_after_write_once
        self._fail_purge_once = fail_purge_once
        self.write_attempts = 0
        self.purge_attempts = 0

    def write_bytes(
        self, *, key: ObjectKey, content: bytes, storage_class: str
    ) -> None:
        self.write_attempts += 1
        super().write_bytes(key=key, content=content, storage_class=storage_class)
        if self._fail_after_write_once:
            self._fail_after_write_once = False
            raise ObjectStoreUnavailableError(
                operation="PutObject",
                cause_type="ClientError",
                provider_code="SlowDown",
                provider_status_code=503,
            )

    def purge_objects(
        self,
        *,
        keys: tuple[ObjectKey, ...],
        prefixes: tuple[ObjectKey, ...],
        before_write: Callable[[], None] | None = None,
        keep: tuple[ObjectKey, ...] = (),
    ) -> int:
        self.purge_attempts += 1
        if self._fail_purge_once:
            self._fail_purge_once = False
            raise ObjectStoreUnavailableError(
                operation="DeleteObject",
                cause_type="ClientError",
                provider_code="ServiceUnavailable",
                provider_status_code=503,
            )
        return super().purge_objects(
            keys=keys, prefixes=prefixes, before_write=before_write, keep=keep
        )


def _e0_row_counts(engine: Engine) -> dict[str, int]:
    """Count rows across all E0 ingest tables to verify zero duplicate rows."""
    tables = ("documents", "document_versions", "content_objects", "processing_state")
    with engine.connect() as connection:
        return {
            table: int(
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
            )
            for table in tables
        }


def test_upload_ingestor_retry_after_write_bytes_unavailable(
    database_engine: Engine, tmp_path: Path
) -> None:
    """D165 §6: write_bytes lands bytes then raises once; retry gives created=True with no duplicates."""
    raw = _FlakyObjectStore(
        root=tmp_path / "raw-write-retry", fail_after_write_once=True
    )
    ingestor = UploadIngestor(
        catalog=DocumentCatalog(engine=database_engine),
        raw_store=raw,
        admission=ForgetCatalog(engine=database_engine),
        routable_mimes=frozenset({"text/markdown"}),
    )
    body = _MARKDOWN_SOURCE.encode()
    upload = DocumentUpload(filename="report.md", mime="text/markdown", content=body)

    with pytest.raises(ObjectStoreUnavailableError) as raised:
        ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="drive",
            source_ref="doc-write-retry",
            upload=upload,
            versioning_mode="snapshot",
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )
    assert raised.value.operation == "PutObject"
    # Bytes landed in the object store, but no spine rows were committed yet.
    landed_keys = list(raw.iter_keys(prefix=""))
    assert len(landed_keys) == 1
    assert raw.read_bytes(key=landed_keys[0]) == body
    assert _e0_row_counts(database_engine) == {
        "documents": 0,
        "document_versions": 0,
        "content_objects": 0,
        "processing_state": 0,
    }

    # Retrying tolerates ObjectAlreadyExistsError and commits cleanly.
    retried = ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="drive",
        source_ref="doc-write-retry",
        upload=upload,
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    assert retried.created is True
    assert raw.write_attempts == 2
    assert _e0_row_counts(database_engine) == {
        "documents": 1,
        "document_versions": 1,
        "content_objects": 1,
        "processing_state": 1,
    }
    assert list(raw.iter_keys(prefix="")) == landed_keys
    assert raw.read_bytes(key=landed_keys[0]) == body


def test_a_redundant_copy_is_discarded_durably_and_never_fails_the_ingest(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D165 §6: the receipt answers; the discard item survives a failed delete."""
    raw = _FlakyObjectStore(root=tmp_path / "raw-purge-retry", fail_purge_once=True)
    catalog = DocumentCatalog(engine=database_engine)
    ingestor = UploadIngestor(
        catalog=catalog,
        raw_store=raw,
        admission=ForgetCatalog(engine=database_engine),
        routable_mimes=frozenset({"text/markdown"}),
    )
    body = _MARKDOWN_SOURCE.encode()
    upload = DocumentUpload(filename="report.md", mime="text/markdown", content=body)

    def observe(source_ref: str) -> IngestedVersion:
        return ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="drive",
            source_ref=source_ref,
            upload=upload,
            versioning_mode="snapshot",
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )

    # First lineage establishes the kept raw key for this content_hash.
    assert observe("doc-kept").created is True
    kept_keys = list(raw.iter_keys(prefix=""))
    assert len(kept_keys) == 1

    # A second lineage that lost the first-write race writes its own copy.
    lookup = catalog.raw_object_key
    misses = iter([None])
    monkeypatch.setattr(
        catalog, "raw_object_key", lambda **kwargs: next(misses, lookup(**kwargs))
    )
    second = observe("doc-second")
    assert second.created is True
    assert raw.purge_attempts == 0  # the request deletes nothing
    counts = _e0_row_counts(database_engine)
    assert (counts["documents"], counts["document_versions"]) == (2, 2)
    assert counts["content_objects"] == 1
    redundant = [key for key in raw.iter_keys(prefix="") if key not in kept_keys]
    assert len(redundant) == 1
    assert discard_items(engine=database_engine) == [
        ("pending", second.content_hash, redundant[0].root)
    ]

    # The item's first attempt meets an outage and is retried later.
    assert run_discards(
        engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID
    ) == [RunResultOutcome.RETRY_SCHEDULED]
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET not_before = now()"
                " WHERE stage = 'discard_object'"
            )
        )
    assert run_discards(
        engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID
    ) == [RunResultOutcome.SUCCEEDED]
    assert list(raw.iter_keys(prefix="")) == kept_keys
    assert raw.read_bytes(key=kept_keys[0]) == body

    # An identical retry is the D55 no-op and touches no store.
    writes = raw.write_attempts
    retried = observe("doc-second")
    assert retried.created is False
    assert (retried.doc_id, retried.version_id) == (second.doc_id, second.version_id)
    assert raw.write_attempts == writes
    assert [status for status, _, _ in discard_items(engine=database_engine)] == [
        "succeeded"
    ]


def test_a_refused_original_is_discarded_and_its_key_never_kept(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D165 §6.3: a refusal after the write records a discard item; the retry
    writes a fresh key, because a discarded key is never made a kept object."""
    raw = LocalFSObjectStore(root=tmp_path / "raw-refused")
    ingestor = UploadIngestor(
        catalog=DocumentCatalog(engine=database_engine),
        raw_store=raw,
        admission=ForgetCatalog(engine=database_engine),
        routable_mimes=frozenset({"text/markdown"}),
    )
    first_body = _MARKDOWN_SOURCE.encode()
    second_body = first_body + b"\nRevised.\n"

    def observe(body: bytes, version_key: str) -> IngestedVersion:
        return ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="drive",
            source_ref="doc-keyed",
            upload=DocumentUpload(
                filename="report.md",
                mime="text/markdown",
                content=body,
                version_key=version_key,
            ),
            versioning_mode="snapshot",
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )

    first = observe(first_body, "k1")
    second_hash = hashlib.sha256(second_body).hexdigest()
    refused_key = ObjectKey(f"{first.doc_id}/{second_hash}/original.md")
    # Refused before any write: a resend of a refused request writes nothing.
    with pytest.raises(VersionKeyConflictError):
        observe(second_body, "k1")
    with pytest.raises(FileNotFoundError):
        raw.read_bytes(key=refused_key)
    assert discard_items(engine=database_engine) == []
    # A writer that takes the key between that check and registration makes
    # registration refuse it, after the original was written.
    with monkeypatch.context() as race:
        race.setattr(DocumentCatalog, "check_registration", lambda self, **_: None)
        with pytest.raises(VersionKeyConflictError):
            observe(second_body, "k1")
    assert raw.read_bytes(key=refused_key) == second_body
    assert discard_items(engine=database_engine) == [
        ("pending", second_hash, refused_key.root)
    ]

    second = observe(second_body, "k2")
    assert second.created is True
    with database_engine.connect() as connection:
        kept = connection.execute(
            text("SELECT raw_uri FROM content_objects WHERE content_hash = :h"),
            {"h": second_hash},
        ).scalar_one()
    assert kept != refused_key.root
    assert kept.startswith(f"{first.doc_id}/{second_hash}/")
    assert run_discards(
        engine=database_engine, raw_store=raw, deployment_id=_DEPLOYMENT_ID
    ) == [RunResultOutcome.SUCCEEDED]
    with pytest.raises(FileNotFoundError):
        raw.read_bytes(key=refused_key)
    assert raw.read_bytes(key=ObjectKey(kept)) == second_body


@pytest.mark.parametrize("race", ["retired", "discarded"])
def test_registration_starts_over_when_the_lookup_was_overtaken(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, race: str
) -> None:
    """D165 §6.2/§6.3: a stale lookup costs another round, never a lost original.

    ``retired``: the content looked kept, so nothing was written, but no live
    row keeps it by registration (a forget retired it): E0 writes and
    registers again. ``discarded``: the key looked clean, but an item for it
    committed before registration: E0 records a new item for what it wrote
    and registers a fresh key.
    """
    raw = LocalFSObjectStore(root=tmp_path / f"raw-{race}")
    catalog = DocumentCatalog(engine=database_engine)
    ingestor = UploadIngestor(
        catalog=catalog,
        raw_store=raw,
        admission=ForgetCatalog(engine=database_engine),
        routable_mimes=frozenset({"text/markdown"}),
    )
    body = f"# Raced {race}\n".encode()
    content_hash = hashlib.sha256(body).hexdigest()
    doc_id = ingestor._admission.lineage_doc_id(  # noqa: SLF001
        deployment_id=_DEPLOYMENT_ID, source_kind="drive", source_ref=f"doc-{race}"
    )
    base = f"{doc_id}/{content_hash}/original.md"
    if race == "retired":
        lookup = catalog.raw_object_key
        stale = iter(["elsewhere/original.md"])
        monkeypatch.setattr(
            catalog, "raw_object_key", lambda **kw: next(stale, lookup(**kw))
        )
    else:
        assert catalog.record_discard(
            deployment_id=_DEPLOYMENT_ID, key=base, content_hash=content_hash
        )
        discarded = catalog.discarded_keys
        misses = iter([frozenset[str]()])
        monkeypatch.setattr(
            catalog, "discarded_keys", lambda **kw: next(misses, discarded(**kw))
        )

    version = ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="drive",
        source_ref=f"doc-{race}",
        upload=DocumentUpload(filename="raced.md", mime="text/markdown", content=body),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )

    assert version.created is True
    with database_engine.connect() as connection:
        kept = connection.execute(
            text("SELECT raw_uri FROM content_objects WHERE content_hash = :h"),
            {"h": content_hash},
        ).scalar_one()
    assert raw.read_bytes(key=ObjectKey(kept)) == body
    items = discard_items(engine=database_engine)
    if race == "retired":
        assert kept == base
        assert items == []
    else:
        assert kept != base and kept.startswith(f"{doc_id}/{content_hash}/")
        # What this request wrote there gets a new item; the earlier waiting
        # one is superseded.
        assert items == [
            ("succeeded", content_hash, None),
            ("pending", content_hash, base),
        ]


def test_a_period_conflict_is_refused_before_the_write(
    database_engine: Engine, tmp_path: Path
) -> None:
    """D165 §6.2: a resent request holding another version's start writes nothing."""
    raw = LocalFSObjectStore(root=tmp_path / "raw-period")
    ingestor = UploadIngestor(
        catalog=DocumentCatalog(engine=database_engine),
        raw_store=raw,
        admission=ForgetCatalog(engine=database_engine),
        routable_mimes=frozenset({"text/markdown"}),
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)

    def observe(body: bytes) -> IngestedVersion:
        return ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="drive",
            source_ref="doc-period",
            upload=DocumentUpload(
                filename="policy.md",
                mime="text/markdown",
                content=body,
                effective_from=start,
            ),
            versioning_mode="snapshot",
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )

    first = observe(b"# Policy\n\nFirst text.\n")
    keys = list(raw.iter_keys(prefix=""))
    assert observe(b"# Policy\n\nFirst text.\n").created is False  # same holder
    for _ in range(2):
        with pytest.raises(EffectivePeriodConflictError) as refused:
            observe(b"# Policy\n\nSecond text.\n")
        assert refused.value.version_id == first.version_id
    assert list(raw.iter_keys(prefix="")) == keys
    assert discard_items(engine=database_engine) == []
    # A new living lineage cannot take a period either: refused before writing.
    with pytest.raises(EffectiveTimeNotSupportedError):
        ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="drive",
            source_ref="doc-living",
            upload=DocumentUpload(
                filename="wiki.md",
                mime="text/markdown",
                content=b"# Wiki\n",
                effective_from=start,
            ),
            versioning_mode="living",
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )
    assert list(raw.iter_keys(prefix="")) == keys
    assert discard_items(engine=database_engine) == []
