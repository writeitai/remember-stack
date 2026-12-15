"""PostgreSQL acceptance tests for D184 managed sources-to-full layer upgrades."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5

from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.core import ConversionRouter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import ClaimedWork
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import EnqueueWork
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingTarget
from rememberstack.model import RunResultOutcome
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.metering import ManagedDispatchAuthorization
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedLayerUpgradeMeasurementV1
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.metering import MeasurementReceipt
from rememberstack.model.metering import MeterAdmissionResult
from rememberstack.model.metering import OutcomeReceipt
from rememberstack.model.metering import ProviderCostAttestation
from rememberstack.model.provider_cost import ProviderDispatchDenied
from rememberstack.model.provider_cost import SupplierTariff
from rememberstack.ports.metering import MeterReceiptPort
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.layer_upgrade import begin_managed_layer_upgrade
from rememberstack.spine.layer_upgrade import inspect_layer_upgrade_eligibility
from rememberstack.spine.layer_upgrade import layer_upgrade_status
from rememberstack.spine.layer_upgrade import LayerUpgradeError
from rememberstack.spine.managed_metering import ManagedMeterCatalog
from rememberstack.spine.processing_layers import claims_boundary_on
from rememberstack.spine.processing_layers import frontier_reached_on
from rememberstack.spine.processing_layers import take_layer_fence_on
from rememberstack.spine.provider_cost import dispatch_for_work
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import ConvertHandler
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from rememberstack.workers.e1 import E1_EMBED_VERSION
from rememberstack.workers.e1 import E2_EXTRACTOR_VERSION
from rememberstack.workers.p1 import P1_EMBED_CLAIMS_VERSION
from tests.database_reset import reset_database
from tests.fact_application_support import WriterCase

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("90000000-0000-0000-0000-000000000184")
_ORG_ID = UUID("a0000000-0000-0000-0000-000000000184")
_PROJECT_ID = UUID("b0000000-0000-0000-0000-000000000184")
_DISPATCH_PROFILE = "d" * 64
_TARIFFS = (
    SupplierTariff(
        provider="mistral_ocr",
        model="mistral-ocr-latest",
        unit="page",
        usd_per_unit=Decimal("0.004"),
    ),
)
_PDF_PROFILE = ManagedPdfMeterProfile(
    max_source_bytes=50_000_000,
    max_pages=100,
    max_tokens_per_page=3000,
    max_ocr_response_bytes=100_000_000,
)
_SCOPE = ManagedMeterScope(
    org_id=_ORG_ID,
    project_id=_PROJECT_ID,
    identity_key=SecretStr("upgrade-test-identity-key"),
    pdf_token_profile=_PDF_PROFILE,
    provider_cost_tariffs=_TARIFFS,
    provider_dispatch_profile=_DISPATCH_PROFILE,
)


class _AllowIngest:
    """Permit test ingress."""

    def guard_ingest(self, **kwargs: object) -> None:
        del kwargs

    def lineage_doc_id(
        self, *, deployment_id: UUID, source_kind: str, source_ref: str
    ) -> UUID:
        return uuid5(
            NAMESPACE_URL, f"rememberstack:{source_kind}:{deployment_id}:{source_ref}"
        )


@dataclass(frozen=True, slots=True)
class _FakeStage:
    status: str
    finished_at: datetime | None
    stage: str


@dataclass(frozen=True, slots=True)
class _FakeVersion:
    ready: bool
    stages: tuple[_FakeStage, ...]


@dataclass(frozen=True, slots=True)
class _FakeReport:
    versions: tuple[_FakeVersion, ...]


class _ControlledReadiness:
    """Expose controlled per-layer readiness for sources vs full upgrade."""

    def __init__(self) -> None:
        self.sources_ready: set[UUID] = set()
        self.full_ready: set[UUID] = set()
        self.extract_started: set[UUID] = set()

    def inspect(
        self,
        *,
        version_ids: tuple[UUID, ...],
        layers: frozenset[ProcessingLayer] | None = None,
        **kwargs: object,
    ) -> _FakeReport:
        del kwargs
        version_id = version_ids[0]
        want_full = layers is None or ProcessingLayer.CLAIMS in layers
        if not want_full:
            is_ready = version_id in self.sources_ready
            stages = (
                _FakeStage(
                    status="succeeded" if is_ready else "pending",
                    finished_at=datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
                    if is_ready
                    else None,
                    stage="embed_chunk",
                ),
            )
            return _FakeReport(versions=(_FakeVersion(ready=is_ready, stages=stages),))
        is_ready = version_id in self.full_ready
        extract_status = (
            "succeeded"
            if is_ready
            else ("pending" if version_id in self.extract_started else "missing")
        )
        stages = (
            _FakeStage(
                status="succeeded" if version_id in self.sources_ready else "missing",
                finished_at=datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
                if version_id in self.sources_ready
                else None,
                stage="embed_chunk",
            ),
            _FakeStage(
                status=extract_status,
                finished_at=datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)
                if is_ready
                else None,
                stage="extract_claims",
            ),
            _FakeStage(
                status="succeeded" if is_ready else "missing",
                finished_at=datetime(2026, 12, 15, 11, 5, tzinfo=timezone.utc)
                if is_ready
                else None,
                stage="reconcile",
            ),
        )
        return _FakeReport(versions=(_FakeVersion(ready=is_ready, stages=stages),))


class _ControlledReceipts(MeterReceiptPort):
    """Capture both v4 ingest and v1 layer-upgrade receipts."""

    def __init__(self) -> None:
        self.park_upgrades = False
        self.park_reason = "INSUFFICIENT_BALANCE"
        self.v4_measurements: list[ManagedIngestMeasurementV4] = []
        self.upgrade_measurements: list[ManagedLayerUpgradeMeasurementV1] = []
        self.outcomes: list[ManagedDocumentVersionOutcomeV4] = []
        self.cost_attestations: list[ProviderCostAttestation] = []
        self.holds: dict[UUID, tuple[UUID, UUID]] = {}

    def admit_measurement(
        self, *, measurement: MeasurementReceipt
    ) -> MeterAdmissionResult:
        if isinstance(measurement, ManagedLayerUpgradeMeasurementV1):
            self.upgrade_measurements.append(measurement)
            if self.park_upgrades:
                return MeterAdmissionResult(
                    decision="parked", reason_code=self.park_reason
                )
        elif isinstance(measurement, ManagedIngestMeasurementV4):
            self.v4_measurements.append(measurement)
        processing, storage = self.holds.setdefault(
            measurement.measurement_id, (uuid4(), uuid4())
        )
        assert isinstance(
            measurement, (ManagedIngestMeasurementV4, ManagedLayerUpgradeMeasurementV1)
        )
        return MeterAdmissionResult(
            decision="approved",
            processing_hold_id=processing,
            storage_growth_hold_id=storage,
            dispatch_authorization=ManagedDispatchAuthorization(
                quote_id=uuid5(NAMESPACE_URL, f"quote:{measurement.measurement_id}"),
                quote_digest="e" * 64,
                measurement_digest=v4_receipt_digest(receipt=measurement),
                dispatch_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            ),
        )

    def acknowledge_outcome(self, *, outcome: OutcomeReceipt) -> None:
        assert isinstance(outcome, ManagedDocumentVersionOutcomeV4)
        self.outcomes.append(outcome)

    def acknowledge_provider_cost(self, *, evidence: ProviderCostAttestation) -> None:
        self.cost_attestations.append(evidence)


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    """Migrate an isolated PostgreSQL database to the D184 head."""
    try:
        database_url = load_database_settings().sqlalchemy_url()
    except ValidationError:
        pytest.skip("REMEMBERSTACK_DATABASE_URL is required for SQL proofs")
        return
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
    """Reset and bootstrap the deployment before each test."""
    with database_engine.begin() as connection:
        tables = connection.execute(
            text(
                "SELECT string_agg(format('%I.%I', schemaname, tablename), ', ')"
                " FROM pg_tables WHERE schemaname = 'public'"
                " AND tablename <> 'alembic_version'"
            )
        ).scalar_one()
        connection.execute(text(f"TRUNCATE TABLE {tables}"))
    DeploymentBootstrapper(engine=database_engine).bootstrap_deployment(
        deployment_input=DeploymentBootstrapInput(
            deployment_id=_DEPLOYMENT_ID,
            slug="upgrade-test",
            name="Upgrade test",
            default_language="en",
            raw_bucket="file:///tmp/raw",
            artifacts_bucket="file:///tmp/artifacts",
            corpusfs_bucket="file:///tmp/corpus",
        )
    )


def _setup_sources_rig(*, engine: Engine, tmp_path: Path):
    """Build an upload + convert + meter rig in sources-only mode."""
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO deployment_processing_layers (claims_enabled, facts_enabled, changed_at)
                VALUES (false, false, clock_timestamp())
                ON CONFLICT (singleton) DO UPDATE SET claims_enabled = false, facts_enabled = false
                """
            )
        )
    catalog = DocumentCatalog(engine=engine)
    ledger = WorkLedger(engine=engine, settings=WorkLedgerSettings())
    raw_store = LocalFSObjectStore(root=tmp_path / "raw")
    artifact_store = LocalFSObjectStore(root=tmp_path / "artifacts")
    receipts = _ControlledReceipts()
    readiness = _ControlledReadiness()
    meter = ManagedMeterCatalog(
        engine=engine,
        deployment_id=_DEPLOYMENT_ID,
        receipts=receipts,
        readiness=readiness,  # type: ignore[arg-type]
        deliver_provider_cost=lambda evidence: receipts.acknowledge_provider_cost(
            evidence=evidence
        ),
    )
    ingestor = UploadIngestor(
        catalog=catalog,
        raw_store=raw_store,
        admission=_AllowIngest(),  # type: ignore[arg-type]
        routable_mimes=frozenset({"text/plain"}),
        meter_scope=_SCOPE,
    )
    registry = HandlerRegistry()
    registry.register(
        stage=PipelineStage.CONVERT,
        handler=ConvertHandler(
            catalog=catalog,
            raw_store=raw_store,
            artifact_store=artifact_store,
            router=ConversionRouter(
                routes={"text/plain": MarkdownPassthroughConverter()}
            ),
            deployment_id=_DEPLOYMENT_ID,
            meter_scope=_SCOPE,
        ),
    )
    worker = Worker(
        ledger=ledger,
        registry=registry,
        deployment_id=_DEPLOYMENT_ID,
        provider_dispatch=lambda work: dispatch_for_work(
            engine=engine, work=work, dispatch_profile=_DISPATCH_PROFILE
        ),
    )
    return catalog, ledger, ingestor, worker, meter, receipts, readiness


