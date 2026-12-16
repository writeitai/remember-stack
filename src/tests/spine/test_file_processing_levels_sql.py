"""PostgreSQL acceptance tests for D185 per-file processing levels and promotion."""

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
from sqlalchemy.exc import IntegrityError

from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.core import ConversionRouter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import BackfillSeedRequest
from rememberstack.model import DeploymentBootstrapInput
from rememberstack.model import DocumentUpload
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingLevelAdmissionMismatchError
from rememberstack.model import ProcessingLevelConflictError
from rememberstack.model import ProcessingLevelUnavailableError
from rememberstack.model import ReadinessRequirements
from rememberstack.model import RunResultOutcome
from rememberstack.model import StorageOnlyAdmissionRequiredError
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
from rememberstack.model.provider_cost import SupplierTariff
from rememberstack.ports.metering import MeterReceiptPort
from rememberstack.spine import DeploymentBootstrapper
from rememberstack.spine import DocumentCatalog
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.backfill import BackfillSeeder
from rememberstack.spine.backfill import BackfillSeederSettings
from rememberstack.spine.document_inventory import DocumentInventory
from rememberstack.spine.file_promotion import FilePromotionError
from rememberstack.spine.file_promotion import inspect_file_promotion
from rememberstack.spine.file_promotion import promote_versions
from rememberstack.spine.managed_metering import managed_opaque_identities
from rememberstack.spine.managed_metering import ManagedMeterCatalog
from rememberstack.spine.processing_layers import admit_layers_on
from rememberstack.spine.processing_layers import claims_boundary_on
from rememberstack.spine.processing_layers import layer_states_on
from rememberstack.spine.processing_layers import ProcessingLayerCatalog
from rememberstack.spine.processing_layers import take_layer_fence_on
from rememberstack.spine.provider_cost import dispatch_for_work
from rememberstack.spine.readiness import PipelineReadinessCatalog
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import ConvertHandler
from rememberstack.workers import HandlerRegistry
from rememberstack.workers import UploadIngestor
from rememberstack.workers import Worker
from rememberstack.workers.e1 import E1_EMBED_VERSION
from tests.database_reset import reset_database

_ROOT = Path(__file__).resolve().parents[3]
_DEPLOYMENT_ID = UUID("90000000-0000-0000-0000-000000000185")
_ORG_ID = UUID("a0000000-0000-0000-0000-000000000185")
_PROJECT_ID = UUID("b0000000-0000-0000-0000-000000000185")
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
    identity_key=SecretStr("umc_mik_d185_test_identity_key_0123456789"),
    pdf_token_profile=_PDF_PROFILE,
    provider_cost_tariffs=_TARIFFS,
    provider_dispatch_profile=_DISPATCH_PROFILE,
    allow_storage_only=True,
)
_SCOPE_NO_STORAGE_ONLY = ManagedMeterScope(
    org_id=_ORG_ID,
    project_id=_PROJECT_ID,
    identity_key=SecretStr("umc_mik_d185_test_identity_key_0123456789"),
    pdf_token_profile=_PDF_PROFILE,
    provider_cost_tariffs=_TARIFFS,
    provider_dispatch_profile=_DISPATCH_PROFILE,
    allow_storage_only=False,
)


class _AllowIngest:
    """Permit test ingress without forget checks."""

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
    """Controlled readiness port for managed metering settlement."""

    def __init__(self) -> None:
        self.sources_ready: set[UUID] = set()
        self.full_ready: set[UUID] = set()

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
            return _FakeReport(
                versions=(
                    _FakeVersion(
                        ready=is_ready,
                        stages=(
                            _FakeStage(
                                status="succeeded" if is_ready else "pending",
                                finished_at=(
                                    datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
                                    if is_ready
                                    else None
                                ),
                                stage="embed_chunk",
                            ),
                        ),
                    ),
                )
            )
        is_ready = version_id in self.full_ready
        return _FakeReport(
            versions=(
                _FakeVersion(
                    ready=is_ready,
                    stages=(
                        _FakeStage(
                            status="succeeded" if is_ready else "pending",
                            finished_at=(
                                datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
                                if is_ready
                                else None
                            ),
                            stage="reconcile",
                        ),
                    ),
                ),
            )
        )


