"""PostgreSQL acceptance for the managed meter: measure in convert, park, release."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
from threading import Barrier
from threading import Event
import time
from typing import Any
from typing import cast
from typing import Never
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import psycopg
from pydantic import SecretStr
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from rememberstack.adapters.converters.pdf import PdfConverter
from rememberstack.adapters.openrouter import OpenRouterModelProvider
from rememberstack.adapters.openrouter import OpenRouterSettings
from rememberstack.adapters.postgres_p1 import PostgresP1Index
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.adapters.selfhost.managed_metering import ControlPlaneMeterReceipts
from rememberstack.adapters.testing import NoopCostMeter
from rememberstack.adapters.testing import RecordingProfileRefresher
from rememberstack.adapters.testing import RecordingTaskQueue
from rememberstack.core import chunker_version as packing_generation
from rememberstack.core import ChunkerParams
from rememberstack.core import ConversionRouter
from rememberstack.core import Converter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.core.blockizer import BLOCKIZER_VERSION_07B
from rememberstack.core.metering import canonical_cost_attestation
from rememberstack.core.metering import normalized_character_count
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import ClaimedWork
from rememberstack.model import ConversionResult
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EnqueueOutcome
from rememberstack.model import EnqueueWork
from rememberstack.model import FileHints
from rememberstack.model import ObjectKey
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingTarget
from rememberstack.model import ReadinessRequirements
from rememberstack.model import RunResultOutcome
from rememberstack.model import WorkNotRunningError
from rememberstack.model.metering import ManagedDispatchAuthorization
from rememberstack.model.metering import ManagedDocumentVersionOutcome
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurement
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.metering import ManagedPendingProcessingQuote
from rememberstack.model.metering import ManagedRetiredProcessingQuote
from rememberstack.model.metering import MeasurementReceipt
from rememberstack.model.metering import MeterAdmissionResult
from rememberstack.model.metering import MeterReceiptAwaitingCustody
from rememberstack.model.metering import MeterReceiptConflict
from rememberstack.model.metering import MeterReceiptUnauthorized
from rememberstack.model.metering import MeterReceiptUnavailable
from rememberstack.model.metering import OutcomeReceipt
from rememberstack.model.metering import ProviderCostAttestation
from rememberstack.model.provider_cost import bind_provider_dispatch
from rememberstack.model.provider_cost import issue_provider_call
from rememberstack.model.provider_cost import ProviderDispatchDenied
from rememberstack.model.provider_cost import SupplierTariff
from rememberstack.ports.metering import MeterReceiptPort
from rememberstack.profiles import SelfHostProfile
from rememberstack.profiles import SelfHostSettings
from rememberstack.profiles.selfhost import _provision_query_role_password
from rememberstack.spine import ChunkCatalog
from rememberstack.spine import ClaimCatalog
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import DocumentInventory
from rememberstack.spine import managed_metering
from rememberstack.spine import work_ledger
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.fact_adjudication import active_flush_version
from rememberstack.spine.fact_adjudication import FACT_NORMALIZER_VERSION
from rememberstack.spine.fact_adjudication import FactAdjudicationSettings
from rememberstack.spine.fact_adjudication import OBSERVATION_APPLICATION_VERSION
from rememberstack.spine.fact_adjudication import RELATION_APPLICATION_VERSION
from rememberstack.spine.fact_catalog import FactCatalog
from rememberstack.spine.forget import ForgetCatalog
from rememberstack.spine.lifecycle import LifecycleCatalog
from rememberstack.spine.managed_metering import ManagedMeterCatalog
from rememberstack.spine.managed_metering import MeterDrainResult
from rememberstack.spine.managed_metering import persist_managed_terminal_on
from rememberstack.spine.processing_layers import claims_boundary_on
from rememberstack.spine.processing_layers import facts_boundary_on
from rememberstack.spine.processing_layers import take_layer_fence_on
from rememberstack.spine.provider_cost import ApplicationQuoteEnded
from rememberstack.spine.provider_cost import attribute_application
from rememberstack.spine.provider_cost import bind_projection_source_on
from rememberstack.spine.provider_cost import dispatch_for_work
from rememberstack.spine.provider_cost import lock_projection_dependencies_on
from rememberstack.spine.provider_cost import operator_provider_work
from rememberstack.spine.provider_cost import ProjectionAuthorityChanged
from rememberstack.spine.provider_cost import register_reused_projection_dependencies_on
from rememberstack.spine.provider_cost import require_application_authority_on
from rememberstack.spine.provider_cost import SourceAuthorityBusy
from rememberstack.spine.readiness import PipelineReadinessCatalog
from rememberstack.spine.settings import load_database_settings
from rememberstack.surfaces import QueryEngine
from rememberstack.surfaces.http_api import build_api
from rememberstack.workers import AdjudicateObservationsHandler
from rememberstack.workers import ConvertHandler
from rememberstack.workers import e0
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from rememberstack.workers.base import ClaimNormalizeBarrier
from rememberstack.workers.base import EntityObsFlushBarrier
from rememberstack.workers.e1 import E1_EMBED_VERSION
from rememberstack.workers.forget import ForgetService
from rememberstack.workers.p1 import P1_EMBED_CLAIMS_VERSION
from rememberstack.workers.p1 import P1Settings
from rememberstack.workers.reconcile import RECONCILE_CLAIMS_VERSION
from rememberstack.workers.reconcile import RECONCILE_VERSION
from tests.adapters.test_document_family_converters import _pdf
from tests.adapters.test_mistral_ocr import _converter as _ocr_converter
from tests.database_reset import reset_database
from tests.fact_application_support import WriterCase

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
    stage: str = "convert"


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
        self.provider_cost_attempts: list[ProviderCostAttestation] = []
        self.fail_cost_next: Exception | None = None
        self.acked_outcomes: set[UUID] = set()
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
        self.acked_outcomes.add(outcome.measurement_id)

    def acknowledge_provider_cost(self, *, evidence: ProviderCostAttestation) -> None:
        assert evidence.measurement_id in self.acked_outcomes
        self.provider_cost_attempts.append(evidence)
        if self.fail_cost_next is not None:
            error, self.fail_cost_next = self.fail_cost_next, None
            raise error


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
        connection.execute(
            text("UPDATE managed_provider_cost_attestations SET next_attempt_at = NULL")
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
            deliver_provider_cost=lambda evidence: receipts.acknowledge_provider_cost(
                evidence=evidence
            ),
            readiness=cast(PipelineReadinessCatalog, readiness),
        ),
        worker=Worker(
            ledger=ledger,
            registry=registry,
            provider_dispatch=(
                (lambda work: dispatch_for_work(engine=engine, work=work))
                if scope.provider_cost_tariffs is not None
                else None
            ),
        ),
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


def test_v4_pending_quotes_match_each_exact_upload_on_both_polls(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Equal-size uploads expose distinct quotes and remain parked until approval."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    first, second = (
        rig.ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(filename=name, mime="text/plain", content=body),
        )
        for name, body in (("fox.txt", b"red fox"), ("dog.txt", b"cat dog"))
    )
    assert first.doc_id != second.doc_id and first.version_id != second.version_id
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    quote_ids: dict[str, UUID] = {}
    seen: list[ManagedIngestMeasurementV4] = []
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
    quote_sequence = 1

    def park(*, measurement: MeasurementReceipt) -> MeterAdmissionResult:
        """Return the quote issued for exactly this receipt's opaque version."""
        assert isinstance(measurement, ManagedIngestMeasurementV4)
        seen.append(measurement)
        return MeterAdmissionResult(
            decision="parked",
            reason_code="quote_acceptance_required",
            pending_processing_quote=ManagedPendingProcessingQuote(
                quote_id=quote_ids.setdefault(
                    measurement.opaque_source_version_id, uuid4()
                ),
                quote_digest="a" * 64,
                measurement_digest=v4_receipt_digest(receipt=measurement),
                quote_sequence=quote_sequence,
                expires_at=expires_at,
            ),
        )

    monkeypatch.setattr(rig.receipts, "admit_measurement", park)
    assert rig.meter.drain_once().measurements_parked == 2
    assert len({(m.canonical_source_bytes, m.measured_tokens) for m in seen}) == 1
    assert rig.convert() is RunResultOutcome.NO_WORK
    assert not tuple((tmp_path / "artifacts").iterdir())

    readiness = PipelineReadinessCatalog(
        engine=database_engine,
        expected_components={PipelineStage.CONVERT: e0.E0_CONVERT_VERSION},
    )
    inventory = DocumentInventory(engine=database_engine)
    require = ReadinessRequirements(pipeline=True, p1=False, live_graph=False, p3=False)
    request = {
        "version_ids": [str(first.version_id), str(second.version_id)],
        "require": require.model_dump(),
    }

    with TestClient(
        build_api(
            engine=cast(QueryEngine, object()),
            deployment_id=_DEPLOYMENT_ID,
            documents=inventory,
            pipeline_readiness=readiness,
        )
    ) as client:
        documents = client.get("/documents").json()["documents"]
        assert all("pending_processing_quote" not in doc["latest"] for doc in documents)
        versions = client.post("/readiness", json=request).json()["versions"]
        assert all("pending_processing_quote" not in version for version in versions)
        documents = client.get("/documents?include_pending_quote=true").json()[
            "documents"
        ]
        versions = client.post(
            "/readiness?include_pending_quote=true", json=request
        ).json()["versions"]

    doc_ids = {doc["latest"]["version_id"]: doc["doc_id"] for doc in documents}
    assert doc_ids == {
        str(first.version_id): str(first.doc_id),
        str(second.version_id): str(second.doc_id),
    }
    refs = {
        doc["latest"]["version_id"]: doc["latest"]["pending_processing_quote"]
        for doc in documents
    }
    assert refs == {
        version["version_id"]: version["pending_processing_quote"]
        for version in versions
    }
    with database_engine.connect() as connection:
        installed = connection.execute(
            text(
                "SELECT version_id, opaque_source_version_id FROM managed_ingest_measurements"
            )
        ).all()
    assert {version: UUID(ref["quote_id"]) for version, ref in refs.items()} == {
        str(version): quote_ids[opaque_version] for version, opaque_version in installed
    }
    assert all(
        set(ref) == {"quote_id", "quote_digest", "expires_at"} for ref in refs.values()
    )
    assert not inventory.list_documents(
        deployment_id=uuid4(), include_pending_quote=True
    ).documents

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET pending_quote_expires_at = statement_timestamp()"
            )
        )
    assert all(
        document.latest.pending_processing_quote is None
        for document in inventory.list_documents(
            deployment_id=_DEPLOYMENT_ID, include_pending_quote=True
        ).documents
    )
    quote_ids.clear()
    quote_sequence += 1
    _due(engine=database_engine)
    assert rig.meter.drain_once().measurements_parked == 2
    assert {UUID(ref["quote_id"]) for ref in refs.values()}.isdisjoint(
        quote_ids.values()
    )
    assert {
        document.latest.pending_processing_quote.quote_id
        for document in inventory.list_documents(
            deployment_id=_DEPLOYMENT_ID, include_pending_quote=True
        ).documents
        if document.latest.pending_processing_quote is not None
    } == set(quote_ids.values())