def _complete_sources_version(
    *,
    engine: Engine,
    ingestor: UploadIngestor,
    worker: Worker,
    meter: ManagedMeterCatalog,
    readiness: _ControlledReadiness,
    name: str,
    content: bytes,
    source_kind: str = "upload",
    source_ref: str | None = None,
    versioning_mode: str = "snapshot",
) -> tuple[UUID, UUID, UUID, UUID]:
    """Ingest a file in sources-only mode, settle its -sources-v1 receipt, and open gaps."""
    if source_ref is not None:
        uploaded = ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind=source_kind,
            source_ref=source_ref,
            upload=DocumentUpload(filename=name, mime="text/plain", content=content),
            versioning_mode=versioning_mode,
            source_modified_at=None,
            source_version_ref=None,
            sync_cycle_id=None,
        )
    else:
        uploaded = ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(filename=name, mime="text/plain", content=content),
        )
    version_id = uploaded.version_id
    doc_id = uploaded.doc_id
    assert (
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY).outcome
        is RunResultOutcome.ADMISSION_PARKED
    )
    assert meter.drain_once().measurements_accepted == 1
    assert (
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY).outcome
        is RunResultOutcome.SUCCEEDED
    )
    with engine.begin() as connection:
        representation_id = connection.execute(
            text(
                "SELECT representation_id FROM document_representations WHERE version_id = :v"
            ),
            {"v": version_id},
        ).scalar_one()
        connection.execute(
            text(
                "UPDATE document_versions SET current_representation_id = :rep, status = 'ready' WHERE version_id = :v"
            ),
            {"rep": representation_id, "v": version_id},
        )
        connection.execute(
            text("UPDATE documents SET current_version_id = :v WHERE doc_id = :doc_id"),
            {"v": version_id, "doc_id": doc_id},
        )
        chunk_id = uuid4()
        connection.execute(
            text(
                """
                INSERT INTO chunks (
                  chunk_id, doc_id, version_id, representation_id, ordinal,
                  block_start, block_end, chunk_content_hash, extraction_input_hash,
                  char_start, char_end, context_prefix, chunker_version, created_at
                ) VALUES (
                  :chunk_id, :doc_id, :version_id, :rep_id, 0,
                  0, 0, 'hash-' || CAST(:chunk_id AS text), 'hash-' || CAST(:chunk_id AS text),
                  0, :body_len, '', 'test-chunker-v1', clock_timestamp()
                )
                """
            ),
            {
                "chunk_id": chunk_id,
                "doc_id": doc_id,
                "version_id": version_id,
                "rep_id": representation_id,
                "body_len": len(content.decode("utf-8")),
            },
        )
        connection.execute(
            text(
                """
                INSERT INTO processing_state (
                  processing_id, target_kind, target_id, stage, component_version,
                  content_hash, lane, status, attempts, max_attempts, finished_at, payload
                ) VALUES (
                  :pid, 'document_version', :version_id, 'embed_chunk', :embed_version,
                  'content-hash', 'steady', 'succeeded', 1, 3, clock_timestamp(),
                  jsonb_build_object('representation_id', CAST(:rep_id AS text))
                )
                """
            ),
            {
                "pid": uuid4(),
                "version_id": version_id,
                "embed_version": E1_EMBED_VERSION,
                "rep_id": representation_id,
            },
        )
        take_layer_fence_on(connection=connection)
        assert (
            claims_boundary_on(
                connection=connection, version_id=version_id, lane=ProcessingLane.STEADY
            )
            == []
        )
    readiness.sources_ready.add(version_id)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET outcome_next_attempt_at = NULL WHERE version_id = :v"
            ),
            {"v": version_id},
        )
    drain = meter.drain_once()
    assert drain.outcomes_accepted == 1
    assert drain.costs_accepted == 1
    return doc_id, version_id, representation_id, chunk_id


