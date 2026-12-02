"""PostgreSQL acceptance for the managed meter: measure in convert, park, release."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
from pathlib import Path
from typing import cast
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from alembic import command
from alembic.config import Config
import httpx
from pydantic import SecretStr
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from rememberstack.adapters.converters.pdf import PdfConverter
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.core import ConversionRouter
from rememberstack.core import Converter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07B
from rememberstack.core.metering import normalized_character_count
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import ConversionResult
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import FileHints
from rememberstack.model import ObjectKey
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import RunResultOutcome
from rememberstack.model.metering import ManagedDispatchAuthorization
from rememberstack.model.metering import ManagedDocumentVersionOutcome
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurement
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.metering import MeasurementReceipt
from rememberstack.model.metering import MeterAdmissionResult
from rememberstack.model.metering import MeterReceiptConflict
from rememberstack.model.metering import MeterReceiptUnauthorized
from rememberstack.model.metering import MeterReceiptUnavailable
from rememberstack.model.metering import OutcomeReceipt
from rememberstack.ports.metering import MeterReceiptPort
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.managed_metering import ManagedMeterCatalog
from rememberstack.spine.managed_metering import MeterDrainResult
from rememberstack.spine.readiness import PipelineReadinessCatalog
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import ConvertHandler
from rememberstack.workers import e0
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from tests.adapters.test_document_family_converters import _pdf
from tests.adapters.test_mistral_ocr import _converter as _ocr_converter
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("90000000-0000-0000-0000-000000000045")
_ORG_ID = UUID("a0000000-0000-0000-0000-000000000045")
_PROJECT_ID = UUID("b0000000-0000-0000-0000-000000000045")


class AllowIngest:
    """Permit test ingress after the production D74 call site is exercised."""

    def guard_ingest(self, **kwargs: object) -> None:
        """Accept the already bounded synthetic fixture."""
        del kwargs

    def lineage_doc_id(
        self, *, deployment_id: UUID, source_kind: str, source_ref: str
    ) -> UUID:
        """The base derivation: no lineage of this identity was forgotten."""
        return uuid5(
            NAMESPACE_URL, f"rememberstack:{source_kind}:{deployment_id}:{source_ref}"
        )


@dataclass(frozen=True, slots=True)
class FakeStage:
    """Minimal terminal stage shape consumed by the meter catalog."""

    status: str
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class FakeVersion:
    """Minimal version readiness shape consumed by the meter catalog."""

    ready: bool
    stages: tuple[FakeStage, ...]


@dataclass(frozen=True, slots=True)
class FakeReport:
    """Minimal readiness report shape consumed by the meter catalog."""

    versions: tuple[FakeVersion, ...]


class ControlledReadiness:
    """Keep versions pending until the test explicitly marks them complete."""

    def __init__(self) -> None:
        """Start with no ready versions."""
        self.ready: set[UUID] = set()
        self.stage_status: dict[UUID, str] = {}

    def inspect(self, *, version_ids: tuple[UUID, ...], **kwargs: object) -> FakeReport:
        """Return exact completion state for the requested single version."""
        del kwargs
        version_id = version_ids[0]
        is_ready = version_id in self.ready
        status = self.stage_status.get(
            version_id, "succeeded" if is_ready else "pending"
        )
        return FakeReport(
            versions=(
                FakeVersion(
                    ready=is_ready,
                    stages=(
                        FakeStage(
                            status=status,
                            finished_at=(
                                datetime(2026, 9, 2, 2, tzinfo=timezone.utc)
                                if status in {"succeeded", "failed", "dead_letter"}
                                else None
                            ),
                        ),
                    ),
                ),
            )
        )


class ControlledReceipts(MeterReceiptPort):
    """Record wire receipts and provide stable deployment admission decisions."""

    def __init__(self) -> None:
        """Start approved, with an opt-in one-shot parking decision."""
        self.park_next = False
        self.conflict_next = False
        self.fail_next: Exception | None = None
        self.fail_outcome_next: Exception | None = None
        self.measurements: list[ManagedIngestMeasurement] = []
        self.outcomes: list[ManagedDocumentVersionOutcome] = []
        self.v4_measurements: list[ManagedIngestMeasurementV4] = []
        self.v4_outcome_attempts: list[ManagedDocumentVersionOutcomeV4] = []
        self.omit_v4_proof = False
        self.expire_v4_proof = False
        self.holds: dict[UUID, tuple[UUID, UUID]] = {}

    def admit_measurement(
        self, *, measurement: MeasurementReceipt
    ) -> MeterAdmissionResult:
        """Return one-shot parked or an idempotent two-hold approval."""
        if isinstance(measurement, ManagedIngestMeasurementV4):
            self.v4_measurements.append(measurement)
        else:
            self.measurements.append(measurement)
        if self.fail_next is not None:
            error, self.fail_next = self.fail_next, None
            raise error
        if self.conflict_next:
            self.conflict_next = False
            raise MeterReceiptConflict("synthetic changed receipt")
        if self.park_next:
            self.park_next = False
            return MeterAdmissionResult(
                decision="parked", reason_code="INSUFFICIENT_BALANCE"
            )
        processing, storage = self.holds.setdefault(
            measurement.measurement_id, (uuid4(), uuid4())
        )
        authorization = None
        if (
            isinstance(measurement, ManagedIngestMeasurementV4)
            and not self.omit_v4_proof
        ):
            authorization = ManagedDispatchAuthorization(
                quote_id=uuid5(NAMESPACE_URL, f"quote:{measurement.measurement_id}"),
                quote_digest="a" * 64,
                measurement_digest=v4_receipt_digest(receipt=measurement),
                dispatch_expires_at=datetime.now(timezone.utc)
                + timedelta(minutes=-5 if self.expire_v4_proof else 5),
            )
        return MeterAdmissionResult(
            decision="approved",
            processing_hold_id=processing,
            storage_growth_hold_id=storage,
            dispatch_authorization=authorization,
        )

    def acknowledge_outcome(self, *, outcome: OutcomeReceipt) -> None:
        """Capture the terminal receipt as the durable remote acknowledgement."""
        if isinstance(outcome, ManagedDocumentVersionOutcomeV4):
            self.v4_outcome_attempts.append(outcome)
        if self.fail_outcome_next is not None:
            error, self.fail_outcome_next = self.fail_outcome_next, None
            raise error
        if isinstance(outcome, ManagedDocumentVersionOutcome):
            self.outcomes.append(outcome)


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Migrate an isolated PostgreSQL database to the managed-metering head."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for SQL proofs")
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
def bootstrapped(database_engine: Engine) -> None:
    """Reset and bootstrap the exact deployment used by each proof."""
    with database_engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE deployments CASCADE"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="managed-metering",
            name="Managed metering",
            default_language="en",
            raw_bucket="mem://raw",
            artifacts_bucket="mem://artifacts",
            corpusfs_bucket="mem://corpusfs",
        )
    )


def _work_count(*, engine: Engine, version_id: UUID) -> int:
    """Count convert work for one version without relying on queue delivery."""
    with engine.connect() as connection:
        return int(
            connection.execute(
                text(
                    "SELECT count(*) FROM processing_state "
                    "WHERE target_id = :version_id AND stage::text = 'convert'"
                ),
                {"version_id": version_id},
            ).scalar_one()
        )


def _convert_row(*, engine: Engine, version_id: UUID) -> dict[str, object]:
    """The version's convert work row: its status and defer reason."""
    with engine.connect() as connection:
        return dict(
            connection.execute(
                text(
                    "SELECT status::text AS status, defer_reason::text AS defer_reason,"
                    " attempts FROM processing_state"
                    " WHERE target_id = :version_id AND stage::text = 'convert'"
                ),
                {"version_id": version_id},
            )
            .mappings()
            .one()
        )