@pytest.mark.parametrize(
    "reply",
    [
        "unavailable",
        "expired",
        "wrong_digest",
        "rewritten_quote_digest",
        "rewritten_quote_expiry",
        "rewritten_quote_sequence",
        "rewritten_superseded_quote",
        "rewritten_stale_quote",
        "legacy",
        "older_quote",
        "expired_newer_first",
        "expired_newer_last",
        "refusal_first",
        "refusal_last",
        "first_quote_refusal_first",
        "first_quote_refusal_last",
        "older_refusal_last",
    ],
)
def test_v4_parallel_replay_keeps_the_latest_verified_quote(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    """A replay cannot block a newer quote or the refusal of that same quote."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    rig.upload(name="pending.txt", mime="text/plain", content=b"pending quote")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    before_id, after_id = uuid4(), uuid4()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    def parked(
        *, measurement: MeasurementReceipt, quote_id: UUID, expired: bool = False
    ) -> MeterAdmissionResult:
        """Create a valid reply against the supplied receipt."""
        assert isinstance(measurement, ManagedIngestMeasurementV4)
        expiry = (
            expires_at if quote_id == before_id else expires_at - timedelta(minutes=1)
        )
        if expired:
            expiry -= timedelta(minutes=10)
        return MeterAdmissionResult(
            decision="parked",
            reason_code="quote_acceptance_required",
            pending_processing_quote=ManagedPendingProcessingQuote(
                quote_id=quote_id,
                quote_digest="b" * 64,
                measurement_digest=v4_receipt_digest(receipt=measurement),
                quote_sequence=1 if quote_id == before_id else 2,
                expires_at=expiry,
            ),
        )

    monkeypatch.setattr(
        rig.receipts,
        "admit_measurement",
        lambda *, measurement: parked(
            measurement=measurement,
            quote_id=after_id if reply == "rewritten_stale_quote" else before_id,
        ),
    )
    if not reply.startswith("first_quote"):
        assert rig.meter.drain_once().measurements_parked == 1
    inventory = DocumentInventory(engine=database_engine)

    def visible_quote() -> UUID | None:
        """Read the exact association through the Document polling contract."""
        (document,) = inventory.list_documents(
            deployment_id=_DEPLOYMENT_ID, include_pending_quote=True
        ).documents
        quote = document.latest.pending_processing_quote
        if quote is not None and quote.quote_id == before_id:
            assert quote.quote_digest == "b" * 64
            assert quote.expires_at == expires_at
        return quote.quote_id if quote is not None else None

    first_started, replacement_started, release_replacement = Event(), Event(), Event()

    def refuse(*, measurement: MeasurementReceipt) -> MeterAdmissionResult:
        """Refuse the same frozen issuance offered by the first quote."""
        assert isinstance(measurement, ManagedIngestMeasurementV4)
        return MeterAdmissionResult(
            decision="parked",
            reason_code="INSUFFICIENT_BALANCE",
            retired_processing_quote=ManagedRetiredProcessingQuote(
                quote_id=before_id,
                measurement_digest=v4_receipt_digest(receipt=measurement),
                quote_sequence=1,
            ),
        )

    def replay(*, measurement: MeasurementReceipt) -> MeterAdmissionResult:
        """Complete the unverified reply before the parallel valid reply."""
        if first_started.is_set():
            replacement_started.set()
            assert release_replacement.wait(timeout=5)
            if reply.endswith("refusal_last"):
                return refuse(measurement=measurement)
            if reply.startswith("expired_newer"):
                return parked(
                    measurement=measurement,
                    quote_id=before_id if reply.endswith("first") else after_id,
                    expired=reply.endswith("last"),
                )
            if reply in {"rewritten_superseded_quote", "rewritten_stale_quote"}:
                previous = parked(measurement=measurement, quote_id=before_id)
                quote = previous.pending_processing_quote
                assert quote is not None
                return previous.model_copy(
                    update={
                        "pending_processing_quote": quote.model_copy(
                            update={"quote_sequence": 3, "quote_digest": "c" * 64}
                        )
                    }
                )
            return parked(
                measurement=measurement,
                quote_id=before_id if reply.endswith("refusal_first") else after_id,
            )
        first_started.set()
        assert replacement_started.wait(timeout=5)
        if reply == "unavailable":
            raise MeterReceiptUnavailable("synthetic transport failure")
        if reply.endswith("refusal_first"):
            return refuse(measurement=measurement)
        if reply in {"older_refusal_last", "rewritten_superseded_quote"}:
            return parked(measurement=measurement, quote_id=after_id)
        if reply == "expired_newer_first":
            return parked(measurement=measurement, quote_id=after_id, expired=True)
        previous = parked(measurement=measurement, quote_id=before_id)
        if reply in {
            "older_quote",
            "expired_newer_last",
            "rewritten_stale_quote",
        } or reply.endswith("refusal_last"):
            return previous
        quote = previous.pending_processing_quote
        assert quote is not None
        if reply == "legacy":
            return previous.model_copy(update={"pending_processing_quote": None})
        update = {
            "expired": {"expires_at": expires_at - timedelta(minutes=10)},
            "rewritten_quote_digest": {"quote_digest": "c" * 64},
            "rewritten_quote_expiry": {"expires_at": expires_at + timedelta(minutes=5)},
            "rewritten_quote_sequence": {
                "quote_sequence": 3,
                "quote_digest": "c" * 64,
                "expires_at": expires_at + timedelta(minutes=5),
            },
            "wrong_digest": {"measurement_digest": "0" * 64},
        }[reply]
        return previous.model_copy(
            update={"pending_processing_quote": quote.model_copy(update=update)}
        )

    monkeypatch.setattr(rig.receipts, "admit_measurement", replay)
    _due(engine=database_engine)
    with ThreadPoolExecutor(max_workers=2) as executor:
        unverified = executor.submit(rig.meter.drain_once)
        assert first_started.wait(timeout=5)
        replacement = executor.submit(rig.meter.drain_once)
        try:
            assert unverified.result(timeout=10).measurements_parked == 1
            expected = before_id
            if reply.endswith("refusal_first") or reply == "expired_newer_first":
                expected = None
            if reply in {
                "older_refusal_last",
                "rewritten_superseded_quote",
                "rewritten_stale_quote",
            }:
                expected = after_id
            assert visible_quote() == expected
        finally:
            release_replacement.set()
        assert replacement.result(timeout=10).measurements_parked == 1
    assert visible_quote() == (
        None
        if ("refusal" in reply and reply != "older_refusal_last")
        or reply.startswith("expired_newer")
        else after_id
    )
    assert rig.convert() is RunResultOutcome.NO_WORK


@pytest.mark.parametrize("lost_reply", [False, True])
def test_v4_forgotten_source_sends_terminal_outcome_without_replaying_admission(
    database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lost_reply: bool,
) -> None:
    """A quoted upload is retired even during backoff and before any holds exist."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE.model_copy(update={"provider_cost_tariffs": ()}),
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    uploaded = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="forget.txt", mime="text/plain", content=b"quoted then forgotten"
        ),
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    measurements: list[ManagedIngestMeasurementV4] = []

    def park(*, measurement: MeasurementReceipt) -> MeterAdmissionResult:
        """A second call would ask the control plane to admit forgotten work."""
        assert isinstance(measurement, ManagedIngestMeasurementV4)
        assert not measurements
        measurements.append(measurement)
        if lost_reply:
            raise MeterReceiptUnavailable(
                "synthetic response lost after quote creation"
            )
        now = datetime.now(timezone.utc)
        return MeterAdmissionResult(
            decision="parked",
            reason_code="quote_acceptance_required",
            pending_processing_quote=ManagedPendingProcessingQuote(
                quote_id=uuid4(),
                quote_digest="1" * 64,
                measurement_digest=v4_receipt_digest(receipt=measurement),
                quote_sequence=1,
                expires_at=now + timedelta(minutes=5),
            ),
        )

    monkeypatch.setattr(rig.receipts, "admit_measurement", park)
    assert rig.meter.drain_once().measurements_parked == 1
    _, created = ForgetService(
        engine=database_engine, catalog=ForgetCatalog(engine=database_engine)
    ).request(deployment_id=_DEPLOYMENT_ID, doc_id=uploaded.doc_id)
    assert created
    assert (
        not DocumentInventory(engine=database_engine)
        .list_documents(deployment_id=_DEPLOYMENT_ID, include_pending_quote=True)
        .documents
    )

    rig.receipts.fail_outcome_next = (
        MeterReceiptAwaitingCustody("older receiver has no matching measurement")
        if lost_reply
        else MeterReceiptUnavailable("synthetic transport failure")
    )
    assert rig.meter.drain_once() == MeterDrainResult(outcomes_created=1)
    if lost_reply:
        assert rig.meter.drain_once() == MeterDrainResult()
        assert len(rig.receipts.v4_outcome_attempts) == 1
    _due(engine=database_engine)
    assert rig.meter.drain_once() == MeterDrainResult(outcomes_accepted=1)
    first, replay = rig.receipts.v4_outcome_attempts
    assert first == replay
    assert first.measurement_digest == v4_receipt_digest(receipt=measurements[0])
    assert first.outcome == "failed" and first.reason_code == "source_forgotten"
    assert first.document_version_id is None
    assert not rig.receipts.holds and not rig.receipts.provider_cost_attempts
    assert rig.convert() is RunResultOutcome.NO_WORK


def test_v4_approval_after_forget_sends_only_the_receipt_identity(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The meter can release its holds without learning the local version UUID."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    uploaded = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="late-approval.txt", mime="text/plain", content=b"forgotten"
        ),
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    approve = rig.receipts.admit_measurement
    authorize = managed_metering._dispatch_authorization

    def send_while_locked(*, measurement: MeasurementReceipt) -> MeterAdmissionResult:
        # A concurrent forget cannot take its lineage write lock between the
        # liveness check and this request.
        with (
            pytest.raises(DBAPIError, match="could not obtain lock"),
            database_engine.begin() as connection,
        ):
            connection.execute(
                text(
                    "SELECT doc_id FROM documents WHERE doc_id = :doc_id FOR UPDATE NOWAIT"
                ),
                {"doc_id": uploaded.doc_id},
            )
        return approve(measurement=measurement)

    def forget_before_applying_approval(
        *, measurement: MeasurementReceipt, decision: MeterAdmissionResult
    ) -> ManagedDispatchAuthorization | None:
        _, created = ForgetService(
            engine=database_engine, catalog=ForgetCatalog(engine=database_engine)
        ).request(deployment_id=_DEPLOYMENT_ID, doc_id=uploaded.doc_id)
        assert created
        return authorize(measurement=measurement, decision=decision)

    monkeypatch.setattr(rig.receipts, "admit_measurement", send_while_locked)
    monkeypatch.setattr(
        managed_metering, "_dispatch_authorization", forget_before_applying_approval
    )
    assert rig.meter.drain_once().outcomes_accepted == 1
    [receipt] = rig.receipts.v4_measurements
    [terminal] = rig.receipts.v4_outcome_attempts
    assert receipt.measurement_id in rig.receipts.holds
    assert terminal.measurement_digest == v4_receipt_digest(receipt=receipt)
    assert terminal.reason_code == "source_forgotten"
    assert terminal.document_version_id is None
    assert rig.convert() is RunResultOutcome.NO_WORK
    assert rig.receipts.provider_cost_attempts == []


def test_v4_forget_during_batch_selection_prevents_later_admission_send(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later receipt selected in the same drain must recheck its live source."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    for name in ("first.txt", "second.txt"):
        rig.upload(name=name, mime="text/plain", content=name.encode())
        assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    with database_engine.connect() as connection:
        first, later = connection.execute(
            text(
                "SELECT measurement_id, doc_id FROM managed_ingest_measurements "
                "ORDER BY created_at, measurement_id"
            )
        ).all()
    forget = ForgetService(
        engine=database_engine, catalog=ForgetCatalog(engine=database_engine)
    )

    def send(*, measurement: MeasurementReceipt) -> MeterAdmissionResult:
        """Tombstone the next source while processing the first batch entry."""
        assert measurement.measurement_id == first.measurement_id
        _, created = forget.request(deployment_id=_DEPLOYMENT_ID, doc_id=later.doc_id)
        assert created
        return MeterAdmissionResult(
            decision="parked", reason_code="quote_acceptance_required"
        )

    monkeypatch.setattr(rig.receipts, "admit_measurement", send)
    assert rig.meter.drain_once() == MeterDrainResult(
        measurements_parked=1, outcomes_created=1, outcomes_accepted=1
    )
    [terminal] = rig.receipts.v4_outcome_attempts
    assert terminal.measurement_id == later.measurement_id
    assert terminal.reason_code == "source_forgotten"


def test_v4_admission_deadline_cancels_stream_and_releases_source_lock(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regular response chunks cannot keep a forgotten source locked indefinitely."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    uploaded = rig.ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="slow-meter.txt", mime="text/plain", content=b"pending"
        ),
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    closed = Event()
    exhausted = Event()

    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"{"
            for _ in range(100):
                await asyncio.sleep(0.01)
                yield b" "
            exhausted.set()
            yield b'"decision": "parked"}'

        async def aclose(self) -> None:
            closed.set()

    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.invalid/v1/meter",
        token=SecretStr("umc_mi_test"),
        timeout_s=0.1,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, stream=Trickle())
        ),
    )
    monkeypatch.setattr(rig.receipts, "admit_measurement", adapter.admit_measurement)
    assert rig.meter.drain_once().measurements_parked == 1
    assert closed.is_set()
    assert not exhausted.is_set()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "SELECT doc_id FROM documents WHERE doc_id = :doc_id FOR UPDATE NOWAIT"
            ),
            {"doc_id": uploaded.doc_id},
        ).scalar_one()
    _, created = ForgetService(
        engine=database_engine, catalog=ForgetCatalog(engine=database_engine)
    ).request(deployment_id=_DEPLOYMENT_ID, doc_id=uploaded.doc_id)
    assert created


@pytest.mark.parametrize("fail_after_reply", [False, True])
def test_v4_dead_lettered_convert_cannot_use_an_unapplied_admission(
    database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_after_reply: bool,
) -> None:
    """The reaper fences acquisition before the finalizer marks a version failed."""
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version_id = rig.upload(name="failed.txt", mime="text/plain", content=b"retry")
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET max_attempts = 1 WHERE target_id = :version_id AND stage = 'convert'"
            ),
            {"version_id": version_id},
        )

    def die_after_measurement(*, processing_id: UUID, attempt: int) -> None:
        raise SystemExit

    with monkeypatch.context() as worker:
        worker.setattr(rig.ledger, "park_for_admission", die_after_measurement)
        with pytest.raises(SystemExit):
            rig.convert()

    def reap_before_finalization() -> None:
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE processing_state SET lease_until = now() - interval '1 minute' "
                    "WHERE target_id = :version_id AND stage = 'convert'"
                ),
                {"version_id": version_id},
            )
        (reaped,) = rig.ledger.reap_expired_leases(
            deployment_id=_DEPLOYMENT_ID, stages={PipelineStage.CONVERT}
        )
        assert not reaped.requeued
        with database_engine.connect() as connection:
            status = connection.execute(
                text(
                    "SELECT status FROM document_versions WHERE version_id = :version_id"
                ),
                {"version_id": version_id},
            ).scalar_one()
        assert status != "failed"

    if fail_after_reply:
        authorize = managed_metering._dispatch_authorization

        def fail_before_approval(
            *, measurement: MeasurementReceipt, decision: MeterAdmissionResult
        ) -> ManagedDispatchAuthorization | None:
            reap_before_finalization()
            return authorize(measurement=measurement, decision=decision)

        monkeypatch.setattr(
            managed_metering, "_dispatch_authorization", fail_before_approval
        )
    else:
        reap_before_finalization()

    assert rig.meter.drain_once().outcomes_accepted == 1
    assert bool(rig.receipts.v4_measurements) == fail_after_reply
    [terminal] = rig.receipts.v4_outcome_attempts
    assert terminal.reason_code == "pipeline_terminal_failure"
    assert terminal.document_version_id is None
    assert rig.convert() is RunResultOutcome.NO_WORK
    assert not rig.receipts.provider_cost_attempts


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
    command.upgrade(config=config, revision="head")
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
    ("markdown", "expected", "identity"),
    [
        pytest.param(("", ""), 0, "valid", id="blank"),
        pytest.param(("", "invoice"), 1, "valid", id="sparse"),
        pytest.param(("alpha " * 20, "beta " * 30), 50, "valid", id="dense"),
        pytest.param(("", "alpha " * 65), None, "valid", id="over-ceiling"),
        pytest.param(("", None), None, "valid", id="missing-markdown"),
        pytest.param(("", ""), 0, "headers", id="conflicting-headers"),
        pytest.param(("", ""), 0, "body", id="conflicting-body-id"),
    ],
)
def test_v4_pdf_reads_every_accepted_page_including_text_layers(
    database_engine: Engine,
    tmp_path: Path,
    markdown: tuple[str, str | None],
    expected: int | None,
    identity: str,
) -> None:
    source = _pdf(pages=["Text layer must still go to OCR", None])
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        wire = json.loads(request.content)
        calls.append(
            base64.b64decode(wire["document"]["document_url"].split(",", 1)[1])
        )
        # Reverse provider order. The billing reading uses ascending page index.
        ids = [
            ("mistral-correlation-id", "ocr-pdf-test"),
            ("x-kong-request-id", "kong-ocr-pdf-test"),
        ]
        if identity == "headers":
            ids.append(("x-request-id", "another-request"))
        return httpx.Response(
            200,
            headers=ids,
            json={
                **({"id": "another-request"} if identity == "body" else {}),
                "model": "mistral-ocr-fixture",
                "usage_info": {"pages_processed": 3},
                "pages": [
                    (
                        {"index": index, "markdown": body}
                        if body is not None
                        else {"index": index}
                    )
                    for index, body in reversed(tuple(enumerate(markdown)))
                ],
            },
        )

    tariff = SupplierTariff(
        provider="mistral_ocr",
        model="mistral-ocr-latest",
        serving_model="mistral-ocr-fixture",
        unit="page",
        usd_per_unit=Decimal("0.00123456789"),
    )
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE.model_copy(update={"provider_cost_tariffs": (tariff,)}),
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
    if expected is None or identity != "valid":
        assert rig.receipts.provider_cost_attempts == []
    else:
        (cost,) = rig.receipts.provider_cost_attempts
        assert cost.outcome_digest == v4_receipt_digest(receipt=terminal)
        assert cost.measurement_digest == v4_receipt_digest(receipt=receipt)
        assert cost.call_count == 1
        assert cost.provider_cost_usd == "0.00370370367"
        assert cost.supplier_tariff_digests == (tariff.digest,)