class _ControlledReceipts(MeterReceiptPort):
    """Capture v4 ingest and v1 layer-upgrade measurements."""

    def __init__(self) -> None:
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
    """Migrate an isolated PostgreSQL database to the D185 head."""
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
            slug="d185-test",
            name="D185 test",
            default_language="en",
            raw_bucket="file:///tmp/raw",
            artifacts_bucket="file:///tmp/artifacts",
            corpusfs_bucket="file:///tmp/corpus",
        )
    )


def _set_deployment_layers(
    *, engine: Engine, claims_enabled: bool, facts_enabled: bool
) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO deployment_processing_layers (claims_enabled, facts_enabled, changed_at)
                VALUES (:claims, :facts, clock_timestamp())
                ON CONFLICT (singleton) DO UPDATE
                SET claims_enabled = EXCLUDED.claims_enabled,
                    facts_enabled = EXCLUDED.facts_enabled,
                    changed_at = EXCLUDED.changed_at
                """
            ),
            {"claims": claims_enabled, "facts": facts_enabled},
        )


def _make_ingestor(
    *,
    engine: Engine,
    tmp_path: Path,
    meter_scope: ManagedMeterScope | None = None,
    default_processing: str | None = None,
) -> UploadIngestor:
    return UploadIngestor(
        catalog=DocumentCatalog(engine=engine),
        raw_store=LocalFSObjectStore(root=tmp_path / "raw"),
        admission=_AllowIngest(),  # type: ignore[arg-type]
        routable_mimes=frozenset({"text/plain"}),
        meter_scope=meter_scope,
        default_processing=default_processing,  # type: ignore[arg-type]
    )


def _mark_sources_ready_and_open_gap(
    *, engine: Engine, doc_id: UUID, version_id: UUID, content_len: int
) -> UUID:
    with engine.begin() as connection:
        rep_id = connection.execute(
            text(
                "SELECT representation_id FROM document_representations"
                " WHERE version_id = :v"
            ),
            {"v": version_id},
        ).scalar_one()
        connection.execute(
            text(
                "UPDATE document_versions"
                " SET current_representation_id = :rep, status = 'ready'"
                " WHERE version_id = :v"
            ),
            {"rep": rep_id, "v": version_id},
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
                "rep_id": rep_id,
                "body_len": content_len,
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
                "rep_id": rep_id,
            },
        )
        take_layer_fence_on(connection=connection)
        enqueued = claims_boundary_on(
            connection=connection, version_id=version_id, lane=ProcessingLane.STEADY
        )
        assert enqueued == []
        return rep_id


def test_p9_86_0107_check_constraint_and_downgrade_guard(
    database_engine: Engine, tmp_path: Path
) -> None:
    """p9_86_0107 enforces valid processing values and refuses downgrade over files_only."""
    _set_deployment_layers(
        engine=database_engine, claims_enabled=True, facts_enabled=True
    )
    ingestor = _make_ingestor(engine=database_engine, tmp_path=tmp_path)
    saved = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="raw.txt",
            mime="text/plain",
            content=b"stored original",
            processing="files_only",
        ),
    )

    with pytest.raises(IntegrityError):
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE document_versions SET processing = 'bogus'"
                    " WHERE version_id = :v"
                ),
                {"v": saved.version_id},
            )

    database_url = load_database_settings().sqlalchemy_url()
    config = Config(str(_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)

    with pytest.raises(Exception, match="files_only"):
        command.downgrade(config=config, revision="p9_85_0106")

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET processing = 'sources' WHERE version_id = :v"
            ),
            {"v": saved.version_id},
        )
    with pytest.raises(Exception, match="sources"):
        command.downgrade(config=config, revision="p9_85_0106")

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET processing = 'full' WHERE version_id = :v"
            ),
            {"v": saved.version_id},
        )
    command.downgrade(config=config, revision="p9_85_0106")
    command.upgrade(config=config, revision="head")


def test_three_level_registration_defaults_and_lineage_policy(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Registration enforces files_only semantics, defaults, lineage inheritance, and ceilings."""
    _set_deployment_layers(
        engine=database_engine, claims_enabled=True, facts_enabled=True
    )
    ingestor = _make_ingestor(
        engine=database_engine, tmp_path=tmp_path, default_processing="files_only"
    )

    levels = ingestor.processing_levels()
    assert levels.levels == ("files_only", "sources", "full")
    assert levels.default == "files_only"

    # Default ordinary upload uses files_only.
    f_only = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="notes.txt", mime="text/plain", content=b"files only body"
        ),
    )
    assert f_only.processing == "files_only"
    assert f_only.byte_size == len(b"files only body")

    with database_engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    """
                SELECT v.processing, v.status, v.current_representation_id, d.current_version_id
                FROM document_versions v
                JOIN documents d ON d.doc_id = v.doc_id
                WHERE v.version_id = :v
                """
                ),
                {"v": f_only.version_id},
            )
            .mappings()
            .one()
        )
        assert row["processing"] == "files_only"
        assert row["status"] == "ready"
        assert row["current_representation_id"] is None
        assert row["current_version_id"] == f_only.version_id

        convert_count = connection.execute(
            text(
                "SELECT count(*) FROM processing_state"
                " WHERE target_id = :v AND stage = 'convert'"
            ),
            {"v": f_only.version_id},
        ).scalar_one()
        assert convert_count == 0

        publish_count = connection.execute(
            text("SELECT count(*) FROM processing_state WHERE stage = 'publish_corpus'")
        ).scalar_one()
        assert publish_count >= 1

    # Duplicate bytes with conflicting explicit processing must fail with 409.
    with pytest.raises(ProcessingLevelConflictError):
        ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="notes.txt",
                mime="text/plain",
                content=b"files only body",
                processing="sources",
            ),
        )

    # Named source inherits stored per-file policy across default changes.
    obs1 = ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="connector",
        source_ref="drive:doc-1",
        upload=DocumentUpload(
            filename="spec.txt",
            mime="text/plain",
            content=b"revision 1",
            processing="files_only",
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref="r1",
        sync_cycle_id=None,
    )
    assert obs1.processing == "files_only"

    full_default_ingestor = _make_ingestor(
        engine=database_engine, tmp_path=tmp_path, default_processing="full"
    )
    obs2 = full_default_ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="connector",
        source_ref="drive:doc-1",
        upload=DocumentUpload(
            filename="spec.txt", mime="text/plain", content=b"revision 2"
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref="r2",
        sync_cycle_id=None,
    )
    assert obs2.processing == "files_only"

    with pytest.raises(ProcessingLevelConflictError):
        full_default_ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="connector",
            source_ref="drive:doc-1",
            upload=DocumentUpload(
                filename="spec.txt",
                mime="text/plain",
                content=b"revision 3",
                processing="full",
            ),
            versioning_mode="living",
            source_modified_at=None,
            source_version_ref="r3",
            sync_cycle_id=None,
        )

    # Deployment ceiling blocks explicit processing='full' on sources-only deployment.
    _set_deployment_layers(
        engine=database_engine, claims_enabled=False, facts_enabled=False
    )
    assert full_default_ingestor.processing_levels().levels == ("files_only", "sources")
    with pytest.raises(ProcessingLevelUnavailableError):
        full_default_ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="too-high.txt",
                mime="text/plain",
                content=b"blocked by ceiling",
                processing="full",
            ),
        )