def _measurement(*, engine: Engine, version_id: UUID) -> dict[str, object] | None:
    """The version's measurement row, or None."""
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT cost_class, native_quantity, unit, format_family,"
                    " canonical_source_bytes, processing_profile_id, delivery_state"
                    " FROM managed_ingest_measurements WHERE version_id = :version_id"
                ),
                {"version_id": version_id},
            )
            .mappings()
            .one_or_none()
        )
    return None if row is None else dict(row)


def _structure_count(*, engine: Engine, version_id: UUID) -> int:
    """Count structure work chained for one version."""
    with engine.connect() as connection:
        return int(
            connection.execute(
                text(
                    "SELECT count(*) FROM processing_state "
                    "WHERE target_id = :version_id AND stage::text = 'structure'"
                ),
                {"version_id": version_id},
            ).scalar_one()
        )


def _due(*, engine: Engine) -> None:
    """Make every backed-off measurement and outcome check due now."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET next_attempt_at = NULL,"
                " outcome_next_attempt_at = NULL"
            )
        )
        connection.execute(
            text("UPDATE managed_ingest_outcomes SET next_attempt_at = NULL")
        )


_SCOPE = ManagedMeterScope(
    org_id=_ORG_ID,
    project_id=_PROJECT_ID,
    identity_key=SecretStr("umc_mik_abcdefghijklmnopqrstuvwxyz0123456789ABCD"),
)
_V4_SCOPE = ManagedMeterScope(
    org_id=_SCOPE.org_id,
    project_id=_SCOPE.project_id,
    identity_key=_SCOPE.identity_key,
    pdf_token_profile=ManagedPdfMeterProfile(
        max_source_bytes=100_000,
        max_pages=3,
        max_tokens_per_page=32,
        max_ocr_response_bytes=1_000_000,
    ),
)


class FakePdf:
    """A ``pdf`` route that counts pages and records when it is asked to OCR."""

    def __init__(self, *, pages: int = 3) -> None:
        """Start with no OCR calls."""
        self.pages = pages
        self.ocr_calls = 0

    @property
    def name(self) -> str:
        """The PDF route name."""
        return "pdf"

    @property
    def version(self) -> str:
        """A fixed test version."""
        return "fake-pdf-v1"

    def count_pages(self, *, content: bytes) -> int:
        """The page count, without OCR."""
        del content
        return self.pages

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """The 'OCR' reading; counted so a test can prove it waited."""
        del content, mime
        self.ocr_calls += 1
        return MarkdownPassthroughConverter().convert(
            content=b"# Scanned\n\nocr text", mime="text/markdown"
        )


class UrlPdf(FakePdf):
    """A managed test route that would use presigned reads in legacy mode."""

    accepts_url = True
    url_ttl_s = 60

    def convert_from_url(
        self, *, url: str, size: int, mime: str, hints: FileHints
    ) -> ConversionResult:
        del url, size, hints
        return self.convert(content=b"", mime=mime)


class PresignedFixtureStore(LocalFSObjectStore):
    """A fixture supporting the legacy presign path without network access."""

    def presign_get(self, *, key: ObjectKey, ttl_s: int) -> str:
        del key, ttl_s
        return "https://source.example.test/fixture.pdf"


_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00\x00"
    b"\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)
"""A valid 1x1 PNG, so content detection accepts the declared ``image/png``."""


class FakeImage:
    """An ``image_ocr_description`` route that counts its (provider) calls."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.calls = 0

    @property
    def name(self) -> str:
        """The OCR+description route name."""
        return "image_ocr_description"

    @property
    def version(self) -> str:
        """A fixed test version."""
        return "fake-image-v1"

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """The 'OCR and description' reading; counted so a test can prove it waited."""
        del content, mime
        self.calls += 1
        return MarkdownPassthroughConverter().convert(
            content=b"## Visible text (OCR)\n\nhello", mime="text/markdown"
        )