def test_pdf_approval_after_claim_refreshes_scope_before_ocr(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[httpx.Request] = []

    def ocr(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"mistral-correlation-id": "ocr-after-admission"},
            json={
                "model": "mistral-ocr-fixture",
                "usage_info": {"pages_processed": 1},
                "pages": [{"index": 0, "markdown": "one scanned page"}],
            },
        )

    tariff = SupplierTariff(
        provider="mistral_ocr",
        model="mistral-ocr-latest",
        serving_model="mistral-ocr-fixture",
        unit="page",
        usd_per_unit=Decimal("0.001"),
    )
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE.model_copy(update={"provider_cost_tariffs": (tariff,)}),
        routes={
            "application/pdf": PdfConverter(
                ocr=_ocr_converter(
                    httpx.MockTransport(ocr),
                    managed_pdf_profile=_V4_SCOPE.pdf_token_profile,
                )
            )
        },
    )
    version_id = rig.upload(
        name="admission-race.pdf", mime="application/pdf", content=_pdf(pages=[None])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    # A worker that died after measuring would leave the restored attempt
    # claimable before the first park can be recorded.
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET defer_reason=NULL WHERE target_id=:version AND stage='convert'
            """),
            {"version": version_id},
        )

    def approve_during_claim(work: ClaimedWork):
        before = dispatch_for_work(engine=database_engine, work=work)
        assert before is not None
        if before.authorization is None:
            assert rig.meter.drain_once().measurements_accepted == 1
        return before

    monkeypatch.setattr(rig.worker, "_provider_dispatch", approve_during_claim)
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert calls == []
    assert _convert_row(engine=database_engine, version_id=version_id) == {
        "status": "pending",
        "defer_reason": None,
        "attempts": 0,
    }
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert len(calls) == 1
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM managed_provider_calls WHERE disposition='cost'"
                )
            ).scalar_one()
            == 1
        )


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


def test_v4_cards_reach_readiness_without_provider_dispatch(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Managed cards complete the real task chain and appear in document search."""
    provider_settings = OpenRouterSettings(api_key="media-card-test-key")
    provider = OpenRouterModelProvider(settings=provider_settings)

    def unexpected_provider_call(**_: object) -> Never:
        """Fail even if a model call would bypass the provider cost scope."""
        pytest.fail("metadata card attempted model dispatch")

    monkeypatch.setattr(provider, "embed", unexpected_provider_call)
    monkeypatch.setattr(provider, "generate", unexpected_provider_call)
    store = LocalFSObjectStore(root=tmp_path)
    profile = SelfHostProfile(
        settings=SelfHostSettings(
            deployment_id=_DEPLOYMENT_ID,
            meter_receipt_version="v4",
            meter_ingest_url="https://meter.example.test",
            meter_ingest_token=SecretStr("umc_mi_media-card-test-meter"),
            meter_identity_key=_V4_SCOPE.identity_key,
            meter_org_id=_ORG_ID,
            meter_project_id=_PROJECT_ID,
            meter_pdf_token_profile=_V4_SCOPE.pdf_token_profile,
            meter_supplier_tariffs=(),
        ),
        engine=database_engine,
        raw_store=store,  # type: ignore[arg-type]
        artifact_store=store,  # type: ignore[arg-type]
        corpusfs_store=store,  # type: ignore[arg-type]
        model_provider=provider,
        model_provider_settings=provider_settings,
    )
    deployment = profile.api_deployment()
    assert deployment.ingest is not None
    store_index = PostgresP1Index(
        engine=database_engine, embedding_model=P1Settings().embedding_model
    )
    store_index.configure_channels(deployment_id=_DEPLOYMENT_ID)
    with database_engine.begin() as connection:
        raw = connection.connection.dbapi_connection
        assert isinstance(raw, psycopg.Connection)
        _provision_query_role_password(connection=raw, engine=database_engine)
    jpeg = BytesIO()
    Image.new("RGB", (1, 1)).save(jpeg, format="JPEG")
    fixtures = (
        ("drawing.png", "image/png", _PNG),
        ("photo.jpg", "image/jpeg", jpeg.getvalue()),
        ("clip.wav", "audio/wav", b"RIFF\x04\x00\x00\x00WAVE"),
        ("music.mp3", "audio/mpeg", b"ID3\x04\x00\x00\x00\x00\x00\x00"),
        ("movie.mp4", "video/mp4", b"\x00\x00\x00\x10ftypisom\x00\x00\x00\x00"),
    )
    versions = {
        str(
            deployment.ingest.ingest(
                deployment_id=_DEPLOYMENT_ID,
                upload=DocumentUpload(
                    filename=name, mime=mime, content=content, title=f"Media {mime}"
                ),
            ).version_id
        )
        for name, mime, content in fixtures
    }

    for _ in range(100):
        with database_engine.connect() as connection:
            processing_id = connection.execute(
                text(
                    "SELECT processing_id FROM processing_state "
                    "WHERE status = 'pending' AND not_before <= now() "
                    "ORDER BY enqueued_at, processing_id LIMIT 1"
                )
            ).scalar_one_or_none()
        if processing_id is None:
            break
        assert profile.run_task(processing_id=processing_id).outcome is (
            RunResultOutcome.SUCCEEDED
        )
    else:
        pytest.fail("metadata card pipeline did not settle")

    with TestClient(build_api(**vars(deployment))) as client:
        readiness = client.post(
            "/readiness",
            json={
                "version_ids": sorted(versions),
                "require": {
                    "pipeline": True,
                    "p1": False,
                    "live_graph": False,
                    "p3": False,
                },
            },
        )
        assert readiness.status_code == 200
        assert readiness.json()["ready"], readiness.json()
        # This word appears in the stored card body and in none of the names.
        search = client.post("/documents/search", json={"query": "describes"})
        assert search.status_code == 200
        assert {row["version_id"] for row in search.json()["documents"]} == versions

        lexical = client.post(
            "/search/chunks", json={"query": "describes", "channel": "bm25"}
        )
        assert lexical.status_code == 200
        passages = lexical.json()
        assert passages["dropped_by_hydration"] == 0
        assert {row["version_id"] for row in passages["chunks"]} == versions
        chunk_ids = tuple(row["chunk_id"] for row in passages["chunks"])
        assert (
            store_index.chunk_vectors(
                deployment_id=str(_DEPLOYMENT_ID), chunk_ids=chunk_ids
            )
            == {}
        )

        for source_query, parameters in (
            ("fetch_chunk_bodies($1)", [list(chunk_ids)]),
            ("lexical_chunks($1, 10)", ["describes"]),
        ):
            bodies = client.post(
                "/query/sql",
                json={
                    "sql": f"SELECT source_text, location_header FROM {source_query}",
                    "parameters": parameters,
                },
            )
            assert bodies.status_code == 200, bodies.json()
            body_result = bodies.json()
            assert body_result["termination_reason"] == "completed", body_result[
                "error_message"
            ]
            assert len(body_result["rows"]) == len(chunk_ids), body_result[
                "semantic_invocations"
            ]
            assert any(row[1] for row in body_result["rows"])

    with database_engine.connect() as connection:
        assert not connection.execute(
            text("SELECT 1 FROM managed_ingest_measurements LIMIT 1")
        ).all()
        assert not connection.execute(
            text("SELECT 1 FROM managed_provider_calls LIMIT 1")
        ).all()
        indexed = connection.execute(
            text(
                "SELECT version_id, embedding_ref, embedding IS NULL "
                "FROM chunk_search JOIN chunks USING (deployment_id, chunk_id)"
            )
        ).all()
        assert {str(row[0]) for row in indexed} == versions
        assert all(row[1:] == ("skip:metadata_card", True) for row in indexed)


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


def _funded_cost_source(
    *, engine: Engine, tmp_path: Path
) -> tuple[Rig, UUID, ClaimedWork]:
    rig = _rig(
        engine=engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE.model_copy(update={"provider_cost_tariffs": ()}),
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version_id = rig.upload(
        name="source.txt", mime="text/plain", content=b"a local source"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    work = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(work, ClaimedWork)
    return rig, version_id, work


@pytest.mark.parametrize("historical", [False, True])
def test_claim_backfill_respects_the_original_sources_only_admission(
    database_engine: Engine, tmp_path: Path, historical: bool
) -> None:
    scope = (
        _V4_SCOPE
        if historical
        else _V4_SCOPE.model_copy(update={"provider_cost_tariffs": ()})
    )
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=scope,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO deployment_processing_layers (deployment_id, claims_enabled, facts_enabled, changed_at)
            VALUES (:deployment, false, false, clock_timestamp())
            """),
            {"deployment": _DEPLOYMENT_ID},
        )
    version_id = rig.upload(
        name="sources-only.txt", mime="text/plain", content=b"a sources only document"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    if not historical:
        with database_engine.begin() as connection:
            take_layer_fence_on(
                connection=connection, deployment_id=_DEPLOYMENT_ID, exclusive=True
            )
            connection.execute(
                text("""
                UPDATE deployment_processing_layers SET claims_enabled=true, facts_enabled=true
                WHERE deployment_id=:deployment
                """),
                {"deployment": _DEPLOYMENT_ID},
            )
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    proof_before = None
    if historical:
        rig.readiness.ready.add(version_id)
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE managed_ingest_measurements SET outcome_next_attempt_at=NULL WHERE version_id=:version"
                ),
                {"version": version_id},
            )
        assert rig.meter.drain_once().outcomes_accepted == 1
        with database_engine.begin() as connection:
            proof_before = connection.execute(
                text("""
                SELECT outcome.v4_outcome FROM managed_ingest_outcomes outcome
                JOIN managed_ingest_measurements measurement USING (measurement_id)
                WHERE measurement.version_id=:version
                """),
                {"version": version_id},
            ).scalar_one()
            connection.execute(
                text("""
                UPDATE managed_ingest_measurements SET v4_dispatch_authorization=jsonb_set(
                    v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
                WHERE version_id=:version
                """),
                {
                    "version": version_id,
                    "expired": (
                        datetime.now(timezone.utc) - timedelta(minutes=1)
                    ).isoformat(),
                },
            )
    source_job = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(source_job, ClaimedWork)
    source_dispatch = dispatch_for_work(engine=database_engine, work=source_job)

    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = version_id
    claim, _ = writer.stage(day=5)
    with database_engine.begin() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT processing_profile_id FROM managed_ingest_measurements WHERE version_id=:version"
                ),
                {"version": version_id},
            )
            .scalar_one()
            .endswith("-sources-v1")
        )
        connection.execute(
            text(
                "UPDATE deployment_processing_layers SET claims_enabled=true WHERE deployment_id=:deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
        representation_id = connection.execute(
            text(
                "SELECT representation_id FROM document_representations WHERE version_id=:version"
            ),
            {"version": version_id},
        ).scalar_one()
        chunk_id = connection.execute(
            text("""
            UPDATE chunks SET version_id=:version, representation_id=:representation
            WHERE chunk_id=(SELECT chunk_id FROM chunk_claims WHERE claim_id=:claim)
            RETURNING chunk_id
            """),
            {
                "version": version_id,
                "representation": representation_id,
                "claim": claim,
            },
        ).scalar_one()
        if not historical:
            take_layer_fence_on(connection=connection, deployment_id=_DEPLOYMENT_ID)
            assert not claims_boundary_on(
                connection=connection,
                deployment_id=_DEPLOYMENT_ID,
                version_id=version_id,
                lane=ProcessingLane.STEADY,
            )
            assert set(
                connection.execute(
                    text("""
                SELECT layer FROM processing_layer_gaps WHERE version_id=:version AND entered_at IS NULL
                """),
                    {"version": version_id},
                ).scalars()
            ) == {"claims", "facts"}
    rig.ledger.enqueue(
        work=EnqueueWork(
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.CHUNK,
            target_id=chunk_id,
            stage=PipelineStage.EXTRACT_CLAIMS,
            component_version="new-claims-backfill",
            lane=ProcessingLane.BACKFILL,
            content_hash="test",
            payload={
                "version_id": str(version_id),
                "representation_id": str(representation_id),
            },
        )
    )
    backfill = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.EXTRACT_CLAIMS,
        lane=ProcessingLane.BACKFILL,
    )
    assert isinstance(backfill, ClaimedWork)
    if historical:
        assert source_dispatch is None
        assert dispatch_for_work(engine=database_engine, work=backfill) is None
    else:
        assert source_dispatch is not None
        with pytest.raises(
            ProviderDispatchDenied, match="outside the admitted processing profile"
        ):
            dispatch_for_work(engine=database_engine, work=backfill)
        with pytest.raises(
            ProviderDispatchDenied, match="outside the admitted processing profile"
        ):
            replace(source_dispatch, work=backfill).issue(
                provider="openrouter", model="model", unit=None
            )
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM managed_provider_calls")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("""
            SELECT outcome.v4_outcome FROM managed_ingest_outcomes outcome
            JOIN managed_ingest_measurements measurement USING (measurement_id)
            WHERE measurement.version_id=:version
            """),
                {"version": version_id},
            ).scalar_one_or_none()
            == proof_before
        )
    if not historical:
        waiting = (
            PipelineReadinessCatalog(
                engine=database_engine,
                expected_components={
                    PipelineStage.EMBED_CLAIM: "pending-claims",
                    PipelineStage.LABEL_RELATION: "pending-facts",
                },
            )
            .inspect(
                deployment_id=_DEPLOYMENT_ID,
                version_ids=(version_id,),
                require=ReadinessRequirements(
                    pipeline=True, p1=False, live_graph=False, p3=False
                ),
            )
            .versions[0]
        )
        assert not waiting.ready
        assert [(stage.status, stage.defer_reason) for stage in waiting.stages] == [
            ("pending", "admission"),
            ("pending", "admission"),
        ]
        rig.readiness.ready.add(version_id)
        _due(engine=database_engine)
        assert rig.meter.drain_once().outcomes_accepted == 1


def test_claims_only_receipt_finishes_when_facts_are_enabled_before_convert_resumes(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE.model_copy(update={"provider_cost_tariffs": ()}),
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO deployment_processing_layers (deployment_id, claims_enabled, facts_enabled, changed_at)
            VALUES (:deployment, true, false, clock_timestamp())
            """),
            {"deployment": _DEPLOYMENT_ID},
        )
    version_id = rig.upload(
        name="claims-only.txt", mime="text/plain", content=b"a claims only document"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    with database_engine.begin() as connection:
        take_layer_fence_on(
            connection=connection, deployment_id=_DEPLOYMENT_ID, exclusive=True
        )
        connection.execute(
            text(
                "UPDATE deployment_processing_layers SET facts_enabled=true WHERE deployment_id=:deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    with database_engine.connect() as connection:
        representation_id = connection.execute(
            text(
                "SELECT representation_id FROM document_representations WHERE version_id=:version"
            ),
            {"version": version_id},
        ).scalar_one()
    embed = rig.ledger.enqueue(
        work=EnqueueWork(
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.DOCUMENT_VERSION,
            target_id=version_id,
            stage=PipelineStage.EMBED_CHUNK,
            lane=ProcessingLane.STEADY,
            component_version=E1_EMBED_VERSION,
            content_hash="test",
            payload={
                "version_id": str(version_id),
                "representation_id": str(representation_id),
            },
        )
    )
    with database_engine.begin() as connection:
        take_layer_fence_on(
            connection=connection, deployment_id=_DEPLOYMENT_ID, exclusive=True
        )
        connection.execute(
            text(
                "UPDATE processing_state SET status='succeeded' WHERE processing_id=:embed"
            ),
            {"embed": embed.processing_id},
        )
        tail = facts_boundary_on(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            version_id=version_id,
            lane=ProcessingLane.STEADY,
        )
        assert (
            connection.execute(
                text(
                    "SELECT entered_at FROM processing_layer_gaps WHERE version_id=:version AND layer='facts'"
                ),
                {"version": version_id},
            ).scalar_one()
            is None
        )
        jobs = {"tail": [job.processing_id for job in tail]}
        assert set(
            connection.execute(
                text(
                    "SELECT stage::text, component_version FROM processing_state WHERE processing_id=ANY(:tail)"
                ),
                jobs,
            ).all()
        ) == {
            ("embed_claim", P1_EMBED_CLAIMS_VERSION),
            ("reconcile", RECONCILE_CLAIMS_VERSION),
        }
        connection.execute(
            text("""
            UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
            WHERE processing_id=ANY(:tail)
            """),
            jobs,
        )
    _due(engine=database_engine)
    meter = ManagedMeterCatalog(
        engine=database_engine,
        receipts=rig.receipts,
        readiness=PipelineReadinessCatalog(
            engine=database_engine,
            expected_components={
                PipelineStage.EMBED_CLAIM: P1_EMBED_CLAIMS_VERSION,
                PipelineStage.RECONCILE: RECONCILE_VERSION,
            },
        ),
    )
    assert meter.drain_once().outcomes_accepted == 1


def test_funded_stream_preserves_a_historical_backfill_membership(
    database_engine: Engine, tmp_path: Path
) -> None:
    _, _, funded_work = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    funded = dispatch_for_work(engine=database_engine, work=funded_work)
    assert funded is not None
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO deployment_processing_layers (deployment_id, claims_enabled, facts_enabled, changed_at)
            VALUES (:deployment, true, false, clock_timestamp())
            """),
            {"deployment": _DEPLOYMENT_ID},
        )
    historical = _rig(
        engine=database_engine,
        tmp_path=tmp_path / "historical",
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    version_id = historical.upload(
        name="historical-claims.txt",
        mime="text/plain",
        content=b"historical claims to backfill",
    )
    assert historical.convert() is RunResultOutcome.ADMISSION_PARKED
    assert historical.meter.drain_once().measurements_accepted == 1
    assert historical.convert() is RunResultOutcome.SUCCEEDED
    historical.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert historical.meter.drain_once().outcomes_accepted == 1
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = version_id
    _, application = writer.stage(day=5)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE deployment_processing_layers SET facts_enabled=true WHERE deployment_id=:deployment"
            ),
            {"deployment": _DEPLOYMENT_ID},
        )
        connection.execute(
            text("""
            UPDATE managed_ingest_measurements SET v4_dispatch_authorization=jsonb_set(
                v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
            WHERE version_id=:version
            """),
            {
                "version": version_id,
                "expired": (
                    datetime.now(timezone.utc) - timedelta(minutes=1)
                ).isoformat(),
            },
        )
        connection.execute(
            text("""
            INSERT INTO obs_flush_entity_units (
                unit_id,deployment_id,version_id,representation_id,subject_entity_id,
                content_hash,normalizer_version,chunker_version,extractor_version
            ) SELECT :unit,:deployment,:version,representation_id,:subject,
                       'test',:normalizer,'test','test'
              FROM document_representations WHERE version_id=:version
            """),
            {
                "unit": uuid4(),
                "deployment": _DEPLOYMENT_ID,
                "version": version_id,
                "subject": writer.subject,
                "normalizer": FACT_NORMALIZER_VERSION,
            },
        )
    with bind_provider_dispatch(scope=funded):
        prepared = writer.writer.prepare(
            deployment_id=_DEPLOYMENT_ID, subject_entity_id=writer.subject
        )
        assert prepared is not None and prepared.application_id == application
        with database_engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT version_id FROM normalize_observation_staging WHERE application_id=:app"
                    ),
                    {"app": application},
                ).scalar_one()
                == version_id
            )
        with attribute_application(application_id=application):
            assert issue_provider_call(provider="openrouter", model="model") is None
        assert writer.apply(app=application)["fact_id"]
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM managed_provider_calls")
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize("lineage", [False, True])
def test_deleted_source_can_neither_issue_a_slot_nor_freeze_success(
    database_engine: Engine, tmp_path: Path, lineage: bool
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None
    with database_engine.begin() as deletion:
        doc_id = deletion.execute(
            text("""
            SELECT doc_id FROM documents JOIN document_versions USING (deployment_id, doc_id)
            WHERE version_id=:version FOR UPDATE OF documents
            """),
            {"version": version_id},
        ).scalar_one()
        with pytest.raises(SourceAuthorityBusy):
            scope.issue(provider="openrouter", model="model", unit=None)
    lifecycle = LifecycleCatalog(engine=database_engine)
    if lineage:
        lifecycle.delete_lineage(doc_id=doc_id)
    else:
        lifecycle.delete_version(version_id=version_id)
    with pytest.raises(ProviderDispatchDenied, match="admission is unavailable"):
        scope.issue(provider="openrouter", model="model", unit=None)
    with pytest.raises(ProviderDispatchDenied, match="outside its admitted quote"):
        dispatch_for_work(engine=database_engine, work=work)
    if lineage:
        # Simulate the readiness snapshot reporting success before the tombstone.
        assert scope.measurement_id is not None
        with database_engine.begin() as connection:
            assert (
                persist_managed_terminal_on(
                    connection=connection,
                    measurement_id=scope.measurement_id,
                    version_id=str(version_id),
                    outcome="succeeded",
                    completed_at=datetime.now(timezone.utc),
                    reason_code=None,
                    sequence=1,
                )
                == 1
            )
    rig.readiness.ready.add(version_id)
    assert rig.meter.drain_once().outcomes_accepted == 1
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM managed_provider_calls")
            ).scalar_one()
            == 0
        )
        assert connection.execute(
            text("""
            SELECT outcome.outcome, outcome.reason_code, measurement.provider_cost_close_reason
            FROM managed_ingest_outcomes outcome
            JOIN managed_ingest_measurements measurement USING (measurement_id)
            WHERE measurement.version_id=:version
            """),
            {"version": version_id},
        ).one() == ("failed", "source_forgotten", "source_failed")


def test_cost_outbox_replays_identical_bytes_after_v4_ack(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None
    original = scope.issue(provider="openrouter", model="model", unit=None)
    original.record(native_id="generation-1", cost_usd=Decimal("0.000000123456789012"))
    original.record(native_id="generation-1", cost_usd=Decimal("0.0000001234567890120"))
    duplicate = scope.issue(provider="openrouter", model="model", unit=None)
    duplicate.record(native_id="generation-1", cost_usd=Decimal("0.000000123456789012"))
    unbilled = scope.issue(provider="openrouter", model="model", unit=None)
    unbilled.unbilled()
    rig.ledger.complete(processing_id=work.processing_id, attempt=work.attempt)
    rig.readiness.ready.add(version_id)
    rig.receipts.fail_outcome_next = MeterReceiptUnavailable("drop outcome ACK")
    _due(engine=database_engine)
    first_delivery = rig.meter.drain_once()
    assert (first_delivery.outcomes_created, first_delivery.costs_accepted) == (1, 0)
    assert rig.receipts.provider_cost_attempts == []
    rig.receipts.fail_cost_next = MeterReceiptUnavailable("drop cost ACK")
    _due(engine=database_engine)
    delivery = rig.meter.drain_once()
    assert (delivery.outcomes_accepted, delivery.costs_accepted) == (1, 0)
    _due(engine=database_engine)
    assert rig.meter.drain_once().costs_accepted == 1
    first, replay = rig.receipts.provider_cost_attempts
    assert first.call_count == 1
    assert first.provider_cost_usd == "0.000000123456789012"
    assert first == replay
    with database_engine.connect() as connection:
        stored = connection.execute(
            text("SELECT body FROM managed_provider_cost_attestations")
        ).scalar_one()
    assert bytes(stored) == canonical_cost_attestation(evidence=first)
    assert {
        v4_receipt_digest(receipt=outcome)
        for outcome in rig.receipts.v4_outcome_attempts
    } == {first.outcome_digest}
    assert scope.authorization is not None
    assert first.quote_id == scope.authorization.quote_id
    original.record(native_id="generation-1", cost_usd=Decimal("0.01"))
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM managed_provider_cost_conflicts")
            ).scalar_one()
            == 1
        )
        assert (
            bytes(
                connection.execute(
                    text("SELECT body FROM managed_provider_cost_attestations")
                ).scalar_one()
            )
            == stored
        )


def test_zero_provider_work_and_source_reuse(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    rig.ledger.complete(processing_id=work.processing_id, attempt=work.attempt)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert rig.meter.drain_once().costs_accepted == 1
    (proof,) = rig.receipts.provider_cost_attempts
    assert (
        proof.call_count,
        proof.provider_cost_usd,
        proof.supplier_tariff_digests,
    ) == (0, "0", ())
    assert (
        rig.upload(name="source.txt", mime="text/plain", content=b"a local source")
        == version_id
    )
    assert rig.convert() is RunResultOutcome.NO_WORK
    assert rig.meter.drain_once() == MeterDrainResult()


def test_refuse_wrong_source_quote_and_attempt(
    database_engine: Engine, tmp_path: Path
) -> None:
    _, _, work = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    with pytest.raises(ProviderDispatchDenied, match="worker configuration changed"):
        dispatch_for_work(engine=database_engine, work=work, enabled=False)
    with pytest.raises(ProviderDispatchDenied, match="source does not match"):
        dispatch_for_work(
            engine=database_engine,
            work=work.model_copy(
                update={"payload": {**(work.payload or {}), "version_id": str(uuid4())}}
            ),
        )
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None and scope.authorization is not None
    with pytest.raises(ProviderDispatchDenied, match="outside its admitted quote"):
        dispatch_for_work(engine=database_engine, work=work, dispatch_profile="f" * 64)
    wrong_quote = scope.authorization.model_copy(update={"quote_id": uuid4()})
    for invalid in (
        replace(scope, version_id=uuid4()),
        replace(scope, authorization=wrong_quote),
    ):
        with pytest.raises(ProviderDispatchDenied):
            invalid.issue(provider="openrouter", model="model", unit=None)
    with pytest.raises(WorkNotRunningError, match="lost its lease"):
        replace(
            scope, work=work.model_copy(update={"attempt": work.attempt + 1})
        ).issue(provider="openrouter", model="model", unit=None)
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM managed_provider_calls")
            ).scalar_one()
            == 0
        )


def test_provider_cost_acquisition_and_terminal_replay_serialize(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None
    start = Barrier(3, timeout=10)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)

    def close() -> int:
        start.wait()
        return rig.meter.drain_once().outcomes_created

    def issue() -> bool:
        start.wait()
        try:
            slot = scope.issue(provider="openrouter", model="model", unit=None)
        except ProviderDispatchDenied:
            return False
        slot.record(native_id="concurrent-call", cost_usd=Decimal("0.001"))
        return True

    with ThreadPoolExecutor(max_workers=3) as executor:
        closes = (executor.submit(close), executor.submit(close))
        acquired = executor.submit(issue).result(timeout=15)
        assert sum(future.result(timeout=15) for future in closes) == 1
    with pytest.raises(ProviderDispatchDenied, match="outside its admitted quote"):
        dispatch_for_work(engine=database_engine, work=work)
    with database_engine.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM managed_provider_calls")
        ).scalar_one()
        assert count == int(acquired)
        dispositions = (
            connection.execute(text("SELECT disposition FROM managed_provider_calls"))
            .scalars()
            .all()
        )
        proofs = (
            connection.execute(
                text("SELECT body FROM managed_provider_cost_attestations")
            )
            .scalars()
            .all()
        )
    if dispositions == ["late"]:
        assert proofs == []
    else:
        (raw,) = proofs
        evidence = ProviderCostAttestation.model_validate_json(bytes(raw))
        assert evidence.provider_cost_usd == ("0.001" if acquired else "0")


def test_lost_cost_write_leaves_issued_slot_as_exposure(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None
    slot = scope.issue(provider="openrouter", model="model", unit=None)
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            CREATE FUNCTION refuse_cost_write() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RAISE EXCEPTION 'synthetic lost cost write'; END $$;
            CREATE TRIGGER lost_cost_write BEFORE UPDATE ON managed_provider_calls
            FOR EACH ROW EXECUTE FUNCTION refuse_cost_write();
        """)
        )
    try:
        with pytest.raises(DBAPIError, match="synthetic lost cost write"):
            slot.record(native_id="spent-but-lost", cost_usd=Decimal("0.01"))
    finally:
        with database_engine.begin() as connection:
            connection.execute(
                text("DROP TRIGGER lost_cost_write ON managed_provider_calls")
            )
            connection.execute(text("DROP FUNCTION refuse_cost_write()"))
    rig.ledger.complete(processing_id=work.processing_id, attempt=work.attempt)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert rig.meter.drain_once().costs_accepted == 0
    assert rig.receipts.provider_cost_attempts == []
    slot.record(native_id="spent-but-lost", cost_usd=Decimal("0.01"))
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT disposition FROM managed_provider_calls")
            ).scalar_one()
            == "late"
        )
        assert (
            connection.execute(
                text(
                    "SELECT provider_cost_close_reason FROM managed_ingest_measurements"
                )
            ).scalar_one()
            == "unresolved_or_conflicting_call"
        )


def test_provider_read_timeout_and_successful_retry_keep_both_attempts(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    dispatches = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal dispatches
        dispatches += 1
        with database_engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM managed_provider_calls")
                ).scalar_one()
                == dispatches
            )
        if dispatches == 1:
            raise httpx.ReadTimeout("response lost after dispatch", request=request)
        return httpx.Response(
            200,
            headers={"x-generation-id": "retry-2"},
            content=b'{"model":"test/embed","usage":{"prompt_tokens":1,'
            b'"cost":0.001234567890123456},"data":[{"embedding":[1,2],"index":0}]}',
        )

    provider = OpenRouterModelProvider(settings=OpenRouterSettings(api_key="test-key"))
    request = EmbeddingRequest(model="test/embed", texts=("test",), dimensions=2)
    first_scope = dispatch_for_work(engine=database_engine, work=work)
    assert first_scope is not None
    with httpx.Client(
        base_url="https://test.invalid", transport=httpx.MockTransport(handle)
    ) as client:
        provider._client = client  # noqa: SLF001 - exercise the actual HTTP dispatch
        with (
            bind_provider_dispatch(scope=first_scope),
            pytest.raises(httpx.ReadTimeout),
        ):
            provider.embed(request=request)
        assert (
            rig.ledger.fail(
                processing_id=work.processing_id,
                attempt=work.attempt,
                error="timeout",
                retryable=True,
            )
            is not None
        )
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE processing_state SET not_before = now() WHERE processing_id = :id"
                ),
                {"id": work.processing_id},
            )
        retry = rig.ledger.claim_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.STRUCTURE,
            lane=ProcessingLane.STEADY,
        )
        assert isinstance(retry, ClaimedWork) and retry.attempt == work.attempt + 1
        retry_scope = dispatch_for_work(engine=database_engine, work=retry)
        assert retry_scope is not None
        with bind_provider_dispatch(scope=retry_scope):
            assert provider.embed(request=request).vectors == ((1.0, 2.0),)
    rig.ledger.complete(processing_id=retry.processing_id, attempt=retry.attempt)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert rig.meter.drain_once().costs_accepted == 0
    assert rig.receipts.provider_cost_attempts == []
    with database_engine.connect() as connection:
        assert connection.execute(
            text("""
            SELECT attempt, disposition, cost_usd FROM managed_provider_calls ORDER BY attempt
        """)
        ).all() == [
            (work.attempt, None, None),
            (retry.attempt, "cost", Decimal("0.001234567890123456")),
        ]