def test_managed_storage_only_gate_and_bidirectional_admission_mismatch(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Managed files_only requires capability + wrapper gate and rejects mode mismatches."""
    _set_deployment_layers(
        engine=database_engine, claims_enabled=True, facts_enabled=True
    )

    no_storage_ingestor = _make_ingestor(
        engine=database_engine, tmp_path=tmp_path, meter_scope=_SCOPE_NO_STORAGE_ONLY
    )
    assert no_storage_ingestor.processing_levels().levels == ("sources", "full")
    with pytest.raises(ProcessingLevelUnavailableError):
        no_storage_ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="nope.txt",
                mime="text/plain",
                content=b"not enabled",
                processing="files_only",
            ),
            storage_only_admitted=True,
        )

    ingestor = _make_ingestor(
        engine=database_engine, tmp_path=tmp_path, meter_scope=_SCOPE
    )
    assert ingestor.processing_levels().levels == ("files_only", "sources", "full")

    # Missing wrapper gate fails closed with 403.
    with pytest.raises(StorageOnlyAdmissionRequiredError):
        ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="gated.txt",
                mime="text/plain",
                content=b"needs wrapper gate",
                processing="files_only",
            ),
            storage_only_admitted=False,
        )

    # With wrapper gate, succeeds with opaque IDs and zero AI measurements.
    registration_id = uuid4()
    admitted = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="gated.txt",
            mime="text/plain",
            content=b"needs wrapper gate",
            processing="files_only",
        ),
        storage_only_admitted=True,
        storage_registration_id=registration_id,
    )
    replay = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="gated.txt",
            mime="text/plain",
            content=b"needs wrapper gate",
            processing="files_only",
        ),
        storage_only_admitted=True,
        storage_registration_id=uuid4(),
    )
    assert not replay.created
    assert (
        replay.storage_registration_id
        == admitted.storage_registration_id
        == registration_id
    )
    assert (
        replay.registered_at == admitted.registered_at
        and replay.registered_at is not None
    )
    assert {"registered_at", "storage_registration_id"}.isdisjoint(replay.model_dump())
    assert admitted.processing == "files_only"
    assert admitted.byte_size == len(b"needs wrapper gate")
    expected_lin, expected_ver = managed_opaque_identities(
        identity_key=_SCOPE.identity_key,
        deployment_id=_DEPLOYMENT_ID,
        doc_id=admitted.doc_id,
        version_id=admitted.version_id,
    )
    assert admitted.opaque_lineage_id == expected_lin
    assert admitted.opaque_source_version_id == expected_ver

    with database_engine.connect() as connection:
        meas_count = connection.execute(
            text("SELECT count(*) FROM managed_ingest_measurements")
        ).scalar_one()
        assert meas_count == 0

    # Explicit AI level under storage-only wrapper admission fails with 409 mismatch.
    with pytest.raises(ProcessingLevelAdmissionMismatchError):
        ingestor.ingest(
            deployment_id=_DEPLOYMENT_ID,
            upload=DocumentUpload(
                filename="mismatch.txt",
                mime="text/plain",
                content=b"wants sources",
                processing="sources",
            ),
            storage_only_admitted=True,
        )

    # Bidirectional named-source policy vs admission mismatch.
    ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="connector",
        source_ref="s3:files-only-lineage",
        upload=DocumentUpload(
            filename="a.txt",
            mime="text/plain",
            content=b"v1 files_only",
            processing="files_only",
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref="v1",
        sync_cycle_id=None,
        storage_only_admitted=True,
    )
    with pytest.raises(ProcessingLevelAdmissionMismatchError) as exc_info:
        ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="connector",
            source_ref="s3:files-only-lineage",
            upload=DocumentUpload(
                filename="a.txt", mime="text/plain", content=b"v2 wrong gate"
            ),
            versioning_mode="living",
            source_modified_at=None,
            source_version_ref="v2",
            sync_cycle_id=None,
            storage_only_admitted=False,
        )
    assert exc_info.value.detail["retry_with_processing"] == "files_only"

    ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="connector",
        source_ref="s3:sources-lineage",
        upload=DocumentUpload(
            filename="b.txt",
            mime="text/plain",
            content=b"v1 sources",
            processing="sources",
        ),
        versioning_mode="living",
        source_modified_at=None,
        source_version_ref="v1",
        sync_cycle_id=None,
        storage_only_admitted=False,
    )
    with pytest.raises(ProcessingLevelAdmissionMismatchError) as exc_info2:
        ingestor.ingest_observed(
            deployment_id=_DEPLOYMENT_ID,
            source_kind="connector",
            source_ref="s3:sources-lineage",
            upload=DocumentUpload(
                filename="b.txt", mime="text/plain", content=b"v2 wrong gate"
            ),
            versioning_mode="living",
            source_modified_at=None,
            source_version_ref="v2",
            sync_cycle_id=None,
            storage_only_admitted=True,
        )
    assert exc_info2.value.detail["retry_with_processing"] == "sources"


def test_mixed_boundaries_no_auto_promotion_and_preserve_legacy_sources(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Seed, backfill, and preserve_legacy_sources never silently promote lower-level versions."""
    _set_deployment_layers(
        engine=database_engine, claims_enabled=False, facts_enabled=False
    )
    ingestor = _make_ingestor(engine=database_engine, tmp_path=tmp_path)

    # Create a legacy processing IS NULL row on a sources-only deployment.
    legacy = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="legacy.txt", mime="text/plain", content=b"legacy sources doc"
        ),
    )
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE document_versions SET processing = NULL WHERE version_id = :v"
            ),
            {"v": legacy.version_id},
        )

    # Upgrading ceiling with preserve_legacy_sources=True stamps NULL -> 'sources'
    # atomically and creates zero gaps / zero auto-promotion.
    layer_catalog = ProcessingLayerCatalog(engine=database_engine)
    changes = layer_catalog.reconcile_settings(
        claims_enabled=True, facts_enabled=True, preserve_legacy_sources=True
    )
    assert len(changes) == 2

    with database_engine.connect() as connection:
        stamped = connection.execute(
            text("SELECT processing FROM document_versions WHERE version_id = :v"),
            {"v": legacy.version_id},
        ).scalar_one()
        assert stamped == "sources"
        gap_count = connection.execute(
            text("SELECT count(*) FROM processing_layer_gaps WHERE doc_id = :d"),
            {"d": legacy.doc_id},
        ).scalar_one()
        assert gap_count == 0

    # In a mixed full-ceiling deployment, register files_only and sources versions.
    f_only = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="raw.txt",
            mime="text/plain",
            content=b"raw files_only",
            processing="files_only",
        ),
    )
    src = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="src.txt",
            mime="text/plain",
            content=b"sources only",
            processing="sources",
        ),
    )
    with database_engine.begin() as connection:
        take_layer_fence_on(connection=connection)
        enqueued = claims_boundary_on(
            connection=connection, version_id=src.version_id, lane=ProcessingLane.STEADY
        )
        assert enqueued == []

    assert layer_catalog.seed(batch_size=50) == 0
    with database_engine.connect() as connection:
        states = layer_states_on(connection=connection)
        assert states.claims == "enabled"
        assert states.facts == "enabled"

    # BackfillSeeder must skip files_only for content stages and sources for claims stages.
    with database_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO processing_state (
                  processing_id, target_kind, target_id, stage, component_version,
                  content_hash, lane, status, attempts, max_attempts, finished_at, payload
                ) VALUES
                  (:p1, 'document_version', :v_fo, 'convert', 'e0-old', 'h1', 'steady', 'succeeded', 1, 3, clock_timestamp(), '{}'::jsonb),
                  (:p2, 'document_version', :v_src, 'extract_claims', 'e2-old', 'h2', 'steady', 'succeeded', 1, 3, clock_timestamp(), '{}'::jsonb)
                """
            ),
            {
                "p1": uuid4(),
                "p2": uuid4(),
                "v_fo": f_only.version_id,
                "v_src": src.version_id,
            },
        )
    seeder = BackfillSeeder(engine=database_engine, settings=BackfillSeederSettings())
    seeder.seed_batch(
        request=BackfillSeedRequest(
            stage=PipelineStage.CONVERT, component_version="e0-new"
        )
    )
    seeder.seed_batch(
        request=BackfillSeedRequest(
            stage=PipelineStage.EXTRACT_CLAIMS, component_version="e2-new"
        )
    )
    with database_engine.connect() as connection:
        fo_convert = connection.execute(
            text(
                "SELECT count(*) FROM processing_state"
                " WHERE target_id = :v AND stage = 'convert' AND component_version = 'e0-new'"
            ),
            {"v": f_only.version_id},
        ).scalar_one()
        assert fo_convert == 0
        src_claims = connection.execute(
            text(
                "SELECT count(*) FROM processing_state"
                " WHERE target_id = :v AND stage = 'extract_claims' AND component_version = 'e2-new'"
            ),
            {"v": src.version_id},
        ).scalar_one()
        assert src_claims == 0


def test_readiness_inventory_and_static_partial_boundary(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Readiness, inventory filtering, and zero-overhead static partial disclosure work."""
    _set_deployment_layers(
        engine=database_engine, claims_enabled=True, facts_enabled=True
    )
    ingestor = _make_ingestor(engine=database_engine, tmp_path=tmp_path)

    f_only = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="f.txt", mime="text/plain", content=b"f1", processing="files_only"
        ),
    )
    src = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="s.txt", mime="text/plain", content=b"s1", processing="sources"
        ),
    )

    readiness = PipelineReadinessCatalog(
        engine=database_engine,
        expected_components={
            PipelineStage.CONVERT: "e0-convert-v1",
            PipelineStage.STRUCTURE: "e0-structure-v1",
            PipelineStage.CHUNK: "e1-chunk-v1",
            PipelineStage.EMBED_CHUNK: E1_EMBED_VERSION,
        },
    )
    report = readiness.inspect(
        version_ids=(f_only.version_id, src.version_id),
        include_processing=True,
        require=ReadinessRequirements(
            pipeline=True, p1=False, live_graph=False, p3=False
        ),
    )
    by_id = {v.version_id: v for v in report.versions}
    assert by_id[f_only.version_id].ready is True
    assert by_id[f_only.version_id].stages == ()
    assert by_id[f_only.version_id].processing == "files_only"
    assert by_id[src.version_id].processing == "sources"
    assert by_id[src.version_id].ready is False

    inventory = DocumentInventory(engine=database_engine)
    fo_page = inventory.list_documents(
        deployment_id=_DEPLOYMENT_ID, processing="files_only"
    )
    assert [d.doc_id for d in fo_page.documents] == [f_only.doc_id]
    assert fo_page.documents[0].latest.processing == "files_only"

    src_page = inventory.list_documents(
        deployment_id=_DEPLOYMENT_ID, processing="sources"
    )
    assert [d.doc_id for d in src_page.documents] == [src.doc_id]
    assert src_page.documents[0].latest.processing == "sources"

    # Zero-overhead static partial boundary on configured deployment.
    with database_engine.connect() as connection:
        admission = admit_layers_on(
            connection=connection,
            channels=frozenset({ProcessingLayer.SOURCES}),
            requested=None,
        )
        assert admission.partial == frozenset({ProcessingLayer.SOURCES})
        assert admission.complete is False