class NamedConverter:
    """A passthrough reading under another route name."""

    def __init__(self, *, name: str) -> None:
        """Bind the route name."""
        self._name = name
        self.calls = 0

    @property
    def name(self) -> str:
        """The route name under test."""
        return self._name

    @property
    def version(self) -> str:
        """A fixed test version."""
        return "named-v1"

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Read the bytes as Markdown."""
        del mime
        self.calls += 1
        return MarkdownPassthroughConverter().convert(
            content=content, mime="text/markdown"
        )


@dataclass
class Rig:
    """A metered deployment: ingest, the convert worker and the meter drain."""

    engine: Engine
    receipts: ControlledReceipts
    readiness: ControlledReadiness
    raw_store: LocalFSObjectStore
    ingestor: UploadIngestor
    meter: ManagedMeterCatalog
    worker: Worker
    ledger: WorkLedger

    def convert(self) -> RunResultOutcome:
        """Run one convert attempt."""
        return self.worker.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.CONVERT,
            lane=ProcessingLane.STEADY,
        ).outcome

    def upload(self, *, name: str, mime: str, content: bytes) -> UUID:
        """Ingest one file and return its version."""
        return self.ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(filename=name, mime=mime, content=content),
        ).version_id


def _rig(
    *,
    engine: Engine,
    tmp_path: Path,
    routes: dict[str, Converter],
    scope: ManagedMeterScope = _SCOPE,
    raw_store: LocalFSObjectStore | None = None,
) -> Rig:
    """Compose a metered deployment over the real SQL spine."""
    receipts = ControlledReceipts()
    readiness = ControlledReadiness()
    raw_store = raw_store or LocalFSObjectStore(root=tmp_path / "raw")
    catalog = DocumentCatalog(engine=engine)
    ledger = WorkLedger(engine=engine, settings=WorkLedgerSettings())
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.CONVERT,
        handler=ConvertHandler(
            catalog=catalog,
            raw_store=raw_store,
            artifact_store=LocalFSObjectStore(root=tmp_path / "artifacts"),
            router=ConversionRouter(routes=routes),
            meter_scope=scope,
        ),
    )
    return Rig(
        engine=engine,
        receipts=receipts,
        readiness=readiness,
        raw_store=raw_store,
        ingestor=UploadIngestor(
            catalog=catalog,
            raw_store=raw_store,
            admission=AllowIngest(),
            routable_mimes=frozenset(routes),
            meter_scope=scope,
        ),
        meter=ManagedMeterCatalog(
            engine=engine,
            receipts=receipts,
            readiness=cast(PipelineReadinessCatalog, readiness),
        ),
        worker=Worker(ledger=ledger, registry=registry),
        ledger=ledger,
    )


def _version_status(*, engine: Engine, version_id: UUID) -> str:
    """Read the durable pre-dispatch version state."""
    with engine.connect() as connection:
        return str(
            connection.execute(
                text("SELECT status::text FROM document_versions WHERE version_id=:id"),
                {"id": version_id},
            ).scalar_one()
        )


def test_text_is_read_measured_and_parked_until_both_holds_exist(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Read locally, count document.md, park; approval chains structure once."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    content = b"hello  world\n\nagain"
    version = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(filename="first.txt", mime="text/plain", content=content),
    )
    assert version.created is True and version.processing_admission == "pending"
    assert _version_status(engine=database_engine, version_id=version.version_id) == (
        "converting"
    )
    source = DocumentCatalog(engine=database_engine).convert_source(
        version_id=version.version_id
    )
    assert rig.raw_store.read_bytes(key=ObjectKey(source.raw_uri)) == content

    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    row = _convert_row(engine=database_engine, version_id=version.version_id)
    assert row == {"status": "pending", "defer_reason": "admission", "attempts": 0}
    measured = _measurement(engine=database_engine, version_id=version.version_id)
    assert measured is not None
    assert measured["cost_class"] == "doc-text"
    assert measured["unit"] == "normalized_character"
    assert measured["native_quantity"] == normalized_character_count(
        text=MarkdownPassthroughConverter()
        .convert(content=content, mime="text/plain")
        .document_md
    )
    assert measured["canonical_source_bytes"] == len(content)
    assert measured["processing_profile_id"] == "doc-text-standard-v1"
    assert _structure_count(engine=database_engine, version_id=version.version_id) == 0
    assert rig.convert() is RunResultOutcome.NO_WORK

    rig.receipts.park_next = True
    assert rig.meter.drain_once().measurements_parked == 1
    assert _convert_row(engine=database_engine, version_id=version.version_id)[
        "defer_reason"
    ] == ("admission")
    _due(engine=database_engine)
    assert rig.meter.drain_once().measurements_accepted == 1
    assert (
        _convert_row(engine=database_engine, version_id=version.version_id)[
            "defer_reason"
        ]
        is None
    )
    sent = rig.receipts.measurements[-1]
    assert (sent.cost_class, sent.unit, sent.format_family) == (
        "doc-text",
        "normalized_character",
        "text",
    )

    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert _structure_count(engine=database_engine, version_id=version.version_id) == 1

    rig.readiness.ready.add(version.version_id)
    _due(engine=database_engine)
    succeeded = rig.meter.drain_once()
    assert succeeded.outcomes_created == 1 and succeeded.outcomes_accepted == 1
    assert rig.receipts.outcomes[-1].outcome == "succeeded"
    assert rig.receipts.outcomes[-1].version_commit_sequence == 1

    again = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(filename="again.txt", mime="text/plain", content=content),
    )
    assert again.created is False
    assert rig.meter.drain_once() == MeterDrainResult()
    assert len(rig.receipts.measurements) == 2


def test_approval_resumes_the_saved_legacy_conversion(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version_id = rig.upload(name="legacy.txt", mime="text/plain", content=b"hello")
    with monkeypatch.context() as legacy:
        legacy.setattr(e0, "BLOCKIZER_VERSION", BLOCKIZER_VERSION_07B)
        assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert _convert_row(engine=database_engine, version_id=version_id)["attempts"] == 0

    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert _structure_count(engine=database_engine, version_id=version_id) == 1
    with database_engine.connect() as connection:
        saved = connection.execute(
            text(
                "SELECT blockizer_version FROM document_representations WHERE version_id = :id"
            ),
            {"id": version_id},
        ).scalar_one()
    assert saved == BLOCKIZER_VERSION_07B


def test_a_pdf_is_counted_before_ocr_and_ocr_waits_for_approval(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Every PDF page is one doc-scan unit, counted from the page tree first."""
    pdf = FakePdf(pages=3)
    rig = _rig(
        engine=database_engine, tmp_path=tmp_path, routes={"application/pdf": pdf}
    )
    content = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF"
    version_id = rig.upload(name="scan.pdf", mime="application/pdf", content=content)
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert pdf.ocr_calls == 0
    measured = _measurement(engine=database_engine, version_id=version_id)
    assert measured is not None
    assert (measured["cost_class"], measured["native_quantity"], measured["unit"]) == (
        "doc-scan",
        3,
        "page",
    )
    assert measured["processing_profile_id"] == "doc-scan-standard-v1"
    assert measured["format_family"] == "pdf"
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert pdf.ocr_calls == 1
    assert _structure_count(engine=database_engine, version_id=version_id) == 1