@pytest.mark.parametrize(
    ("historical", "expired"),
    [(True, True), (False, True), (True, False), (False, False)],
    ids=[
        "historical-expired",
        "funded-expired",
        "historical-missing-proof",
        "funded-missing-proof",
    ],
)
def test_v4_conversion_replay_checks_authority_before_followup(
    database_engine: Engine, tmp_path: Path, historical: bool, expired: bool
) -> None:
    converter = NamedConverter(name="passthrough")
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_V4_SCOPE
        if historical
        else _V4_SCOPE.model_copy(update={"provider_cost_tariffs": ()}),
        routes={"text/plain": converter},
    )
    version_id = rig.upload(
        name="replayed.txt", mime="text/plain", content=b"original reading"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    before = _structure_count(engine=database_engine, version_id=version_id)
    conversions = converter.calls
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET status = 'pending', finished_at = NULL
            WHERE target_id = :version_id AND stage = 'convert'
        """),
            {"version_id": version_id},
        )
        if expired:
            connection.execute(
                text("""
                UPDATE managed_ingest_measurements SET v4_dispatch_authorization = jsonb_set(
                    v4_dispatch_authorization, '{dispatch_expires_at}',
                    to_jsonb(CAST(:expired_at AS text)))
                WHERE version_id = :version_id
            """),
                {
                    "version_id": version_id,
                    "expired_at": (
                        datetime.now(timezone.utc) - timedelta(minutes=1)
                    ).isoformat(),
                },
            )
        else:
            connection.execute(
                text("""
                UPDATE managed_ingest_measurements SET v4_final_tokens = NULL
                WHERE version_id = :version_id
            """),
                {"version_id": version_id},
            )
    expected = (
        RunResultOutcome.SUCCEEDED
        if historical and expired
        else RunResultOutcome.DEAD_LETTERED
    )
    assert rig.convert() is expected
    assert converter.calls == conversions
    assert _structure_count(engine=database_engine, version_id=version_id) == before


@pytest.mark.parametrize("late", [False, True], ids=["already-rated", "late-exposure"])
def test_cross_source_native_identity_stays_exposure(
    database_engine: Engine, tmp_path: Path, late: bool
) -> None:
    rig, first_version, first_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    first = dispatch_for_work(engine=database_engine, work=first_work)
    assert first is not None
    original = first.issue(provider="openrouter", model="model", unit=None)
    if not late:
        original.record(native_id="shared-native", cost_usd=Decimal("0.001"))
    rig.ledger.complete(
        processing_id=first_work.processing_id, attempt=first_work.attempt
    )
    rig.readiness.ready.add(first_version)
    _due(engine=database_engine)
    assert rig.meter.drain_once().costs_accepted == int(not late)
    if late:
        original.record(native_id="shared-native", cost_usd=Decimal("0.001"))

    second_version = rig.upload(
        name="other.txt", mime="text/plain", content=b"a different source"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    second_work = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(second_work, ClaimedWork)
    second = dispatch_for_work(engine=database_engine, work=second_work)
    assert second is not None and second.version_id == second_version
    with pytest.raises(ProviderDispatchDenied, match="admission is unavailable"):
        replace(second, work=first_work).issue(
            provider="openrouter", model="model", unit=None
        )

    bad = second.issue(provider="openrouter", model="model", unit=None)
    bad.record(native_id="shared-native", cost_usd=Decimal("0.001"))
    rig.ledger.complete(
        processing_id=second_work.processing_id, attempt=second_work.attempt
    )
    rig.readiness.ready.add(second_version)
    _due(engine=database_engine)
    assert rig.meter.drain_once().costs_accepted == 0
    assert [
        proof.document_version_id for proof in rig.receipts.provider_cost_attempts
    ] == ([] if late else [str(first_version)])
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT disposition FROM managed_provider_calls WHERE measurement_id = :id"
                ),
                {"id": second.measurement_id},
            ).scalar_one()
            == "conflict"
        )


def test_cross_source_fact_dispatch_and_publication_require_all_quotes(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, _, first_work = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    second_version = rig.upload(
        name="other.txt", mime="text/plain", content=b"a different source"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED

    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = second_version
    _, application_id = writer.stage(day=1)
    scope = dispatch_for_work(engine=database_engine, work=first_work)
    assert scope is not None
    with (
        bind_provider_dispatch(scope=scope),
        attribute_application(application_id=application_id),
    ):
        call = issue_provider_call(provider="openrouter", model="model")
        assert call is not None
        call.record(native_id="winning-incoming-application", cost_usd=Decimal("0.001"))
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text("""
            SELECT admitted.version_id FROM managed_provider_calls call
            JOIN managed_ingest_measurements admitted USING (measurement_id)
        """)
            ).scalar_one()
            == second_version
        )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE managed_ingest_measurements SET v4_dispatch_authorization = jsonb_set(
                v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
            WHERE version_id = :version
        """),
            {
                "version": second_version,
                "expired": (
                    datetime.now(timezone.utc) - timedelta(minutes=1)
                ).isoformat(),
            },
        )
    with bind_provider_dispatch(scope=scope):
        with (
            attribute_application(application_id=application_id),
            pytest.raises(ApplicationQuoteEnded, match="outside an admitted quote"),
        ):
            issue_provider_call(provider="openrouter", model="model")
        with (
            database_engine.begin() as connection,
            pytest.raises(ApplicationQuoteEnded, match="outside an admitted quote"),
        ):
            require_application_authority_on(
                connection=connection, application_id=application_id
            )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO normalize_observation_staging
                (deployment_id,version_id,application_id,claim_id,subject_entity_id,
                 statement,doc_id,normalizer_version)
            SELECT deployment_id,:live,application_id,claim_id,subject_entity_id,
                   statement,doc_id,normalizer_version
            FROM normalize_observation_staging WHERE application_id=:id
            """),
            {"id": application_id, "live": scope.version_id},
        )
        connection.execute(
            text(
                "UPDATE fact_applications SET admission_sequence=1 WHERE application_id=:id"
            ),
            {"id": application_id},
        )
    with database_engine.begin() as connection:
        assert (
            writer.catalog.admit_head(
                connection=connection,
                deployment_id=_DEPLOYMENT_ID,
                members=[writer.subject],
                normalizer_version=FACT_NORMALIZER_VERSION,
                adjudicator_versions=(
                    RELATION_APPLICATION_VERSION,
                    OBSERVATION_APPLICATION_VERSION,
                ),
            )
            is None
        )
    with database_engine.begin() as connection, bind_provider_dispatch(scope=scope):
        head = writer.catalog.admit_head(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            members=[writer.subject],
            normalizer_version=FACT_NORMALIZER_VERSION,
            adjudicator_versions=(
                RELATION_APPLICATION_VERSION,
                OBSERVATION_APPLICATION_VERSION,
            ),
        )
        assert head is not None and head["application_id"] == application_id
        assert (
            connection.execute(
                text(
                    "SELECT version_id FROM normalize_observation_staging WHERE application_id=:id"
                ),
                {"id": application_id},
            ).scalar_one()
            == scope.version_id
        )
        require_application_authority_on(
            connection=connection, application_id=application_id
        )


@pytest.mark.parametrize("claims_only", [False, True])
def test_historical_flush_respects_funded_head_and_its_admitted_layers(
    database_engine: Engine, tmp_path: Path, claims_only: bool
) -> None:
    if claims_only:
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                    INSERT INTO deployment_processing_layers (deployment_id, claims_enabled, facts_enabled, changed_at)
                    VALUES (:dep, true, false, clock_timestamp())
                """),
                {"dep": _DEPLOYMENT_ID},
            )
    rig, funded_version, funded_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path / "funded"
    )
    if claims_only:
        with database_engine.begin() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT processing_profile_id FROM managed_ingest_measurements WHERE version_id=:version"
                    ),
                    {"version": funded_version},
                )
                .scalar_one()
                .endswith("-claims-v1")
            )
            connection.execute(
                text(
                    "UPDATE deployment_processing_layers SET facts_enabled=true WHERE deployment_id=:dep"
                ),
                {"dep": _DEPLOYMENT_ID},
            )
    historical = _rig(
        engine=database_engine,
        tmp_path=tmp_path / "historical",
        scope=_V4_SCOPE,
        routes={"text/plain": MarkdownPassthroughConverter()},
    )
    historical_version = historical.upload(
        name="historical.txt", mime="text/plain", content=b"historical assertion"
    )
    assert historical.convert() is RunResultOutcome.ADMISSION_PARKED
    assert historical.meter.drain_once().measurements_accepted == 1
    assert historical.convert() is RunResultOutcome.SUCCEEDED

    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = funded_version
    _, first = writer.stage(day=1)
    writer.version = historical_version
    applications = [first]
    if not claims_only:
        _, second = writer.stage(day=2)
        applications.append(second)
    unit_id = uuid4()
    representation_id = uuid4()
    with database_engine.begin() as connection:
        if claims_only:
            connection.execute(
                text("""
                    INSERT INTO normalize_observation_staging
                        (deployment_id,version_id,application_id,claim_id,subject_entity_id,
                         statement,doc_id,normalizer_version)
                    SELECT deployment_id,:historical,application_id,claim_id,subject_entity_id,
                           statement,doc_id,normalizer_version
                    FROM normalize_observation_staging WHERE application_id=:app
                """),
                {"historical": historical_version, "app": first},
            )
        for sequence, app in enumerate(applications, start=1):
            connection.execute(
                text(
                    "UPDATE fact_applications SET admission_sequence=:sequence WHERE application_id=:app"
                ),
                {"sequence": sequence, "app": app},
            )
        connection.execute(
            text("""
                INSERT INTO obs_flush_entity_units(
                    unit_id,deployment_id,version_id,representation_id,subject_entity_id,
                    normalizer_version,chunker_version,extractor_version,content_hash
                ) VALUES (:unit,:dep,:version,:representation,:subject,:normalizer,'test','test','test')
            """),
            {
                "unit": unit_id,
                "dep": _DEPLOYMENT_ID,
                "version": historical_version,
                "representation": representation_id,
                "subject": writer.subject,
                "normalizer": FACT_NORMALIZER_VERSION,
            },
        )
        connection.execute(
            text("""
                INSERT INTO obs_flush_version_state(
                    deployment_id,version_id,representation_id,normalizer_version,
                    chunker_version,extractor_version,content_hash,fanout_status
                ) VALUES (:dep,:version,:representation,:normalizer,'test','test','test','materialized')
            """),
            {
                "dep": _DEPLOYMENT_ID,
                "version": historical_version,
                "representation": representation_id,
                "normalizer": FACT_NORMALIZER_VERSION,
            },
        )
    stage = PipelineStage.ADJUDICATE_OBSERVATIONS
    lane = ProcessingLane.STEADY
    work = rig.ledger.enqueue(
        work=EnqueueWork(
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.ENTITY,
            target_id=unit_id,
            stage=stage,
            component_version=active_flush_version(FactAdjudicationSettings().engine),
            content_hash=historical_version.hex,
            lane=lane,
            max_attempts=1,
        )
    )
    registry = HandlerRegistry()
    registry.register(
        stage=stage,
        handler=AdjudicateObservationsHandler(
            facts=FactCatalog(engine=database_engine),
            observation_adjudicator=writer.writer,
            profile_refresher=RecordingProfileRefresher(),
            chunk_catalog=ChunkCatalog(engine=database_engine),
            claim_catalog=ClaimCatalog(engine=database_engine),
            chunker_version="test",
        ),
    )
    queue = RecordingTaskQueue()
    worker = Worker(ledger=rig.ledger, registry=registry, queue=queue)

    def run_flush() -> RunResultOutcome:
        return worker.run_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=stage,
            lane=lane,
            processing_id=work.processing_id,
        ).outcome

    if claims_only:
        assert run_flush() is RunResultOutcome.SUCCEEDED
        assert not queue.announcements
        with database_engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT applied_at FROM fact_applications WHERE application_id=:app"
                    ),
                    {"app": first},
                ).scalar_one()
                is not None
            )
            assert not connection.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM normalize_observation_staging WHERE version_id=:version)"
                ),
                {"version": funded_version},
            ).scalar_one()
        return

    second = applications[1]
    scope = dispatch_for_work(engine=database_engine, work=funded_work)
    assert scope is not None
    with bind_provider_dispatch(scope=scope):
        prepared = writer.writer.prepare(
            deployment_id=_DEPLOYMENT_ID, subject_entity_id=writer.subject
        )
    assert prepared is not None and prepared.application_id == first
    assert run_flush() is RunResultOutcome.RETRY_SCHEDULED
    with database_engine.connect() as connection:
        deferred = connection.execute(
            text("""SELECT status, defer_reason, attempts, max_attempts, last_error, not_before
                    FROM processing_state WHERE processing_id=:id"""),
            {"id": work.processing_id},
        ).one()
        assert deferred[:5] == ("pending", "scheduled", 1, 2, None)
        assert deferred.not_before > datetime.now(timezone.utc)
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM fact_applications WHERE applied_at IS NOT NULL"
                )
            ).scalar_one()
            == 0
        )
    assert queue.announcements[0].not_before_snapshot == deferred.not_before

    with bind_provider_dispatch(scope=scope):
        writer.apply(app=first)
    assert (
        writer.decide(
            decision={
                "target": {"new_handle": "later"},
                "new_facts": [
                    {"handle": "later", "assertion_application_id": str(second)}
                ],
            }
        )
        == second
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET not_before=clock_timestamp() WHERE processing_id=:id"
            ),
            {"id": work.processing_id},
        )
    assert run_flush() is RunResultOutcome.SUCCEEDED
    with database_engine.connect() as connection:
        assert list(
            connection.execute(
                text(
                    "SELECT application_id FROM fact_applications WHERE applied_at IS NOT NULL ORDER BY applied_at"
                )
            ).scalars()
        ) == [first, second]