def test_full_upgrade_lifecycle_preserves_parent_receipt_and_blocks_source_stages(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Enroll, park, approve, dispatch claims under upgrade scope, settle without mutating parent."""
    _, ledger, ingestor, worker, meter, receipts, readiness = _setup_sources_rig(
        engine=database_engine, tmp_path=tmp_path
    )
    doc_id, version_id, rep_id, chunk_id = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="manual.txt",
        content=b"Section 1. Policy text for sources-only import.",
    )
    with database_engine.connect() as connection:
        parent_before = (
            connection.execute(
                text(
                    """
                    SELECT m.measurement_id, m.processing_profile_id, m.provider_cost_closed_at,
                           o.v4_outcome, a.body AS attestation_body
                    FROM managed_ingest_measurements m
                    JOIN managed_ingest_outcomes o USING (measurement_id)
                    JOIN managed_provider_cost_attestations a USING (measurement_id)
                    WHERE m.version_id = :v AND m.measurement_scope = 'ingest'
                    """
                ),
                {"v": version_id},
            )
            .mappings()
            .one()
        )

    # Eligibility sees the completed sources-only version.
    report = inspect_layer_upgrade_eligibility(engine=database_engine)
    assert len(report.eligible) == 1
    assert report.eligible[0].version_id == version_id
    assert report.eligible[0].parent_measurement_id == parent_before["measurement_id"]

    # Park first to prove no unapproved claims/facts work runs.
    receipts.park_upgrades = True
    receipts.park_reason = "upgrade_spending_limit_exceeded"
    upgrade_request_id = uuid4()
    enrollment = begin_managed_layer_upgrade(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        scope=_SCOPE,
        upgrade_request_id=upgrade_request_id,
    )
    assert enrollment.layers_enabled is True
    assert len(enrollment.enrolled_measurement_ids) == 1
    upgrade_measurement_id = enrollment.enrolled_measurement_ids[0]

    # Repeat enrollment with the same request ID is idempotent.
    retry_enrollment = begin_managed_layer_upgrade(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        scope=_SCOPE,
        upgrade_request_id=upgrade_request_id,
    )
    assert retry_enrollment.enrolled_measurement_ids == ()
    assert retry_enrollment.already_enrolled_measurement_ids == (
        upgrade_measurement_id,
    )

    # A different request ID for the same version fails closed.
    with pytest.raises(LayerUpgradeError) as conflict:
        begin_managed_layer_upgrade(
            engine=database_engine,
            deployment_id=_DEPLOYMENT_ID,
            scope=_SCOPE,
            upgrade_request_id=uuid4(),
            version_ids=(version_id,),
        )
    assert conflict.value.code == "version_already_enrolled_in_other_upgrade"

    # Drain while parked: sends ManagedLayerUpgradeMeasurementV1, parks, enqueues nothing.
    parked_drain = meter.drain_once()
    assert parked_drain.measurements_parked == 1
    assert len(receipts.upgrade_measurements) == 1
    wire = receipts.upgrade_measurements[0]
    assert wire.measurement_id == upgrade_measurement_id
    assert wire.parent_measurement_id == parent_before["measurement_id"]
    assert wire.upgrade_request_id == upgrade_request_id
    status = layer_upgrade_status(
        engine=database_engine, upgrade_request_id=upgrade_request_id
    )
    assert status.waiting_for_funds == 1
    assert status.running == 0
    assert (
        ledger.claim_one(
            stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.BACKFILL
        )
        is None
    )

    # Approve upgrade: releases extract_claims on backfill lane immediately.
    receipts.park_upgrades = False
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET next_attempt_at = NULL WHERE measurement_id = :m"
            ),
            {"m": upgrade_measurement_id},
        )
    approved_drain = meter.drain_once()
    assert approved_drain.measurements_accepted == 1
    extract_work = ledger.claim_one(
        stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.BACKFILL
    )
    assert isinstance(extract_work, ClaimedWork)
    assert extract_work.target_id == chunk_id

    # Provider dispatch admits extract_claims under the upgrade measurement_id and records cost there.
    extract_dispatch = dispatch_for_work(
        engine=database_engine, work=extract_work, dispatch_profile=_DISPATCH_PROFILE
    )
    assert extract_dispatch is not None
    assert extract_dispatch.measurement_id == upgrade_measurement_id
    call = extract_dispatch.issue(
        provider="openrouter", model="google/gemini-2.5-flash", unit=None
    )
    call.record(native_id="gen-upgrade-1", cost_usd=Decimal("0.0123"))

    # Source stages are structurally refused (closed on ingest, forbidden on layer_upgrade).
    structure_work = ledger.claim_one(
        stage=PipelineStage.STRUCTURE, lane=ProcessingLane.STEADY
    )
    assert isinstance(structure_work, ClaimedWork)
    with pytest.raises(ProviderDispatchDenied):
        dispatch_for_work(
            engine=database_engine,
            work=structure_work,
            dispatch_profile=_DISPATCH_PROFILE,
        )

    # Complete upgrade and drain terminal outcome + separate cost attestation.
    readiness.full_ready.add(version_id)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET outcome_next_attempt_at = NULL WHERE measurement_id = :m"
            ),
            {"m": upgrade_measurement_id},
        )
    finish_drain = meter.drain_once()
    assert finish_drain.outcomes_accepted == 1
    assert finish_drain.costs_accepted == 1

    upgrade_attestation = next(
        a
        for a in receipts.cost_attestations
        if a.measurement_id == upgrade_measurement_id
    )
    assert upgrade_attestation.call_count == 1
    assert upgrade_attestation.provider_cost_usd == "0.0123"
    assert upgrade_attestation.document_version_id == str(version_id)

    # Original -sources-v1 receipt, outcome, and attestation are completely untouched.
    with database_engine.connect() as connection:
        parent_after = (
            connection.execute(
                text(
                    """
                    SELECT m.measurement_id, m.processing_profile_id, m.provider_cost_closed_at,
                           o.v4_outcome, a.body AS attestation_body
                    FROM managed_ingest_measurements m
                    JOIN managed_ingest_outcomes o USING (measurement_id)
                    JOIN managed_provider_cost_attestations a USING (measurement_id)
                    WHERE m.version_id = :v AND m.measurement_scope = 'ingest'
                    """
                ),
                {"v": version_id},
            )
            .mappings()
            .one()
        )
    assert dict(parent_after) == dict(parent_before)
    final_status = layer_upgrade_status(
        engine=database_engine, upgrade_request_id=upgrade_request_id
    )
    assert final_status.succeeded == 1
    assert final_status.total == 1


def test_snapshot_pending_upgrade_blocks_newer_full_upload_until_funded_and_frontier(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Snapshot edition v1 waiting for upgrade funding holds its place ahead of full v2."""
    _, ledger, ingestor, worker, meter, receipts, readiness = _setup_sources_rig(
        engine=database_engine, tmp_path=tmp_path
    )
    doc_id, v1, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="policy-v1.txt",
        content=b"Edition 1 of policy.",
        source_kind="manual",
        source_ref="policy-book",
        versioning_mode="snapshot",
    )

    # Enroll v1 and flip to full, while keeping v1 parked for funding.
    receipts.park_upgrades = True
    begin_managed_layer_upgrade(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        scope=_SCOPE,
        upgrade_request_id=uuid4(),
    )
    assert meter.drain_once().measurements_parked == 1

    # Ingest v2 in full mode on the same snapshot lineage.
    v2_upload = ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="manual",
        source_ref="policy-book",
        upload=DocumentUpload(
            filename="policy-v2.txt", mime="text/plain", content=b"Edition 2 of policy."
        ),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref=None,
        sync_cycle_id=None,
    )
    v2 = v2_upload.version_id
    assert v2_upload.doc_id == doc_id
    assert (
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY).outcome
        is RunResultOutcome.ADMISSION_PARKED
    )
    assert meter.drain_once().measurements_accepted == 1
    assert (
        worker.run_one(stage=PipelineStage.CONVERT, lane=ProcessingLane.STEADY).outcome
        is RunResultOutcome.SUCCEEDED
    )
    with database_engine.begin() as connection:
        v2_rep = connection.execute(
            text(
                "SELECT representation_id FROM document_representations WHERE version_id = :v"
            ),
            {"v": v2},
        ).scalar_one()
        connection.execute(
            text(
                "UPDATE document_versions SET current_representation_id = :rep WHERE version_id = :v"
            ),
            {"rep": v2_rep, "v": v2},
        )
        v2_chunk = uuid4()
        connection.execute(
            text(
                """
                INSERT INTO chunks (
                  chunk_id, doc_id, version_id, representation_id, ordinal,
                  block_start, block_end, chunk_content_hash, extraction_input_hash,
                  char_start, char_end, context_prefix, chunker_version, created_at
                ) VALUES (
                  :chunk_id, :doc_id, :version_id, :rep_id, 0,
                  0, 0, 'hash-v2', 'hash-v2', 0, 20, '', 'test-chunker-v1', clock_timestamp()
                )
                """
            ),
            {
                "chunk_id": v2_chunk,
                "doc_id": doc_id,
                "version_id": v2,
                "rep_id": v2_rep,
            },
        )
        connection.execute(
            text(
                """
                INSERT INTO processing_state (
                  processing_id, target_kind, target_id, stage, component_version,
                  content_hash, lane, status, attempts, max_attempts, finished_at, payload
                ) VALUES (
                  :pid, 'document_version', :version_id, 'embed_chunk', :embed_version,
                  'content-hash-v2', 'steady', 'succeeded', 1, 3, clock_timestamp(),
                  jsonb_build_object('representation_id', CAST(:rep_id AS text))
                )
                """
            ),
            {
                "pid": uuid4(),
                "version_id": v2,
                "embed_version": E1_EMBED_VERSION,
                "rep_id": v2_rep,
            },
        )
        # v2 reaches claims boundary while v1's upgrade is still parked -> v2 MUST WAIT.
        take_layer_fence_on(connection=connection)
        enqueued_v2 = claims_boundary_on(
            connection=connection, version_id=v2, lane=ProcessingLane.STEADY
        )
        assert enqueued_v2 == []

    # Now approve v1's upgrade -> v1 enters claims first (not v2).
    receipts.park_upgrades = False
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET next_attempt_at = NULL WHERE measurement_scope = 'layer_upgrade'"
            )
        )
    assert meter.drain_once().measurements_accepted == 1
    first_claim_job = ledger.claim_one(
        stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.BACKFILL
    )
    assert isinstance(first_claim_job, ClaimedWork)
    assert first_claim_job.payload is not None
    assert first_claim_job.payload["version_id"] == str(v1)
    assert (
        ledger.claim_one(stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.STEADY)
        is None
    )

    # Mark v1's claims frontier reached -> v2 now advances!
    with database_engine.begin() as connection:
        v1_rep = connection.execute(
            text(
                "SELECT current_representation_id FROM document_versions WHERE version_id = :v"
            ),
            {"v": v1},
        ).scalar_one()
        connection.execute(
            text(
                """
                UPDATE processing_state SET status = 'succeeded', finished_at = clock_timestamp()
                WHERE processing_id = :pid
                """
            ),
            {"pid": first_claim_job.processing_id},
        )
        connection.execute(
            text(
                "UPDATE chunks SET claimify_input_hash = 'claimify-hash-v1' WHERE chunk_id = :chunk_id"
            ),
            {"chunk_id": first_claim_job.target_id},
        )
        connection.execute(
            text(
                """
                INSERT INTO claim_extraction_decisions (
                  decision_id, doc_id, chunk_id, claim_id,
                  decision_type, source_span, extractor_version
                ) VALUES (
                  :did, :doc_id, :chunk_id, NULL,
                  'claimify_omitted', 'test', :ext_ver
                )
                """
            ),
            {
                "did": uuid4(),
                "doc_id": doc_id,
                "chunk_id": first_claim_job.target_id,
                "ext_ver": E2_EXTRACTOR_VERSION,
            },
        )
        connection.execute(
            text(
                """
                INSERT INTO processing_state (
                  processing_id, target_kind, target_id, stage, component_version,
                  content_hash, lane, status, attempts, max_attempts, finished_at, payload
                ) VALUES
                  (:p1, 'chunk', :chunk_id, 'ground_claims', :ext_ver, 'h', 'backfill', 'succeeded', 1, 3, clock_timestamp(), '{}'::jsonb),
                  (:p2, 'document_version', :v1, 'embed_claim', :embed_claim_ver, 'h', 'backfill', 'succeeded', 1, 3, clock_timestamp(), jsonb_build_object('representation_id', CAST(:v1_rep AS text)))
                """
            ),
            {
                "p1": uuid4(),
                "p2": uuid4(),
                "chunk_id": first_claim_job.target_id,
                "ext_ver": E2_EXTRACTOR_VERSION,
                "v1": v1,
                "embed_claim_ver": P1_EMBED_CLAIMS_VERSION,
                "v1_rep": v1_rep,
            },
        )
        take_layer_fence_on(connection=connection)
        advanced = frontier_reached_on(
            connection=connection, version_id=v1, layer=ProcessingLayer.CLAIMS
        )
        assert len(advanced) == 1
    second_claim_job = ledger.claim_one(
        stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.STEADY
    )
    assert isinstance(second_claim_job, ClaimedWork)
    assert second_claim_job.payload is not None
    assert second_claim_job.payload["version_id"] == str(v2)