def test_explicit_promotion_files_only_and_sources_managed_and_selfhost(
    database_engine: Engine, tmp_path: Path
) -> None:
    """Explicit promotion handles files_only->sources->full, snapshot order, stale checks, and billing guards."""
    _set_deployment_layers(
        engine=database_engine, claims_enabled=True, facts_enabled=True
    )
    catalog = DocumentCatalog(engine=database_engine)
    ledger = WorkLedger(engine=database_engine, settings=WorkLedgerSettings())
    raw_store = LocalFSObjectStore(root=tmp_path / "raw")
    artifact_store = LocalFSObjectStore(root=tmp_path / "artifacts")
    receipts = _ControlledReceipts()
    readiness = _ControlledReadiness()
    meter = ManagedMeterCatalog(
        engine=database_engine,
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
            engine=database_engine, work=work, dispatch_profile=_DISPATCH_PROFILE
        ),
    )

    # 1. Managed files_only -> sources promotion reuses v4 ingest with identical opaque IDs.
    fo = ingestor.ingest(
        deployment_id=_DEPLOYMENT_ID,
        upload=DocumentUpload(
            filename="promo.txt",
            mime="text/plain",
            content=b"promote me through levels",
            processing="files_only",
        ),
        storage_only_admitted=True,
    )
    preview = inspect_file_promotion(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(fo.version_id,),
        target="sources",
        meter_scope=_SCOPE,
        routable_mimes=frozenset({"text/plain"}),
    )
    assert len(preview.eligible) == 1
    cand = preview.eligible[0]
    assert cand.route == "ingest"
    assert cand.opaque_lineage_id == fo.opaque_lineage_id
    assert cand.opaque_source_version_id == fo.opaque_source_version_id

    # Stale preview check fails closed.
    with pytest.raises(FilePromotionError) as stale_err:
        promote_versions(
            engine=database_engine,
            deployment_id=_DEPLOYMENT_ID,
            version_ids=(fo.version_id,),
            target="sources",
            promotion_request_id=uuid4(),
            meter_scope=_SCOPE,
            routable_mimes=frozenset({"text/plain"}),
            expected_versions={fo.version_id: ("files_only", "wrong-hash", None)},
        )
    assert stale_err.value.code == "stale_promotion_preview"

    promo_req_1 = uuid4()
    promoted = promote_versions(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(fo.version_id,),
        target="sources",
        promotion_request_id=promo_req_1,
        meter_scope=_SCOPE,
        routable_mimes=frozenset({"text/plain"}),
        expected_versions={fo.version_id: (cand.from_level, cand.content_hash, None)},
    )
    assert promoted.enrolled_version_ids == (fo.version_id,)

    # Idempotent retry with the SAME request ID succeeds as already_enrolled.
    retried = promote_versions(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(fo.version_id,),
        target="sources",
        promotion_request_id=promo_req_1,
        meter_scope=_SCOPE,
        routable_mimes=frozenset({"text/plain"}),
    )
    assert retried.already_enrolled_version_ids == (fo.version_id,)

    # A DIFFERENT request ID cannot bypass expected_versions stale-preview checks.
    with pytest.raises(FilePromotionError):
        promote_versions(
            engine=database_engine,
            deployment_id=_DEPLOYMENT_ID,
            version_ids=(fo.version_id,),
            target="sources",
            promotion_request_id=uuid4(),
            meter_scope=_SCOPE,
            routable_mimes=frozenset({"text/plain"}),
            expected_versions={
                fo.version_id: (cand.from_level, cand.content_hash, None)
            },
        )

    # Drive CONVERT + v4 meter settlement: profile must be -sources-v1 and opaque IDs identical.
    assert (
        worker.run_one(
            stage=PipelineStage.CONVERT, lane=ProcessingLane.BACKFILL
        ).outcome
        is RunResultOutcome.ADMISSION_PARKED
    )
    assert meter.drain_once().measurements_accepted == 1
    assert len(receipts.v4_measurements) == 1
    m_v4 = receipts.v4_measurements[0]
    assert m_v4.opaque_lineage_id == fo.opaque_lineage_id
    assert m_v4.opaque_source_version_id == fo.opaque_source_version_id
    assert m_v4.processing_profile_id.endswith("-sources-v1")

    assert (
        worker.run_one(
            stage=PipelineStage.CONVERT, lane=ProcessingLane.BACKFILL
        ).outcome
        is RunResultOutcome.SUCCEEDED
    )
    _mark_sources_ready_and_open_gap(
        engine=database_engine,
        doc_id=fo.doc_id,
        version_id=fo.version_id,
        content_len=len(b"promote me through levels"),
    )
    readiness.sources_ready.add(fo.version_id)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET outcome_next_attempt_at = NULL"
                " WHERE version_id = :v"
            ),
            {"v": fo.version_id},
        )
    assert meter.drain_once().outcomes_accepted == 1

    # 2. Unmetered selfhost promotion MUST refuse a version with a managed measurement.
    with pytest.raises(FilePromotionError) as bypass_err:
        promote_versions(
            engine=database_engine,
            deployment_id=_DEPLOYMENT_ID,
            version_ids=(fo.version_id,),
            target="full",
            promotion_request_id=uuid4(),
            meter_scope=None,
        )
    assert bypass_err.value.code == "managed_version_requires_meter_scope"

    # 3. Managed sources -> full delegates to D184 layer_upgrade without flipping deployment layers.
    full_preview = inspect_file_promotion(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(fo.version_id,),
        target="full",
        meter_scope=_SCOPE,
    )
    assert len(full_preview.eligible) == 1
    full_cand = full_preview.eligible[0]
    assert full_cand.route == "layer_upgrade"
    assert full_cand.upgrade_candidate is not None

    promo_req_2 = uuid4()
    full_res = promote_versions(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(fo.version_id,),
        target="full",
        promotion_request_id=promo_req_2,
        meter_scope=_SCOPE,
        expected_versions={
            fo.version_id: (
                full_cand.from_level,
                full_cand.content_hash,
                full_cand.upgrade_candidate.parent_measurement_id,
            )
        },
    )
    assert full_res.enrolled_version_ids == (fo.version_id,)
    assert len(full_res.enrolled_upgrade_measurement_ids) == 1

    # Settle upgrade measurement and outcome -> document_versions.processing becomes 'full'.
    assert meter.drain_once().measurements_accepted == 1
    assert len(receipts.upgrade_measurements) == 1
    readiness.full_ready.add(fo.version_id)
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE managed_ingest_measurements SET outcome_next_attempt_at = NULL"
                " WHERE upgrade_version_id = :v"
            ),
            {"v": fo.version_id},
        )
    assert meter.drain_once().outcomes_accepted == 1

    with database_engine.connect() as connection:
        final_proc = connection.execute(
            text("SELECT processing FROM document_versions WHERE version_id = :v"),
            {"v": fo.version_id},
        ).scalar_one()
        assert final_proc == "full"

    # 4. Snapshot chronological predecessor check for files_only editions.
    snap1 = ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="connector",
        source_ref="snap:series-1",
        upload=DocumentUpload(
            filename="e1.txt",
            mime="text/plain",
            content=b"edition 1",
            processing="files_only",
        ),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref="e1",
        sync_cycle_id=None,
        storage_only_admitted=True,
    )
    snap2 = ingestor.ingest_observed(
        deployment_id=_DEPLOYMENT_ID,
        source_kind="connector",
        source_ref="snap:series-1",
        upload=DocumentUpload(
            filename="e2.txt",
            mime="text/plain",
            content=b"edition 2",
            processing="files_only",
        ),
        versioning_mode="snapshot",
        source_modified_at=None,
        source_version_ref="e2",
        sync_cycle_id=None,
        storage_only_admitted=True,
    )
    blocked = inspect_file_promotion(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(snap2.version_id,),
        target="sources",
        meter_scope=_SCOPE,
        routable_mimes=frozenset({"text/plain"}),
    )
    assert len(blocked.eligible) == 0
    assert len(blocked.ineligible) == 1
    assert blocked.ineligible[0].required_predecessor_version_ids == (snap1.version_id,)

    both = inspect_file_promotion(
        engine=database_engine,
        deployment_id=_DEPLOYMENT_ID,
        version_ids=(snap1.version_id, snap2.version_id),
        target="sources",
        meter_scope=_SCOPE,
        routable_mimes=frozenset({"text/plain"}),
    )
    assert [c.version_id for c in both.eligible] == [snap1.version_id, snap2.version_id]