@pytest.mark.parametrize("members", ["funded", "mixed", "expired", "reaped", "retired"])
def test_shared_fact_projection_requires_a_live_quote_at_operator_cost(
    database_engine: Engine, tmp_path: Path, members: str
) -> None:
    legacy_member = members != "funded"
    rig, first_version, first_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=first_work)
    assert scope is not None
    other_version = rig.upload(
        name="other.txt", mime="text/plain", content=b"another shared source"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = first_version
    _, application = writer.stage(day=10)
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO normalize_observation_staging
                (deployment_id,version_id,application_id,claim_id,subject_entity_id,
                 statement,doc_id,normalizer_version)
            SELECT deployment_id,:other,application_id,claim_id,subject_entity_id,
                   statement,doc_id,normalizer_version
            FROM normalize_observation_staging WHERE application_id=:id
            """),
            {"id": application, "other": other_version},
        )
        connection.execute(
            text(
                "UPDATE fact_applications SET admission_sequence=1 WHERE application_id=:id"
            ),
            {"id": application},
        )
        if legacy_member:
            connection.execute(
                text("""
                UPDATE managed_ingest_measurements SET v4_measurement=NULL,
                    v4_dispatch_authorization=NULL, v4_final_tokens=NULL,
                    v4_completed_pages=NULL, provider_cost_tariffs=NULL
                WHERE version_id=:id
                """),
                {"id": other_version},
            )
    if legacy_member:
        flush_version = active_flush_version(FactAdjudicationSettings().engine)
        barriers = []
        for source in (first_version, other_version):
            barrier = EntityObsFlushBarrier(
                deployment_id=_DEPLOYMENT_ID,
                version_id=source,
                representation_id=uuid4(),
                unit_id=uuid4(),
                subject_entity_id=writer.subject,
                normalizer_version=FACT_NORMALIZER_VERSION,
                chunker_version="test",
                extractor_version="test",
                content_hash=source.hex,
                lane=ProcessingLane.STEADY,
                obs_flush_component_version=flush_version,
            )
            barriers.append(barrier)
            with database_engine.begin() as connection:
                connection.execute(
                    text("""
                    INSERT INTO obs_flush_entity_units(
                        unit_id,deployment_id,version_id,representation_id,subject_entity_id,
                        normalizer_version,chunker_version,extractor_version,content_hash
                    ) VALUES (
                        :unit_id,:deployment_id,:version_id,:representation_id,:subject_entity_id,
                        :normalizer_version,:chunker_version,:extractor_version,:content_hash
                    )
                    """),
                    barrier.model_dump(),
                )
                connection.execute(
                    text("""
                    INSERT INTO obs_flush_version_state(
                        deployment_id,version_id,representation_id,normalizer_version,
                        chunker_version,extractor_version,content_hash,fanout_status
                    ) VALUES (
                        :deployment_id,:version_id,:representation_id,:normalizer_version,
                        :chunker_version,:extractor_version,:content_hash,'materialized'
                    )
                    """),
                    barrier.model_dump(),
                )
            rig.ledger.enqueue(
                work=EnqueueWork(
                    deployment_id=_DEPLOYMENT_ID,
                    stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
                    target_kind=ProcessingTarget.ENTITY,
                    target_id=barrier.unit_id,
                    component_version=flush_version,
                    content_hash=barrier.content_hash,
                    lane=ProcessingLane.STEADY,
                )
            )
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
                WHERE target_id=:id AND stage='adjudicate_observations'
                """),
                {"id": barriers[1].unit_id},
            )
        entity_work = rig.ledger.claim_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
            lane=ProcessingLane.STEADY,
        )
        assert isinstance(entity_work, ClaimedWork)
        if members in {"expired", "reaped", "retired"}:
            with database_engine.begin() as connection:
                connection.execute(
                    text("""
                    UPDATE managed_ingest_measurements SET v4_dispatch_authorization=jsonb_set(
                        v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
                    WHERE version_id=:version
                    """),
                    {
                        "expired": (
                            datetime.now(timezone.utc) - timedelta(minutes=1)
                        ).isoformat(),
                        "version": first_version,
                    },
                )
            with pytest.raises(
                ProviderDispatchDenied, match="outside its admitted quote"
            ):
                dispatch_for_work(engine=database_engine, work=entity_work)
            if members == "expired":
                assert (
                    rig.ledger.fail(
                        processing_id=entity_work.processing_id,
                        attempt=entity_work.attempt,
                        error="test expired dispatch",
                        retryable=False,
                    )
                    is None
                )
            elif members == "reaped":
                with database_engine.begin() as connection:
                    connection.execute(
                        text("""
                        UPDATE processing_state SET max_attempts=attempts,
                            lease_until=clock_timestamp()-interval '1 second'
                        WHERE processing_id=:id
                        """),
                        {"id": entity_work.processing_id},
                    )
                (reaped,) = rig.ledger.reap_expired_leases(
                    deployment_id=_DEPLOYMENT_ID,
                    stages=[PipelineStage.ADJUDICATE_OBSERVATIONS],
                )
                assert (
                    reaped.work.processing_id == entity_work.processing_id
                    and not reaped.requeued
                )
            else:
                with (
                    database_engine.begin() as connection,
                    bind_provider_dispatch(scope=scope),
                ):
                    writer.catalog.admit_head(
                        connection=connection,
                        deployment_id=_DEPLOYMENT_ID,
                        members=[writer.subject],
                        normalizer_version=FACT_NORMALIZER_VERSION,
                        adjudicator_versions=(
                            RELATION_APPLICATION_VERSION,
                            OBSERVATION_APPLICATION_VERSION,
                        ),
                    )
            with database_engine.connect() as connection:
                assert (
                    connection.execute(
                        text(
                            "SELECT version_id FROM normalize_observation_staging WHERE application_id=:id"
                        ),
                        {"id": application},
                    ).scalar_one()
                    == other_version
                )
            historical = rig.ledger.claim_one(
                deployment_id=_DEPLOYMENT_ID,
                stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
                lane=ProcessingLane.STEADY,
            )
            assert isinstance(historical, ClaimedWork)
            assert historical.target_id == barriers[1].unit_id
            assert dispatch_for_work(engine=database_engine, work=historical) is None
            assert (
                len(
                    writer.writer.drain(
                        deployment_id=_DEPLOYMENT_ID,
                        subject_entity_id=writer.subject,
                        meter=NoopCostMeter(),
                        call_key="historical-recheck",
                    )
                )
                == 1
            )
            assert (
                len(
                    rig.ledger.complete_entity_obs_flush(
                        processing_id=historical.processing_id,
                        attempt=historical.attempt,
                        barrier=barriers[1],
                    )
                )
                == 2
            )
            return
        with bind_provider_dispatch(scope=scope):
            with attribute_application(application_id=application):
                assert issue_provider_call(provider="openrouter", model="model") is None
            (fact_id,) = writer.writer.drain(
                deployment_id=_DEPLOYMENT_ID,
                subject_entity_id=writer.subject,
                meter=NoopCostMeter(),
                call_key="shared-projection",
            )
        assert fact_id
        outcomes = rig.ledger.complete_entity_obs_flush(
            processing_id=entity_work.processing_id,
            attempt=entity_work.attempt,
            barrier=barriers[0],
        )
        assert len(outcomes) == 4
    else:
        with bind_provider_dispatch(scope=scope):
            with attribute_application(application_id=application):
                assert issue_provider_call(provider="openrouter", model="model") is None
            (fact_id,) = writer.writer.drain(
                deployment_id=_DEPLOYMENT_ID,
                subject_entity_id=writer.subject,
                meter=NoopCostMeter(),
                call_key="shared-projection",
            )
        assert fact_id
    projection = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.LABEL_RELATION,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(projection, ClaimedWork)
    assert projection.target_id == application
    projected_scope = dispatch_for_work(engine=database_engine, work=projection)
    assert projected_scope is not None and not projected_scope.chargeable
    with bind_provider_dispatch(scope=projected_scope), operator_provider_work():
        assert issue_provider_call(provider="openrouter", model="embed") is None
    if not legacy_member:
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE managed_ingest_measurements SET v4_dispatch_authorization=jsonb_set(
                    v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
                WHERE version_id=:version
                """),
                {
                    "expired": (
                        datetime.now(timezone.utc) - timedelta(minutes=1)
                    ).isoformat(),
                    "version": projected_scope.version_id,
                },
            )
        with bind_provider_dispatch(scope=projected_scope), operator_provider_work():
            with pytest.raises(ProjectionAuthorityChanged, match="authority changed"):
                issue_provider_call(provider="openrouter", model="embed")
        replacement = dispatch_for_work(engine=database_engine, work=projection)
        assert (
            replacement is not None
            and replacement.version_id != projected_scope.version_id
        )
        projected_scope = replacement
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE managed_ingest_measurements SET v4_dispatch_authorization=jsonb_set(
                v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
            WHERE v4_dispatch_authorization IS NOT NULL
            """),
            {
                "expired": (
                    datetime.now(timezone.utc) - timedelta(minutes=1)
                ).isoformat()
            },
        )
    with pytest.raises(ProviderDispatchDenied, match="outside its admitted quote"):
        dispatch_for_work(engine=database_engine, work=projection)
    with bind_provider_dispatch(scope=projected_scope), operator_provider_work():
        with pytest.raises(ProviderDispatchDenied, match="admission is unavailable"):
            issue_provider_call(provider="openrouter", model="embed")