def test_v4_exact_text_waits_for_quote_and_replays_immutable_terminal(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    payload = "before <|endoftext|>\n\t<|endofprompt|> after".encode()
    version_id = rig.upload(name="input.txt", mime="text/plain", content=payload)
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert not tuple((tmp_path / "artifacts").iterdir())
    assert _structure_count(engine=database_engine, version_id=version_id) == 0
    rig.receipts.park_next = True
    assert rig.meter.drain_once().measurements_parked == 1
    assert rig.convert() is RunResultOutcome.NO_WORK
    _due(engine=database_engine)
    assert rig.meter.drain_once().measurements_accepted == 1
    first, replay = rig.receipts.v4_measurements
    assert first == replay
    assert first.measured_tokens == 16
    assert first.source_quantity is None
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert _structure_count(engine=database_engine, version_id=version_id) == 1
    rig.readiness.ready.add(version_id)
    rig.receipts.fail_outcome_next = MeterReceiptUnavailable("test retry")
    _due(engine=database_engine)
    assert rig.meter.drain_once().outcomes_created == 1
    _due(engine=database_engine)
    assert rig.meter.drain_once().outcomes_accepted == 1
    terminal, repeated = rig.receipts.v4_outcome_attempts
    assert terminal == repeated
    assert terminal.measurement_digest == v4_receipt_digest(receipt=first)
    assert terminal.final_tokens == 16
    assert terminal.completed_pages is None
    assert (
        rig.upload(name="again.txt", mime="text/plain", content=payload) == version_id
    )
    assert rig.convert() is RunResultOutcome.NO_WORK
    assert rig.meter.drain_once() == MeterDrainResult()


def test_v4_terminal_reads_conversion_proof_committed_during_readiness(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version_id = rig.upload(name="input.txt", mime="text/plain", content=b"hello world")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    inspect = rig.readiness.inspect

    def finish_during_inspection(
        *, version_ids: tuple[UUID, ...], **details: object
    ) -> FakeReport:
        assert rig.convert() is RunResultOutcome.SUCCEEDED
        rig.readiness.ready.add(version_id)
        return inspect(version_ids=version_ids, **details)

    monkeypatch.setattr(rig.readiness, "inspect", finish_during_inspection)
    assert rig.meter.drain_once().outcomes_accepted == 1
    (outcome,) = rig.receipts.v4_outcome_attempts
    assert outcome.outcome == "succeeded"
    assert outcome.final_tokens == 2


def test_v4_migration_round_trips_v3_and_refuses_to_drop_v4(
    database_engine: Engine, tmp_path: Path
) -> None:
    routes: dict[str, Converter] = {"text/plain": MarkdownPassthroughConverter()}
    legacy = _rig(engine=database_engine, tmp_path=tmp_path, routes=routes)
    old_version = legacy.upload(
        name="old.txt", mime="text/plain", content=b"old content"
    )
    assert legacy.convert() is RunResultOutcome.ADMISSION_PARKED
    assert legacy.meter.drain_once().measurements_accepted == 1
    assert legacy.convert() is RunResultOutcome.SUCCEEDED
    legacy.readiness.ready.add(old_version)
    _due(engine=database_engine)
    assert legacy.meter.drain_once().outcomes_accepted == 1
    (original,) = legacy.receipts.outcomes

    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", load_database_settings().sqlalchemy_url())
    command.downgrade(config=config, revision="p9_61_0082")
    command.upgrade(config=config, revision="head")
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_outcomes SET delivery_state='pending', accepted_at=NULL "
                "WHERE measurement_id=:id"
            ),
            {"id": original.measurement_id},
        )
    assert legacy.meter.drain_once().outcomes_accepted == 1
    assert legacy.receipts.outcomes == [original, original]

    current = _rig(
        engine=database_engine, tmp_path=tmp_path, routes=routes, scope=_V4_SCOPE
    )
    current.upload(name="current.txt", mime="text/plain", content=b"current content")
    assert current.convert() is RunResultOutcome.ADMISSION_PARKED
    with pytest.raises(DBAPIError, match="downgrade would discard v4 meter evidence"):
        command.downgrade(config=config, revision="p9_61_0082")
    assert current.meter.drain_once().measurements_accepted == 1