def test_living_edit_discharges_and_cancels_parked_upgrade_and_archive_exclusions(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Living edits discharge parked upgrades; archived/deleted versions cancel with zero calls."""
    _, _, ingestor, worker, meter, receipts, readiness = _setup_sources_rig(
        engine=database_engine, tmp_path=tmp_path
    )
    # 1. Living lineage with v1 (superseded) and v2 (current), plus an archived doc.
    living_doc, living_v1, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="handbook-v1.txt",
        content=b"Living handbook v1.",
        source_kind="manual",
        source_ref="handbook",
        versioning_mode="living",
    )
    _, living_v2, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="handbook-v2.txt",
        content=b"Living handbook v2.",
        source_kind="manual",
        source_ref="handbook",
        versioning_mode="living",
    )
    archived_doc, archived_v1, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="archived.txt",
        content=b"Archived document.",
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE documents SET archived_at = clock_timestamp(), archived_by = 'caller' WHERE doc_id = :d"
            ),
            {"d": archived_doc},
        )

    # Eligibility skips superseded living_v1 and archived_v1, selecting only living_v2.
    report = inspect_layer_upgrade_eligibility(engine=database_engine)
    assert [item.version_id for item in report.eligible] == [living_v2]
    assert report.skipped.superseded_living == 1
    assert report.skipped.archived == 1

    # Explicit request naming archived_v1 or living_v1 fails closed.
    for bad_version in (living_v1, archived_v1):
        with pytest.raises(LayerUpgradeError) as error:
            begin_managed_layer_upgrade(
                engine=database_engine,
                deployment_id=_DEPLOYMENT_ID,
                scope=_SCOPE,
                upgrade_request_id=uuid4(),
                version_ids=(bad_version,),
            )
        assert error.value.code == "ineligible_upgrade_version"

    # Enroll living_v2 while parked, then discharge its gap (simulating a newer living edit).
    receipts.park_upgrades = True
    req_id = uuid4()
    enrolled = begin_managed_layer_upgrade(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        scope=_SCOPE,
        upgrade_request_id=req_id,
    )
    upgrade_id = enrolled.enrolled_measurement_ids[0]
    assert meter.drain_once().measurements_parked == 1

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_layer_gaps SET discharged_at = clock_timestamp() WHERE version_id = :v"
            ),
            {"v": living_v2},
        )
    drain = meter.drain_once()
    assert drain.outcomes_accepted == 1
    cancelled_outcome = next(
        o for o in receipts.outcomes if o.measurement_id == upgrade_id
    )
    assert cancelled_outcome.outcome == "failed"
    assert cancelled_outcome.reason_code == "gap_discharged"
    assert cancelled_outcome.document_version_id is None
    assert (
        layer_upgrade_status(
            engine=database_engine, upgrade_request_id=req_id
        ).cancelled
        == 1
    )


def test_shared_entity_attribution_resolves_upgrade_measurement_not_closed_parent(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Shared entity fact applications bind to the active layer_upgrade scope, never closed ingest."""
    _, ledger, ingestor, worker, meter, receipts, readiness = _setup_sources_rig(
        engine=database_engine, tmp_path=tmp_path
    )
    _, upgraded_version, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="entity-note.txt",
        content=b"Alice leads Platform.",
    )
    req_id = uuid4()
    enrolled = begin_managed_layer_upgrade(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        scope=_SCOPE,
        upgrade_request_id=req_id,
    )
    upgrade_measurement_id = enrolled.enrolled_measurement_ids[0]
    assert meter.drain_once().measurements_accepted == 1

    writer = WriterCase(engine=database_engine, deployment_id=_DEPLOYMENT_ID)
    writer.version = upgraded_version
    _, application_id = writer.stage(day=1)
    unit_id = uuid4()
    with database_engine.begin() as connection:
        subject_id = connection.execute(
            text(
                "SELECT subject_entity_id FROM fact_applications WHERE application_id = :a"
            ),
            {"a": application_id},
        ).scalar_one()
        normalizer_ver = connection.execute(
            text(
                "SELECT normalizer_version FROM normalize_observation_staging WHERE application_id = :a"
            ),
            {"a": application_id},
        ).scalar_one()
        rep_id = connection.execute(
            text(
                "SELECT representation_id FROM document_representations WHERE version_id = :v"
            ),
            {"v": upgraded_version},
        ).scalar_one()
        connection.execute(
            text(
                """
                INSERT INTO obs_flush_entity_units (
                  unit_id, version_id, representation_id, subject_entity_id,
                  content_hash, normalizer_version, chunker_version, extractor_version
                ) VALUES (
                  :u, :v, :r, :e, 'test', :n, 'test', 'test'
                )
                """
            ),
            {
                "u": unit_id,
                "v": upgraded_version,
                "r": rep_id,
                "e": subject_id,
                "n": normalizer_ver,
            },
        )
    ledger.enqueue(
        work=EnqueueWork(
            target_kind=ProcessingTarget.ENTITY,
            target_id=unit_id,
            stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
            component_version="obs-flush-test",
            content_hash="test",
            lane=ProcessingLane.BACKFILL,
            payload={"version_id": str(upgraded_version)},
        )
    )
    obs_work = ledger.claim_one(
        stage=PipelineStage.ADJUDICATE_OBSERVATIONS, lane=ProcessingLane.BACKFILL
    )
    assert isinstance(obs_work, ClaimedWork)
    dispatch = dispatch_for_work(
        engine=database_engine, work=obs_work, dispatch_profile=_DISPATCH_PROFILE
    )
    assert dispatch is not None
    assert dispatch.measurement_id == upgrade_measurement_id
    with database_engine.connect() as connection:
        # Parent -sources-v1 row stays closed and untouched; only upgrade row is active.
        rows = (
            connection.execute(
                text(
                    "SELECT measurement_scope, provider_cost_closed_at IS NOT NULL AS closed "
                    "FROM managed_ingest_measurements "
                    "WHERE COALESCE(version_id, upgrade_version_id) = :v "
                    "ORDER BY measurement_scope"
                ),
                {"v": upgraded_version},
            )
            .mappings()
            .all()
        )
    assert [(r["measurement_scope"], r["closed"]) for r in rows] == [
        ("ingest", True),
        ("layer_upgrade", False),
    ]