def test_terminal_success_rechecks_projection_dependencies(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = version_id
    _, application_id = writer.stage(day=1)
    with database_engine.begin() as connection:
        bind_projection_source_on(
            connection=connection,
            deployment_id=_DEPLOYMENT_ID,
            application_id=application_id,
        )
    rig.ledger.enqueue(
        work=EnqueueWork(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.LABEL_RELATION,
            target_kind=ProcessingTarget.FACT_APPLICATION,
            target_id=application_id,
            component_version="test-projection",
            content_hash=application_id.hex,
            lane=ProcessingLane.STEADY,
        )
    )
    rig.ledger.complete(processing_id=work.processing_id, attempt=work.attempt)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    result = rig.meter.drain_once()
    assert (result.outcomes_accepted, result.costs_accepted) == (0, 0)
    assert not rig.receipts.v4_outcome_attempts
    projection = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.LABEL_RELATION,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(projection, ClaimedWork)
    scope = dispatch_for_work(engine=database_engine, work=projection)
    assert scope is not None and scope.version_id == version_id
    scope.issue(provider="openrouter", model="embed", unit=None).record(
        native_id="projection", cost_usd=Decimal("0.001")
    )
    rig.ledger.complete(
        processing_id=projection.processing_id, attempt=projection.attempt
    )
    completed = rig.meter.drain_once()
    assert (completed.outcomes_accepted, completed.costs_accepted) == (1, 1)
    (outcome,) = rig.receipts.v4_outcome_attempts
    with pytest.raises(ProviderDispatchDenied, match="outside its admitted quote"):
        dispatch_for_work(engine=database_engine, work=work)
    (proof,) = rig.receipts.provider_cost_attempts
    assert proof.provider_cost_usd == "0.001"
    assert proof.outcome_digest == v4_receipt_digest(receipt=outcome)
    assert rig.receipts.v4_outcome_attempts == [outcome]


def test_expired_worker_drain_cannot_succeed_with_pending_fact_application(
    database_engine: Engine, tmp_path: Path
) -> None:
    _, version_id, work = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None and scope.authorization is not None
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = version_id
    _, application_id = writer.stage(day=1)
    expires = datetime.now(timezone.utc) - timedelta(minutes=1)
    authorization = scope.authorization.model_copy(
        update={"dispatch_expires_at": expires}
    )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE managed_ingest_measurements
            SET v4_dispatch_authorization = CAST(:authorization AS jsonb)
            WHERE version_id = :version
            """),
            {"authorization": authorization.model_dump_json(), "version": version_id},
        )
    with (
        bind_provider_dispatch(scope=replace(scope, authorization=authorization)),
        pytest.raises(ProviderDispatchDenied, match="dispatch quote expired"),
    ):
        writer.writer.drain(
            deployment_id=_DEPLOYMENT_ID,
            subject_entity_id=writer.subject,
            meter=NoopCostMeter(),
            call_key="expired-observation-flush",
        )
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT applied_at FROM fact_applications WHERE application_id = :id"
                ),
                {"id": application_id},
            ).scalar_one()
            is None
        )


@pytest.mark.parametrize(
    (
        "reuse_before_replacement",
        "failed_old_projection",
        "obsolete_failed_later",
        "keeps_unrelated_fact",
    ),
    [
        (False, False, False, False),
        (True, False, False, False),
        (True, True, False, False),
        (True, False, True, False),
        (True, False, True, True),
    ],
)
def test_projection_revision_and_readiness_follow_the_latest_application(
    database_engine: Engine,
    tmp_path: Path,
    reuse_before_replacement: bool,
    failed_old_projection: bool,
    obsolete_failed_later: bool,
    keeps_unrelated_fact: bool,
) -> None:
    rig, first_version, first_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    first = dispatch_for_work(engine=database_engine, work=first_work)
    assert first is not None
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = first_version
    _, older = writer.stage(day=10)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE fact_applications SET admission_sequence=1 WHERE application_id=:id"
            ),
            {"id": older},
        )
    with bind_provider_dispatch(scope=first):
        (fact_id,) = writer.writer.drain(
            deployment_id=_DEPLOYMENT_ID,
            subject_entity_id=writer.subject,
            meter=NoopCostMeter(),
            call_key="first-projection",
        )

    second_version = rig.upload(
        name="other.txt", mime="text/plain", content=b"a different source"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    second_work = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(second_work, ClaimedWork)
    second = dispatch_for_work(engine=database_engine, work=second_work)
    assert second is not None and second.version_id == second_version
    writer.version = second_version
    claim, newer = writer.stage(day=12)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE fact_applications SET admission_sequence=2 WHERE application_id=:id"
            ),
            {"id": newer},
        )

    def attach_reused_source() -> UUID:
        version_id = rig.upload(
            name="reused.txt", mime="text/plain", content=b"a later reusable source"
        )
        assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
        assert rig.meter.drain_once().measurements_accepted == 1
        assert rig.convert() is RunResultOutcome.SUCCEEDED
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                INSERT INTO normalize_observation_staging
                    (deployment_id,version_id,application_id,claim_id,subject_entity_id,
                     doc_id,normalizer_version)
                SELECT app.deployment_id,:version,app.application_id,app.claim_id,
                       app.subject_entity_id,claim.doc_id,app.normalizer_version
                FROM fact_applications app JOIN claims claim USING (deployment_id,claim_id)
                WHERE app.application_id=:app
                """),
                {"version": version_id, "app": older},
            )
            register_reused_projection_dependencies_on(
                connection=connection,
                deployment_id=_DEPLOYMENT_ID,
                version_ids=[version_id],
                normalizer_version=FACT_NORMALIZER_VERSION,
            )
        return version_id

    original_status = "dead_letter" if failed_old_projection else "succeeded"
    reused_version: UUID | None = None
    if reuse_before_replacement and not obsolete_failed_later:
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE processing_state SET status=CAST(:status AS processing_status),
                    finished_at=clock_timestamp()
                WHERE stage='label_relation' AND target_id=:id
                """),
                {"id": older, "status": original_status},
            )
    if reuse_before_replacement:
        reused_version = attach_reused_source()
    if keeps_unrelated_fact:
        with database_engine.begin() as connection:
            # The earlier owner can still project another fact outside this receipt.
            connection.execute(
                text("""
                INSERT INTO managed_provider_projection_facts
                    (deployment_id, kind, fact_id, application_id, revision_digest)
                SELECT deployment_id, kind, :other_fact, application_id, revision_digest
                FROM managed_provider_projection_facts WHERE fact_id=:reused_fact
                """),
                {"reused_fact": fact_id, "other_fact": uuid4()},
            )
    with bind_provider_dispatch(scope=second):
        assert (
            writer.decide(
                decision={
                    "target": {"fact_id": str(fact_id)},
                    "window": {
                        "window": {
                            "valid_from": "2022-05-12T00:00:00Z",
                            "valid_until": "2022-05-13T00:00:00Z",
                            "valid_precision": "day",
                        },
                        "supporting_claim_ids": [str(claim)],
                    },
                }
            )
            == newer
        )
        assert writer.apply(app=newer)["fact_id"] == str(fact_id)
    if obsolete_failed_later:
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE processing_state SET status='dead_letter', finished_at=clock_timestamp()
                WHERE stage='label_relation' AND target_id=:id
                """),
                {"id": older},
            )
    original_failed = failed_old_projection or obsolete_failed_later
    facts = FactCatalog(engine=database_engine)
    with facts.label_lock(
        deployment_id=_DEPLOYMENT_ID, relation_ids=(), observation_ids=(fact_id,)
    ):
        for app, owned_only, expected in (
            (older, True, ()),
            (newer, True, (fact_id,)),
            (None, False, ()),
        ):
            assert facts.projection_batch(
                deployment_id=_DEPLOYMENT_ID,
                application_id=app,
                owned_only=owned_only,
                relation_ids=(),
                observation_ids=(fact_id,),
            ) == ((), expected)

    if not reuse_before_replacement:
        reused_version = attach_reused_source()
    assert reused_version is not None
    version_stage = "test-version-label"
    for version_id in (first_version, reused_version):
        rig.ledger.enqueue(
            work=EnqueueWork(
                deployment_id=_DEPLOYMENT_ID,
                stage=PipelineStage.LABEL_RELATION,
                target_kind=ProcessingTarget.DOCUMENT_VERSION,
                target_id=version_id,
                component_version=version_stage,
                content_hash=version_id.hex,
                lane=ProcessingLane.STEADY,
            )
        )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
            WHERE stage='label_relation' AND target_id=ANY(:finished)
            """),
            {
                "finished": [first_version, reused_version]
                + ([] if original_failed else [older])
            },
        )
    readiness = PipelineReadinessCatalog(
        engine=database_engine,
        expected_components={PipelineStage.LABEL_RELATION: version_stage},
    )
    requirements = ReadinessRequirements(
        pipeline=True, p1=False, live_graph=False, p3=False
    )
    report = readiness.inspect(
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(first_version, reused_version),
        require=requirements,
    )
    assert len(report.versions) == 2
    assert all(not version.ready for version in report.versions)
    stages = {
        version.version_id: version.stages[0].status for version in report.versions
    }
    assert stages[first_version] == ("dead_letter" if original_failed else "pending")
    assert stages[reused_version] == "pending"
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
            WHERE stage='label_relation' AND target_id=:id
            """),
            {"id": newer},
        )
    report = readiness.inspect(
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(first_version, reused_version),
        require=requirements,
    )
    ready = {version.version_id: version.ready for version in report.versions}
    assert ready == {first_version: not original_failed, reused_version: True}
    if keeps_unrelated_fact:
        with database_engine.begin() as connection:
            measurement_id = connection.execute(
                text(
                    "SELECT measurement_id FROM managed_ingest_measurements WHERE version_id=:version"
                ),
                {"version": reused_version},
            ).scalar_one()
            assert (
                persist_managed_terminal_on(
                    connection=connection,
                    measurement_id=measurement_id,
                    version_id=str(reused_version),
                    outcome="failed",
                    completed_at=datetime.now(timezone.utc),
                    reason_code="pipeline_terminal_failure",
                    projection_failure_component=version_stage,
                )
                == 0
            )