def test_v4_conflicting_conversion_proof_fails_without_a_retry(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version_id = rig.upload(name="input.txt", mime="text/plain", content=b"hello world")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET v4_final_tokens=3 WHERE version_id=:id"
            ),
            {"id": version_id},
        )
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert rig.convert() is RunResultOutcome.NO_WORK
    assert rig.meter.drain_once().outcomes_accepted == 1
    (outcome,) = rig.receipts.v4_outcome_attempts
    assert outcome.outcome == "failed"
    assert outcome.final_tokens is None


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        pytest.param(("", ""), 0, id="blank"),
        pytest.param(("", "invoice"), 1, id="sparse"),
        pytest.param(("alpha " * 20, "beta " * 30), 50, id="dense"),
        pytest.param(("", "alpha " * 65), None, id="over-ceiling"),
        pytest.param(("", None), None, id="missing-markdown"),
    ],
)
def test_v4_pdf_reads_every_accepted_page_including_text_layers(
    database_engine: Engine,
    tmp_path: Path,
    markdown: tuple[str, str | None],
    expected: int | None,
) -> None:
    source = _pdf(pages=["Text layer must still go to OCR", None])
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        wire = json.loads(request.content)
        calls.append(
            base64.b64decode(wire["document"]["document_url"].split(",", 1)[1])
        )
        # Reverse provider order. The billing reading uses ascending page index.
        return httpx.Response(
            200,
            json={
                "pages": [
                    (
                        {"index": index, "markdown": body}
                        if body is not None
                        else {"index": index}
                    )
                    for index, body in reversed(tuple(enumerate(markdown)))
                ]
            },
        )

    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={
            "application/pdf": PdfConverter(
                ocr=_ocr_converter(
                    httpx.MockTransport(handle),
                    managed_pdf_profile=_V4_SCOPE.pdf_token_profile,
                )
            )
        },
    )
    version_id = rig.upload(name="input.pdf", mime="application/pdf", content=source)
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert calls == []
    assert rig.meter.drain_once().measurements_accepted == 1
    (receipt,) = rig.receipts.v4_measurements
    assert (receipt.source_unit, receipt.source_quantity, receipt.max_tokens) == (
        "page",
        2,
        64,
    )
    assert receipt.measured_tokens is None
    assert rig.convert() is (
        RunResultOutcome.DEAD_LETTERED
        if expected is None
        else RunResultOutcome.SUCCEEDED
    )
    assert calls == [source]
    assert _structure_count(engine=database_engine, version_id=version_id) == (
        expected is not None
    )
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert rig.meter.drain_once().outcomes_accepted == 1
    (terminal,) = rig.receipts.v4_outcome_attempts
    assert terminal.measurement_digest == v4_receipt_digest(receipt=receipt)
    assert terminal.final_tokens == expected
    assert terminal.outcome == ("failed" if expected is None else "succeeded")
    assert terminal.completed_pages == (None if expected is None else 2)