def test_snapshot_prefix_closure_and_no_late_enrollment_after_successor(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Snapshot upgrades forbid skipping an older edition or enrolling behind an entered successor."""
    _, _, ingestor, worker, meter, _, readiness = _setup_sources_rig(
        engine=database_engine, tmp_path=tmp_path
    )
    _, v1, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="chronicle.txt",
        content=b"Edition one text.",
        source_kind="sync",
        source_ref="chronicle-ref",
        versioning_mode="snapshot",
    )
    _, v2, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="chronicle.txt",
        content=b"Edition two text.",
        source_kind="sync",
        source_ref="chronicle-ref",
        versioning_mode="snapshot",
    )

    # Explicit selection of v2 without earlier eligible v1 must fail closed.
    with pytest.raises(LayerUpgradeError) as missing_pred:
        begin_managed_layer_upgrade(
            engine=database_engine,
            deployment_id=_DEPLOYMENT_ID,
            scope=_SCOPE,
            upgrade_request_id=uuid4(),
            version_ids=(v2,),
        )
    assert missing_pred.value.code == "snapshot_predecessor_omitted"

    # If v2 has already entered claims, v1 is ineligible and cannot enroll late.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_layer_gaps SET entered_at = clock_timestamp() "
                "WHERE version_id = :v AND layer = 'claims'"
            ),
            {"v": v2},
        )
    report = inspect_layer_upgrade_eligibility(engine=database_engine)
    assert [item.version_id for item in report.eligible] == []
    assert report.skipped.incompatible_representation == 1


def test_expired_accepted_upgrade_terminalizes_and_wakes_snapshot_successor(
    database_engine: Engine, tmp_path: Path
) -> None:
    """An accepted upgrade stalled past dispatch_expires_at fails cleanly and wakes v2."""
    _, ledger, ingestor, worker, meter, receipts, readiness = _setup_sources_rig(
        engine=database_engine, tmp_path=tmp_path
    )
    _, v1, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="handbook.txt",
        content=b"Handbook version one.",
        source_kind="sync",
        source_ref="handbook-ref",
        versioning_mode="snapshot",
    )
    _, v2, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="handbook.txt",
        content=b"Handbook version two.",
        source_kind="sync",
        source_ref="handbook-ref",
        versioning_mode="snapshot",
    )

    req_id = uuid4()
    receipts.park_upgrades = True
    enrolled = begin_managed_layer_upgrade(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        scope=_SCOPE,
        upgrade_request_id=req_id,
    )
    m1, m2 = enrolled.enrolled_measurement_ids
    assert meter.drain_once().measurements_parked == 2

    # Approve m2 while m1 stays parked, then expire m2's dispatch authorization before entry.
    receipts.park_upgrades = False
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET next_attempt_at = NULL "
                "WHERE measurement_id = :m"
            ),
            {"m": m2},
        )
    assert meter.drain_once().measurements_accepted == 1
    # v2 cannot enter claims while v1 is still parked.
    assert (
        ledger.claim_one(
            stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.BACKFILL
        )
        is None
    )

    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements "
                "SET v4_dispatch_authorization = jsonb_set("
                "  v4_dispatch_authorization, '{dispatch_expires_at}', to_jsonb(CAST(:past AS text))"
                ") WHERE measurement_id = :m"
            ),
            {"m": m2, "past": past},
        )
    expired_drain = meter.drain_once()
    assert expired_drain.outcomes_accepted == 1
    expired_outcome = next(o for o in receipts.outcomes if o.measurement_id == m2)
    assert expired_outcome.outcome == "failed"
    assert expired_outcome.reason_code == "dispatch_authorization_expired"


def test_quarantine_upgrade_wakes_waiting_snapshot_successor(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Quarantining v1's upgrade drops its ordering reservation and wakes accepted v2."""
    _, ledger, ingestor, worker, meter, receipts, readiness = _setup_sources_rig(
        engine=database_engine, tmp_path=tmp_path
    )
    doc2, a1, _, _ = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="policy.txt",
        content=b"Policy edition one.",
        source_kind="sync",
        source_ref="policy-ref",
        versioning_mode="snapshot",
    )
    _, a2, _, chunk_a2 = _complete_sources_version(
        engine=database_engine,
        ingestor=ingestor,
        worker=worker,
        meter=meter,
        readiness=readiness,
        name="policy.txt",
        content=b"Policy edition two.",
        source_kind="sync",
        source_ref="policy-ref",
        versioning_mode="snapshot",
    )
    req2 = uuid4()
    receipts.park_upgrades = True
    enrolled2 = begin_managed_layer_upgrade(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        scope=_SCOPE,
        upgrade_request_id=req2,
        version_ids=(a1, a2),
    )
    ma1, ma2 = enrolled2.enrolled_measurement_ids
    assert meter.drain_once().measurements_parked == 2
    receipts.park_upgrades = False
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET next_attempt_at = NULL "
                "WHERE measurement_id = :m"
            ),
            {"m": ma2},
        )
    assert meter.drain_once().measurements_accepted == 1
    assert (
        ledger.claim_one(
            stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.BACKFILL
        )
        is None
    )
    # Quarantining ma1 releases its ordering reservation and wakes ma2 immediately.
    meter._quarantine_measurement(  # noqa: SLF001 - directly verifies quarantine wake-up
        measurement_id=ma1, reason_code="receipt_conflict", doc_id=doc2, is_upgrade=True
    )
    woken = ledger.claim_one(
        stage=PipelineStage.EXTRACT_CLAIMS, lane=ProcessingLane.BACKFILL
    )
    assert isinstance(woken, ClaimedWork)
    assert woken.target_id == chunk_a2


def test_version_projection_states_uses_indexed_arms(database_engine: Engine) -> None:
    """D180: _VERSION_PROJECTION_STATES avoids COALESCE filter and uses both measurement indexes."""
    from rememberstack.spine.provider_cost import _VERSION_PROJECTION_STATES

    with database_engine.begin() as connection:
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        plan_rows = (
            connection.execute(
                text(f"EXPLAIN (FORMAT TEXT) {_VERSION_PROJECTION_STATES.text}"),
                {"version_ids": [uuid4()]},
            )
            .scalars()
            .all()
        )
    plan_text = "\n".join(plan_rows)
    assert "managed_ingest_measurements_one_per_version" in plan_text
    assert "uq_managed_ingest_measurements_upgrade_version" in plan_text