def test_attaching_existing_fact_waits_for_its_prior_projection(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, first_version, initial_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    first_scope = dispatch_for_work(engine=database_engine, work=initial_work)
    assert first_scope is not None
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = first_version
    _, creation = writer.stage(day=10)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE fact_applications SET admission_sequence=1 WHERE application_id=:app"
            ),
            {"app": creation},
        )
    with bind_provider_dispatch(scope=first_scope):
        (fact_id,) = writer.writer.drain(
            deployment_id=_DEPLOYMENT_ID,
            subject_entity_id=writer.subject,
            meter=NoopCostMeter(),
            call_key="initial-pending-label",
        )
    supported_version = rig.upload(
        name="additional-support.txt",
        mime="text/plain",
        content=b"a new supporting source",
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    support_work = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(support_work, ClaimedWork)
    support_scope = dispatch_for_work(engine=database_engine, work=support_work)
    assert support_scope is not None and support_scope.version_id == supported_version
    writer.version = supported_version
    _, attachment = writer.stage(day=14)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE fact_applications SET admission_sequence=2 WHERE application_id=:app"
            ),
            {"app": attachment},
        )
    with bind_provider_dispatch(scope=support_scope):
        assert (
            writer.decide(decision={"target": {"fact_id": str(fact_id)}}) == attachment
        )
        assert writer.apply(app=attachment)["created_fact_ids"] == []

    label_version = "meter-attachment"
    rig.ledger.enqueue(
        work=EnqueueWork(
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.DOCUMENT_VERSION,
            target_id=supported_version,
            stage=PipelineStage.LABEL_RELATION,
            lane=ProcessingLane.STEADY,
            component_version=label_version,
            content_hash="test",
        )
    )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
            WHERE stage='label_relation' AND target_id=ANY(:finished)
            """),
            {"finished": [attachment, supported_version]},
        )
        assert (
            connection.execute(
                text("""
            SELECT status::text FROM processing_state WHERE stage='label_relation' AND target_id=:app
            """),
                {"app": creation},
            ).scalar_one()
            == "pending"
        )
    meter = ManagedMeterCatalog(
        engine=database_engine,
        receipts=rig.receipts,
        deliver_provider_cost=lambda evidence: rig.receipts.acknowledge_provider_cost(
            evidence=evidence
        ),
        readiness=PipelineReadinessCatalog(
            engine=database_engine,
            expected_components={PipelineStage.LABEL_RELATION: label_version},
        ),
    )
    _due(engine=database_engine)
    held = meter.drain_once()
    assert held.outcomes_created == 0 and held.costs_accepted == 0
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
            WHERE stage='label_relation' AND target_id=:app
            """),
            {"app": creation},
        )
    _due(engine=database_engine)
    settled = meter.drain_once()
    assert settled.outcomes_accepted == 1 and settled.costs_accepted == 1
    assert rig.receipts.provider_cost_attempts[0].document_version_id == str(
        supported_version
    )
    assert rig.receipts.provider_cost_attempts[0].provider_cost_usd == "0"


@pytest.mark.parametrize(
    ("attach_before_split", "historical_split"),
    [(False, False), (True, False), (False, True), (True, True)],
)
def test_reused_projection_follows_current_support_after_a_split(
    database_engine: Engine,
    tmp_path: Path,
    attach_before_split: bool,
    historical_split: bool,
) -> None:
    rig, source_version, paid_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=paid_work)
    assert scope is not None
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = source_version

    def stage(day: int, sequence: int) -> UUID:
        _, app = writer.stage(day=day)
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE fact_applications SET admission_sequence=:sequence WHERE application_id=:app"
                ),
                {"app": app, "sequence": sequence},
            )
        return app

    initial = stage(10, 1)
    with bind_provider_dispatch(scope=scope):
        (old_fact,) = writer.writer.drain(
            deployment_id=_DEPLOYMENT_ID,
            subject_entity_id=writer.subject,
            meter=NoopCostMeter(),
            call_key="initial-support",
        )
    later = stage(14, 2)
    with bind_provider_dispatch(scope=scope):
        assert writer.decide(decision={"target": {"fact_id": str(old_fact)}}) == later
        applied = writer.apply(app=later)
        assert applied["changed_fact_ids"] == [str(old_fact)]

    reused_version = rig.upload(
        name="split-reuse.txt",
        mime="text/plain",
        content=b"a reused assertion after a split",
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED

    def enroll() -> None:
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                INSERT INTO normalize_observation_staging
                    (deployment_id,version_id,application_id,claim_id,subject_entity_id,
                     doc_id,normalizer_version)
                SELECT app.deployment_id,:version,app.application_id,app.claim_id,
                       app.subject_entity_id,claim.doc_id,app.normalizer_version
                FROM fact_applications app JOIN claims claim USING (deployment_id,claim_id)
                WHERE app.application_id=:app
                """),
                {"version": reused_version, "app": later},
            )
            register_reused_projection_dependencies_on(
                connection=connection,
                deployment_id=_DEPLOYMENT_ID,
                version_ids=[reused_version],
                normalizer_version=FACT_NORMALIZER_VERSION,
            )

    version_label = "split-version-label"
    labels = rig.ledger.enqueue(
        work=EnqueueWork(
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.DOCUMENT_VERSION,
            target_id=reused_version,
            stage=PipelineStage.LABEL_RELATION,
            component_version=version_label,
            content_hash="test",
            lane=ProcessingLane.STEADY,
        )
    )
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
            WHERE stage='label_relation' AND (processing_id=:labels OR target_id=ANY(:finished))
            """),
            {"labels": labels.processing_id, "finished": [initial, later]},
        )
    readiness = PipelineReadinessCatalog(
        engine=database_engine,
        expected_components={PipelineStage.LABEL_RELATION: version_label},
    )

    def label_status() -> str:
        inspection = readiness.inspect(
            deployment_id=_DEPLOYMENT_ID,
            version_ids=(reused_version,),
            require=ReadinessRequirements(
                pipeline=True, p1=False, live_graph=False, p3=False
            ),
        )
        return inspection.versions[0].stages[0].status

    if attach_before_split:
        enroll()
        assert label_status() == "succeeded"
    split_scope = scope
    if historical_split:
        historical = _rig(
            engine=database_engine,
            tmp_path=tmp_path / "historical",
            scope=_V4_SCOPE,
            routes={"text/plain": MarkdownPassthroughConverter()},
        )
        historical_version = historical.upload(
            name="historical-v4.txt",
            mime="text/plain",
            content=b"a historical funded admission",
        )
        assert historical.convert() is RunResultOutcome.ADMISSION_PARKED
        assert historical.meter.drain_once().measurements_accepted == 1
        assert historical.convert() is RunResultOutcome.SUCCEEDED
        writer.version = historical_version
        split_scope = None
    split = stage(12, 3)
    with bind_provider_dispatch(scope=split_scope):
        assert (
            writer.decide(
                decision={
                    "target": {"new_handle": "middle"},
                    "new_facts": [
                        {"handle": "middle", "assertion_application_id": str(split)},
                        {"handle": "later", "assertion_application_id": str(later)},
                    ],
                    "support_moves": [
                        {
                            "application_id": str(later),
                            "expected_fact_id": str(old_fact),
                            "target": {"new_handle": "later"},
                        }
                    ],
                }
            )
            == split
        )
        writer.apply(app=split)

    if not attach_before_split:
        enroll()

    assert label_status() == "pending"
    if historical_split:
        with database_engine.connect() as connection:
            processing_id = connection.execute(
                text(
                    "SELECT processing_id FROM processing_state WHERE stage='label_relation' AND target_id=:split"
                ),
                {"split": split},
            ).scalar_one()
        pending = rig.ledger.claim_one(
            deployment_id=_DEPLOYMENT_ID,
            stage=PipelineStage.LABEL_RELATION,
            lane=ProcessingLane.STEADY,
            processing_id=processing_id,
        )
        assert isinstance(pending, ClaimedWork)
        repair = dispatch_for_work(engine=database_engine, work=pending)
        # Both live sources support the repaired fact after the split.
        assert repair is not None and repair.version_id in {
            source_version,
            reused_version,
        }
        assert not repair.chargeable
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE managed_ingest_measurements SET v4_dispatch_authorization=jsonb_set(
                    v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
                WHERE version_id=:version
                """),
                {
                    "version": source_version,
                    "expired": (
                        datetime.now(timezone.utc) - timedelta(minutes=1)
                    ).isoformat(),
                },
            )
        successor = dispatch_for_work(engine=database_engine, work=pending)
        assert successor is not None and successor.version_id == reused_version
        assert not successor.chargeable
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE processing_state SET status='succeeded', finished_at=clock_timestamp()
            WHERE stage='label_relation' AND target_id=:split
            """),
            {"split": split},
        )
        assert (
            connection.execute(
                text("""
            SELECT count(*) FROM managed_provider_projection_sources source
            JOIN managed_ingest_measurements measurement USING (measurement_id)
            WHERE source.application_id=:initial AND source.chargeable AND measurement.version_id=:version
            """),
                {"initial": initial, "version": source_version},
            ).scalar_one()
            == 1
        )
    assert label_status() == "succeeded"


def test_application_dispatch_locks_the_attempt_before_the_application(
    database_engine: Engine, tmp_path: Path
) -> None:
    _, version_id, work = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = version_id
    _, application = writer.stage(day=1)
    attempting_lease = Event()

    def observe(connection, cursor, statement, parameters, context, executemany):
        if (
            "SELECT lease_until FROM processing_state" in statement
            and "FOR SHARE" in statement
        ):
            attempting_lease.set()

    def issue():
        with (
            bind_provider_dispatch(scope=scope),
            attribute_application(application_id=application),
        ):
            return issue_provider_call(provider="openrouter", model="model")

    event.listen(database_engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with database_engine.begin() as reaper:
                reaper.execute(
                    text(
                        "SELECT processing_id FROM processing_state WHERE processing_id=:id FOR UPDATE"
                    ),
                    {"id": work.processing_id},
                )
                pending = executor.submit(issue)
                assert attempting_lease.wait(timeout=5)
                reaper.execute(
                    text(
                        "SELECT application_id FROM fact_applications WHERE application_id=:id FOR UPDATE NOWAIT"
                    ),
                    {"id": application},
                )
            assert pending.result(timeout=5) is not None
    finally:
        event.remove(database_engine, "before_cursor_execute", observe)


def test_normalization_terminal_check_skips_a_locked_claim_attempt(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, _ = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = version_id
    claims = (writer.stage(day=1)[0], writer.stage(day=2)[0])
    readiness = PipelineReadinessCatalog(
        engine=database_engine,
        expected_components={
            PipelineStage.EXTRACT_CLAIMS: "test",
            PipelineStage.NORMALIZE_RELATIONS: FACT_NORMALIZER_VERSION,
        },
    )
    with database_engine.begin() as connection:
        representation_id = connection.execute(
            text(
                "SELECT representation_id FROM document_representations WHERE version_id=:version"
            ),
            {"version": version_id},
        ).scalar_one()
        connection.execute(
            text(
                "UPDATE document_versions SET current_representation_id=:rep WHERE version_id=:version"
            ),
            {"rep": representation_id, "version": version_id},
        )
        for ordinal, claim in enumerate(claims):
            connection.execute(
                text("""
                UPDATE chunks SET version_id=:version, representation_id=:rep,
                                  chunker_version=:chunker, ordinal=:ordinal
                WHERE chunk_id IN (SELECT chunk_id FROM chunk_claims WHERE claim_id=:claim)
                """),
                {
                    "version": version_id,
                    "rep": representation_id,
                    "claim": claim,
                    "chunker": packing_generation(params=ChunkerParams()),
                    "ordinal": ordinal,
                },
            )
    attempts = sorted(
        rig.ledger.enqueue(
            work=EnqueueWork(
                deployment_id=_DEPLOYMENT_ID,
                target_kind=ProcessingTarget.CLAIM,
                target_id=claim,
                stage=PipelineStage.NORMALIZE_RELATIONS,
                component_version=FACT_NORMALIZER_VERSION,
                content_hash="test",
                lane=ProcessingLane.STEADY,
            )
        ).processing_id
        for claim in claims
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET status='dead_letter' WHERE processing_id=ANY(:ids)"
            ),
            {"ids": attempts},
        )
    lock = text(
        "SELECT processing_id FROM processing_state WHERE processing_id=:id FOR UPDATE"
    )
    with database_engine.begin() as fanout:
        fanout.execute(lock, {"id": attempts[1]})
        with database_engine.begin() as meter:
            meter.exec_driver_sql("SET LOCAL lock_timeout='2s'")
            assert not readiness.normalization_failed_on(
                connection=meter, deployment_id=_DEPLOYMENT_ID, version_id=version_id
            )
        fanout.execute(lock, {"id": attempts[0]})
    with database_engine.begin() as meter:
        assert readiness.normalization_failed_on(
            connection=meter, deployment_id=_DEPLOYMENT_ID, version_id=version_id
        )


def test_sibling_normalization_finishes_staging_before_fencing_projections(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, first_version, paid_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=paid_work)
    assert scope is not None
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = first_version
    claim, app = writer.stage(day=10)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE fact_applications SET admission_sequence=1 WHERE application_id=:app"
            ),
            {"app": app},
        )
    with bind_provider_dispatch(scope=scope):
        (fact_id,) = writer.writer.drain(
            deployment_id=_DEPLOYMENT_ID,
            subject_entity_id=writer.subject,
            meter=NoopCostMeter(),
            call_key="sibling-normalization",
        )

    second_version = rig.upload(
        name="sibling.txt", mime="text/plain", content=b"a sibling reusing the claim"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    writer.version = second_version
    another_claim, _ = writer.stage(day=12)
    with database_engine.begin() as connection:
        source_rows = {
            row["version_id"]: row
            for row in connection.execute(
                text("""
                SELECT version_id, representation_id, doc_id
                FROM document_representations JOIN document_versions USING (deployment_id, version_id)
                WHERE version_id=ANY(:versions)
                """),
                {"versions": [first_version, second_version]},
            ).mappings()
        }
        for version_id, existing_claim in (
            (first_version, claim),
            (second_version, another_claim),
        ):
            chunk = connection.execute(
                text("""
                UPDATE chunks SET version_id=:version, representation_id=:representation,
                                  chunker_version='test'
                WHERE chunk_id=(SELECT chunk_id FROM chunk_claims WHERE claim_id=:claim)
                RETURNING chunk_id
                """),
                {
                    "version": version_id,
                    "representation": source_rows[version_id]["representation_id"],
                    "claim": existing_claim,
                },
            ).scalar_one()
            connection.execute(
                text("UPDATE chunk_claims SET claim_id=:claim WHERE chunk_id=:chunk"),
                {"claim": claim, "chunk": chunk},
            )
    first_source = source_rows[first_version]
    barrier = ClaimNormalizeBarrier(
        deployment_id=_DEPLOYMENT_ID,
        version_id=first_version,
        representation_id=first_source["representation_id"],
        doc_id=first_source["doc_id"],
        chunker_version="test",
        extractor_version="test",
        content_hash="test",
        lane=ProcessingLane.STEADY,
        normalize_component_version=FACT_NORMALIZER_VERSION,
        obs_flush_component_version=active_flush_version(
            FactAdjudicationSettings().engine
        ),
    )
    normalizer = rig.ledger.enqueue(
        work=EnqueueWork(
            deployment_id=_DEPLOYMENT_ID,
            target_kind=ProcessingTarget.CLAIM,
            target_id=claim,
            stage=PipelineStage.NORMALIZE_RELATIONS,
            component_version=FACT_NORMALIZER_VERSION,
            content_hash="test",
            lane=ProcessingLane.STEADY,
        )
    )
    running = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.NORMALIZE_RELATIONS,
        lane=ProcessingLane.STEADY,
        processing_id=normalizer.processing_id,
    )
    assert isinstance(running, ClaimedWork)
    monkeypatch.setattr(work_ledger, "_extract_barrier_ready", lambda **_: True)
    stage_sibling = work_ledger._enqueue_entity_obs_flush_fanout
    staged: list[UUID] = []
    first_staged = Event()
    publication_finished = Event()

    def stage_and_wait(**kwargs: Any) -> list[EnqueueOutcome]:
        outcomes = stage_sibling(**kwargs)
        staged.append(kwargs["version_id"])
        if len(staged) == 1:
            first_staged.set()
            assert publication_finished.wait(timeout=10)
        return outcomes

    monkeypatch.setattr(work_ledger, "_enqueue_entity_obs_flush_fanout", stage_and_wait)
    with ThreadPoolExecutor(max_workers=1) as executor:
        completion = executor.submit(
            rig.ledger.complete_claim_normalize,
            processing_id=running.processing_id,
            attempt=running.attempt,
            barrier=barrier,
        )
        try:
            assert first_staged.wait(timeout=10)
            # A concurrent fact publisher already owns a fact lock when it
            # needs the deployment dependency fence. The first sibling must
            # leave that fence free until all siblings have staged.
            with FactCatalog(engine=database_engine).label_lock(
                deployment_id=_DEPLOYMENT_ID,
                relation_ids=(),
                observation_ids=(fact_id,),
            ):
                with database_engine.begin() as publisher:
                    publisher.exec_driver_sql("SET LOCAL lock_timeout='2s'")
                    lock_projection_dependencies_on(
                        connection=publisher, deployment_id=_DEPLOYMENT_ID
                    )
        finally:
            publication_finished.set()
        completion.result(timeout=10)
    assert set(staged) == {first_version, second_version}
    with database_engine.connect() as connection:
        assert set(
            connection.execute(
                text("""
            SELECT measurement.version_id FROM managed_provider_projection_reuse reuse
            JOIN managed_ingest_measurements measurement USING (measurement_id)
            WHERE reuse.coordinate_id=:app AND reuse.follows_support
            """),
                {"app": app},
            )
            .scalars()
            .all()
        ) == {first_version, second_version}