@pytest.mark.parametrize(
    "missing", [True, False], ids=["missing-quote", "expired-dispatch"]
)
def test_v4_pdf_holds_alone_or_expired_quote_cannot_dispatch(
    database_engine: Engine, tmp_path: Path, missing: bool
) -> None:
    pdf = FakePdf(pages=2)
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"application/pdf": pdf},
    )
    version_id = rig.upload(
        name="input.pdf", mime="application/pdf", content=_pdf(pages=[None, None])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    rig.receipts.omit_v4_proof = missing
    rig.receipts.expire_v4_proof = not missing
    assert rig.meter.drain_once().measurements_accepted == (0 if missing else 1)
    assert rig.convert() is (
        RunResultOutcome.NO_WORK if missing else RunResultOutcome.DEAD_LETTERED
    )
    assert pdf.ocr_calls == 0
    assert _structure_count(engine=database_engine, version_id=version_id) == 0


def test_v4_approval_cannot_dispatch_through_legacy_url_route(
    database_engine: Engine, tmp_path: Path
) -> None:
    pdf = UrlPdf(pages=2)
    routes: dict[str, Converter] = {"application/pdf": pdf}
    store = PresignedFixtureStore(root=tmp_path / "raw")
    current = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes=routes,
        scope=_V4_SCOPE,
        raw_store=store,
    )
    version_id = current.upload(
        name="input.pdf", mime="application/pdf", content=_pdf(pages=[None, None])
    )
    assert current.convert() is RunResultOutcome.ADMISSION_PARKED
    assert current.meter.drain_once().measurements_accepted == 1
    legacy = _rig(
        engine=database_engine, tmp_path=tmp_path, routes=routes, raw_store=store
    )
    assert legacy.convert() is RunResultOutcome.DEAD_LETTERED
    assert pdf.ocr_calls == 0
    assert _structure_count(engine=database_engine, version_id=version_id) == 0


def test_an_image_is_measured_before_its_provider_calls(
    database_engine: Engine, tmp_path: Path
) -> None:
    """An OCR+description image is one ``image`` unit, recorded before either lane."""
    vision = FakeImage()
    rig = _rig(engine=database_engine, tmp_path=tmp_path, routes={"image/png": vision})
    version_id = rig.upload(name="photo.png", mime="image/png", content=_PNG)
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert vision.calls == 0
    measured = _measurement(engine=database_engine, version_id=version_id)
    assert measured is not None
    assert (measured["cost_class"], measured["native_quantity"], measured["unit"]) == (
        "image",
        1,
        "image",
    )
    assert measured["processing_profile_id"] == "image-standard-v1"
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert vision.calls == 1


def test_a_card_is_free_and_an_unmetered_route_is_refused(
    database_engine: Engine, tmp_path: Path
) -> None:
    """A card sends no measurement; a provider route without a class never runs."""
    vision = NamedConverter(name="mistral_ocr")
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes={"text/plain": NamedConverter(name="card"), "image/png": vision},
    )
    card = rig.upload(name="notes.txt", mime="text/plain", content=b"carded")
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert _measurement(engine=database_engine, version_id=card) is None
    assert _structure_count(engine=database_engine, version_id=card) == 1

    image = rig.upload(
        name="photo.png", mime="image/png", content=b"\x89PNG\r\n\x1a\nimage"
    )
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert vision.calls == 0
    assert _measurement(engine=database_engine, version_id=image) is None
    assert _version_status(engine=database_engine, version_id=image) == "failed"


def test_an_approval_that_wins_the_race_with_the_park_releases_the_claim(
    database_engine: Engine, tmp_path: Path
) -> None:
    """The park reads the approval under the lock it takes, so work never strands."""
    from rememberstack.model import ClaimedWork
    from rememberstack.model.metering import ManagedMeasurementDraft

    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version_id = rig.upload(name="race.txt", mime="text/plain", content=b"race")
    claimed = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.CONVERT,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(claimed, ClaimedWork)
    catalog = DocumentCatalog(engine=database_engine)
    source = catalog.convert_source(version_id=version_id)
    catalog.record_measurement(
        draft=ManagedMeasurementDraft(
            measurement_id=uuid4(),
            ingest_attempt_id="race",
            org_id=_ORG_ID,
            project_id=_PROJECT_ID,
            format_family="text",
            cost_class="doc-text",
            native_quantity=4,
            canonical_source_bytes=4,
            classifier_version="test",
            measurement_algorithm_version="test",
            processing_profile_id="doc-text-standard-v1",
            measured_at=datetime.now(timezone.utc),
            identity_key=_SCOPE.identity_key,
        ),
        deployment_id=_DEPLOYMENT_ID,
        doc_id=source.doc_id,
        version_id=version_id,
        convert_component_version=claimed.component_version,
        lane="steady",
    )
    assert rig.meter.drain_once().measurements_accepted == 1
    rig.ledger.park_for_admission(
        processing_id=claimed.processing_id, attempt=claimed.attempt
    )
    assert _convert_row(engine=database_engine, version_id=version_id) == {
        "status": "pending",
        "defer_reason": None,
        "attempts": 0,
    }


def test_failed_forgotten_and_conflicting_measurements(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Terminal failure and forgetting report failed; a conflict quarantines."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    retried = rig.upload(name="retried.txt", mime="text/plain", content=b"retry")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    rig.readiness.stage_status[retried] = "failed"
    assert rig.meter.drain_once().outcomes_created == 0
    rig.readiness.stage_status[retried] = "dead_letter"
    _due(engine=database_engine)
    terminal = rig.meter.drain_once()
    assert terminal.outcomes_created == 1 and terminal.outcomes_accepted == 1
    assert rig.receipts.outcomes[-1].outcome == "failed"
    assert rig.receipts.outcomes[-1].reason_code == "pipeline_terminal_failure"

    forgotten = rig.upload(name="forgotten.txt", mime="text/plain", content=b"forget")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET status = 'deleted' WHERE version_id = :v"
            ),
            {"v": forgotten},
        )
    result = rig.meter.drain_once()
    assert result.measurements_accepted == 1 and result.outcomes_accepted == 1
    assert rig.receipts.outcomes[-1].reason_code == "source_forgotten"

    with database_engine.connect() as connection:
        identities = (
            connection.execute(
                text(
                    "SELECT opaque_lineage_id, opaque_source_version_id, doc_id "
                    "FROM managed_ingest_measurements WHERE version_id = :v"
                ),
                {"v": retried},
            )
            .mappings()
            .one()
        )
    assert identities["opaque_lineage_id"] != str(
        uuid5(
            NAMESPACE_URL,
            f"rememberstack:meter-lineage:{_DEPLOYMENT_ID}:{identities['doc_id']}",
        )
    )
    assert identities["opaque_source_version_id"] != str(
        uuid5(
            NAMESPACE_URL,
            f"rememberstack:meter-source-version:{_DEPLOYMENT_ID}:{retried}",
        )
    )

    conflict = rig.upload(name="conflict.txt", mime="text/plain", content=b"conflict")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    rig.receipts.conflict_next = True
    assert rig.meter.drain_once().measurements_parked == 1
    measured = _measurement(engine=database_engine, version_id=conflict)
    assert measured is not None and measured["delivery_state"] == "quarantined"
    assert rig.meter.drain_once().measurements_parked == 0
    assert _convert_row(engine=database_engine, version_id=conflict)[
        "defer_reason"
    ] == ("admission")