@pytest.mark.parametrize(
    ("later_fanout", "stale_readiness", "fanout_before_expiry", "early_terminal"),
    [
        (False, False, False, False),
        (True, False, False, False),
        (True, True, False, False),
        (True, False, True, False),
        (True, False, True, True),
    ],
)
def test_expired_normalization_rebinds_to_an_admitted_reused_occurrence(
    database_engine: Engine,
    tmp_path: Path,
    later_fanout: bool,
    stale_readiness: bool,
    fanout_before_expiry: bool,
    early_terminal: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig, old_version, _ = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = old_version
    claim_id, _ = writer.stage(day=1)
    new_version = rig.upload(
        name="reuse.txt", mime="text/plain", content=b"a new live source"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    chunker_version = packing_generation(params=ChunkerParams())
    with database_engine.begin() as connection:
        new_representation = connection.execute(
            text(
                "SELECT representation_id FROM document_representations WHERE version_id=:version"
            ),
            {"version": new_version},
        ).scalar_one()
        connection.execute(
            text(
                "UPDATE document_versions SET current_representation_id=:rep WHERE version_id=:version"
            ),
            {"rep": new_representation, "version": new_version},
        )
        connection.execute(
            text("""
            UPDATE chunks SET version_id=:version, representation_id=:rep, chunker_version=:chunker
            WHERE chunk_id IN (SELECT chunk_id FROM chunk_claims WHERE claim_id=:claim)
            """),
            {
                "version": new_version,
                "rep": new_representation,
                "claim": claim_id,
                "chunker": chunker_version,
            },
        )
        original = connection.execute(
            text("""
            SELECT output FROM normalization_outputs WHERE deployment_id=:dep AND claim_id=:claim
            """),
            {"dep": _DEPLOYMENT_ID, "claim": claim_id},
        ).scalar_one()
    old_work = EnqueueWork(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.NORMALIZE_RELATIONS,
        target_kind=ProcessingTarget.CLAIM,
        target_id=claim_id,
        component_version=FACT_NORMALIZER_VERSION,
        content_hash="old-source",
        lane=ProcessingLane.STEADY,
        payload={
            "version_id": str(old_version),
            "representation_id": str(uuid4()),
            "claim_id": str(claim_id),
            "extractor_version": "test",
            "chunker_version": chunker_version,
        },
    )
    row = rig.ledger.enqueue(work=old_work)
    claimed = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.NORMALIZE_RELATIONS,
        lane=ProcessingLane.STEADY,
        processing_id=row.processing_id,
    )
    assert isinstance(claimed, ClaimedWork)
    readiness = PipelineReadinessCatalog(
        engine=database_engine,
        expected_components={
            PipelineStage.EXTRACT_CLAIMS: "test",
            PipelineStage.NORMALIZE_RELATIONS: FACT_NORMALIZER_VERSION,
        },
    )
    if later_fanout:
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE processing_state SET status='dead_letter', finished_at=clock_timestamp() WHERE processing_id=:id"
                ),
                {"id": row.processing_id},
            )
    new_work = old_work.model_copy(
        update={
            "payload": {
                **(old_work.payload or {}),
                "version_id": str(new_version),
                "representation_id": str(new_representation),
            }
        }
    )
    if fanout_before_expiry:
        assert rig.ledger.enqueue(work=new_work).processing_id == row.processing_id
        assert (
            rig.ledger.claim_one(
                deployment_id=_DEPLOYMENT_ID,
                stage=PipelineStage.NORMALIZE_RELATIONS,
                lane=ProcessingLane.STEADY,
                processing_id=row.processing_id,
            )
            is None
        )
        before_expiry = readiness.inspect(
            deployment_id=_DEPLOYMENT_ID,
            version_ids=(new_version,),
            require=ReadinessRequirements(
                pipeline=True, p1=False, live_graph=False, p3=False
            ),
        )
        assert any(
            stage.stage == PipelineStage.NORMALIZE_RELATIONS
            and stage.status == "pending"
            for stage in before_expiry.versions[0].stages
        )
    if stale_readiness:
        inspect = readiness.inspect
        snapshot = inspect(
            deployment_id=_DEPLOYMENT_ID,
            version_ids=(new_version,),
            require=ReadinessRequirements(
                pipeline=True, p1=False, live_graph=False, p3=False
            ),
        )
        version = snapshot.versions[0]
        stale_stage = [
            stage.model_copy(update={"status": "dead_letter"})
            if stage.stage == PipelineStage.NORMALIZE_RELATIONS
            else stage
            for stage in version.stages
        ]
        stale_snapshot = snapshot.model_copy(
            update={
                "versions": (version.model_copy(update={"stages": tuple(stale_stage)}),)
            }
        )

        def inspect_stale_snapshot(**kwargs: Any):
            if kwargs["version_ids"] == (new_version,):
                return stale_snapshot
            return inspect(**kwargs)

        monkeypatch.setattr(readiness, "inspect", inspect_stale_snapshot)
    settled_at = datetime.now(timezone.utc)
    with database_engine.begin() as connection:
        if early_terminal:
            measurement_id = connection.execute(
                text("""
                SELECT measurement_id FROM managed_ingest_measurements
                WHERE version_id=:version
                  AND CAST(v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz)
                      > clock_timestamp()
                """),
                {"version": old_version},
            ).scalar_one()
            assert (
                persist_managed_terminal_on(
                    connection=connection,
                    measurement_id=measurement_id,
                    version_id=str(old_version),
                    outcome="failed",
                    completed_at=settled_at,
                    reason_code="pipeline_terminal_failure",
                )
                == 1
            )
        else:
            connection.execute(
                text("""
                UPDATE managed_ingest_measurements SET v4_dispatch_authorization=jsonb_set(
                    v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expired AS text)))
                WHERE version_id=:version
                """),
                {
                    "expired": (
                        datetime.now(timezone.utc) - timedelta(minutes=1)
                    ).isoformat(),
                    "version": old_version,
                },
            )
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET outcome_next_attempt_at=:next WHERE version_id=:version"
            ),
            {
                "version": new_version,
                "next": datetime.now(timezone.utc) + timedelta(minutes=5)
                if fanout_before_expiry
                else None,
            },
        )
    if later_fanout:
        meter = ManagedMeterCatalog(
            engine=database_engine, receipts=rig.receipts, readiness=readiness
        )
        if fanout_before_expiry:
            # There is no second fan-out and the ordinary outcome is backed off.
            # The meter sweep can still wake the shared normalization.
            assert meter.drain_once().outcomes_created == 0
        else:
            assert meter._materialize_outcomes(limit=100) == 0
            assert rig.ledger.enqueue(work=new_work).processing_id == row.processing_id
    else:
        assert (
            rig.ledger.fail(
                processing_id=claimed.processing_id,
                attempt=claimed.attempt,
                error="test expired normalization",
                retryable=False,
            )
            is not None
        )
    resumed = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.NORMALIZE_RELATIONS,
        lane=ProcessingLane.STEADY,
        processing_id=row.processing_id,
    )
    assert isinstance(resumed, ClaimedWork) and resumed.attempt == claimed.attempt + 1
    assert resumed.payload is not None and resumed.payload["version_id"] == str(
        new_version
    )
    scope = dispatch_for_work(engine=database_engine, work=resumed)
    assert scope is not None and scope.version_id == new_version
    with database_engine.connect() as connection:
        if early_terminal:
            assert (
                connection.execute(
                    text("""
                SELECT outcome.completed_at FROM managed_ingest_outcomes outcome
                JOIN managed_ingest_measurements original USING (measurement_id)
                WHERE original.version_id=:version
                """),
                    {"version": old_version},
                ).scalar_one()
                == settled_at
            )
        assert (
            connection.execute(
                text("""
            SELECT outcome.outcome FROM managed_ingest_outcomes outcome
            JOIN managed_ingest_measurements original USING (measurement_id)
            WHERE original.version_id=:version
            """),
                {"version": old_version},
            ).scalar_one()
            == "failed"
        )
        assert (
            connection.execute(
                text(
                    "SELECT output FROM normalization_outputs WHERE deployment_id=:dep AND claim_id=:claim"
                ),
                {"dep": _DEPLOYMENT_ID, "claim": claim_id},
            ).scalar_one()
            == original
        )


def test_quote_is_rechecked_after_waiting_for_a_lease_lock(
    database_engine: Engine, tmp_path: Path
) -> None:
    _, version_id, work = _funded_cost_source(engine=database_engine, tmp_path=tmp_path)
    expires = datetime.now(timezone.utc) + timedelta(seconds=1)
    with database_engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE managed_ingest_measurements SET v4_dispatch_authorization = jsonb_set(
                v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:expires AS text)))
            WHERE version_id = :version
        """),
            {"expires": expires.isoformat(), "version": version_id},
        )
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None
    with ThreadPoolExecutor(max_workers=1) as executor:
        with database_engine.begin() as connection:
            connection.execute(
                text("""
                SELECT processing_id FROM processing_state WHERE processing_id = :id FOR UPDATE
            """),
                {"id": work.processing_id},
            )
            pending = executor.submit(
                scope.issue, provider="openrouter", model="model", unit=None
            )
            time.sleep(
                max(0.0, (expires - datetime.now(timezone.utc)).total_seconds()) + 0.05
            )
        with pytest.raises(ProviderDispatchDenied, match="dispatch quote expired"):
            pending.result(timeout=5)


@pytest.mark.parametrize("repeated_result", [False, True])
def test_native_conflict_prevents_both_open_admissions_from_attesting(
    database_engine: Engine, tmp_path: Path, repeated_result: bool
) -> None:
    rig, first_version, first_work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    first = dispatch_for_work(engine=database_engine, work=first_work)
    assert first is not None
    first.issue(provider="openrouter", model="model", unit=None).record(
        native_id="conflicting-generation", cost_usd=Decimal("0.001")
    )
    second_version = rig.upload(
        name="other.txt", mime="text/plain", content=b"a different source"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    second_work = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(second_work, ClaimedWork)
    second = dispatch_for_work(engine=database_engine, work=second_work)
    assert second is not None and second.version_id == second_version
    second_call = second.issue(provider="openrouter", model="model", unit=None)
    if repeated_result:
        second_call.record(native_id="original-generation", cost_usd=Decimal("0.001"))
    second_call.record(native_id="conflicting-generation", cost_usd=Decimal("0.001"))
    for work in (first_work, second_work):
        rig.ledger.complete(processing_id=work.processing_id, attempt=work.attempt)
    rig.readiness.ready.update({first_version, second_version})
    _due(engine=database_engine)
    result = rig.meter.drain_once()
    assert (result.outcomes_accepted, result.costs_accepted) == (2, 0)
    with database_engine.connect() as connection:
        assert connection.execute(
            text("""
            SELECT DISTINCT provider_cost_close_reason FROM managed_ingest_measurements
        """)
        ).scalars().all() == ["unresolved_or_conflicting_call"]


def test_exact_total_outside_wire_bounds_cannot_attest(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, version_id, work = _funded_cost_source(
        engine=database_engine, tmp_path=tmp_path
    )
    scope = dispatch_for_work(engine=database_engine, work=work)
    assert scope is not None
    for native_id, cost in (("unit", Decimal(1)), ("tiny", Decimal("1e-100"))):
        scope.issue(provider="openrouter", model="model", unit=None).record(
            native_id=native_id, cost_usd=cost
        )
    rig.ledger.complete(processing_id=work.processing_id, attempt=work.attempt)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    result = rig.meter.drain_once()
    assert (result.outcomes_accepted, result.costs_accepted) == (1, 0)
    assert not rig.receipts.provider_cost_attempts
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT provider_cost_close_reason FROM managed_ingest_measurements"
                )
            ).scalar_one()
            == "proof_outside_wire_bounds"
        )