def test_a_stored_object_is_metered_like_an_upload(
    database_engine: Engine, tmp_path: Path
) -> None:
    """D147: a directly uploaded object is read, measured and parked like ingest."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    content = b"stored  hello\n\nworld"
    key = ObjectKey("uploads/meteredmetered0001")
    rig.raw_store.write_bytes(key=key, content=content, storage_class="cold")
    version = rig.ingestor.ingest_stored(
        deployment_id=_DEPLOYMENT_ID,
        key=key,
        size=len(content),
        mime="text/plain",
        filename="stored.txt",
    )
    assert version.created is True and version.processing_admission == "pending"
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    measured = _measurement(engine=database_engine, version_id=version.version_id)
    assert measured is not None
    assert measured["canonical_source_bytes"] == len(content)
    assert rig.raw_store.read_bytes(key=key) == content


class _PresigningStore(LocalFSObjectStore):
    """A local store that lends objects by a fake URL (D147)."""

    def presign_get(self, *, key: ObjectKey, ttl_s: int) -> str:
        """A URL naming the key."""
        return f"https://raw.invalid/{key.root}?ttl={ttl_s}"


class FakeUrlPdf(FakePdf):
    """A by-URL ``pdf`` route: it counts and converts from the URL only."""

    accepts_url = True
    url_ttl_s = 60

    def __init__(self, *, pages: int = 5) -> None:
        """Record the URLs it was handed."""
        super().__init__(pages=pages)
        self.counted_urls: list[str] = []

    def count_pages(self, *, content: bytes) -> int:
        """Never used: the worker must not read a by-URL object."""
        raise AssertionError("a by-URL route was asked to count bytes")

    def count_pages_from_url(self, *, url: str, size: int) -> int:
        """Count from the URL."""
        del size
        self.counted_urls.append(url)
        return self.pages

    def convert_from_url(
        self, *, url: str, size: int, mime: str, hints: object
    ) -> ConversionResult:
        """The 'OCR' reading by URL."""
        del url, size, hints
        return self.convert(content=b"", mime=mime)


def test_a_by_url_pdf_is_counted_from_its_url(
    database_engine: Engine, tmp_path: Path
) -> None:
    """With a presigning store the worker never reads the PDF to count it."""
    pdf = FakeUrlPdf(pages=5)
    rig = _rig(
        engine=database_engine, tmp_path=tmp_path, routes={"application/pdf": pdf}
    )
    store = _PresigningStore(root=tmp_path / "raw")
    handler = ConvertHandler(
        catalog=DocumentCatalog(engine=database_engine),
        raw_store=store,
        artifact_store=LocalFSObjectStore(root=tmp_path / "artifacts"),
        router=ConversionRouter(routes={"application/pdf": pdf}),
        meter_scope=_SCOPE,
    )
    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.CONVERT, handler=handler)
    rig.worker = Worker(ledger=rig.ledger, registry=registry)
    version_id = rig.upload(
        name="big.pdf",
        mime="application/pdf",
        content=b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF",
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert len(pdf.counted_urls) == 1 and pdf.ocr_calls == 0
    measured = _measurement(engine=database_engine, version_id=version_id)
    assert measured is not None and measured["native_quantity"] == 5
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert pdf.ocr_calls == 1


def _coded(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """(level, error_code) of every engine WARNING+ record; uncoded is ``"-"``."""
    return [
        (record.levelname, record.__dict__.get("error_code", "-"))
        for record in caplog.records
        if record.name.startswith("rememberstack") and record.levelno >= 30
    ]


def test_refused_and_unavailable_receipts_are_coded_and_replay_continues(
    database_engine: Engine, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D158: a rejected credential is an ERROR, an outage a WARNING; both retry."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version = rig.upload(name="refused.txt", mime="text/plain", content=b"refused")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    with caplog.at_level("WARNING", logger="rememberstack"):
        rig.receipts.fail_next = MeterReceiptUnauthorized("credential rejected")
        assert rig.meter.drain_once().measurements_parked == 1
        _due(engine=database_engine)
        rig.receipts.fail_next = MeterReceiptUnavailable("control plane down")
        assert rig.meter.drain_once().measurements_parked == 1
        _due(engine=database_engine)
        assert rig.meter.drain_once().measurements_accepted == 1
        assert rig.convert() is RunResultOutcome.SUCCEEDED
        rig.readiness.stage_status[version] = "dead_letter"
        _due(engine=database_engine)
        injected: list[Exception] = [
            MeterReceiptUnauthorized("rejected"),
            MeterReceiptUnavailable("down"),
            MeterReceiptConflict("changed"),
        ]
        for error in injected:
            rig.receipts.fail_outcome_next = error
            assert rig.meter.drain_once().outcomes_accepted == 0
            _due(engine=database_engine)
        assert rig.meter.drain_once().outcomes_accepted == 1
    assert _coded(caplog) == [
        ("ERROR", "meter_receipt_unauthorized"),
        ("WARNING", "meter_receipt_retry"),
        ("ERROR", "meter_receipt_unauthorized"),
        ("WARNING", "meter_receipt_retry"),
        ("ERROR", "meter_receipt_conflict"),
    ]
    coded = [r for r in caplog.records if "error_code" in r.__dict__]
    assert all("measurement_id" in record.__dict__ for record in coded)
    # Each ERROR carries the original receipt exception.
    errors = [r for r in coded if r.levelname == "ERROR"]
    assert [r.exc_info[1] if r.exc_info else None for r in errors[1:]] == [
        injected[0],
        injected[2],
    ]
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1], MeterReceiptUnauthorized)
