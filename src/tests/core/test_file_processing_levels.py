"""Unit tests for D185 per-file processing levels (models, HTTP, workers)."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from typing import cast
from uuid import UUID
from uuid import uuid4

from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pydantic import ValidationError
import pytest

from remember.models import DocumentVersionSummary
from remember.models import IngestedVersion
from remember.models import IngestProcessingLevels
from remember.models import PROCESSING_LEVELS
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.core import ConversionRouter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.model import ClaimedWork
from rememberstack.model import ConversionError
from rememberstack.model import ConvertSource
from rememberstack.model import CurrentTemporalScope
from rememberstack.model import DocumentPage
from rememberstack.model import DocumentSummary
from rememberstack.model import DocumentUpload
from rememberstack.model import Envelope
from rememberstack.model import Freshness
from rememberstack.model import Grain
from rememberstack.model import Negative
from rememberstack.model import NegativeKind
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import ObjectKey
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingLevelAdmissionMismatchError
from rememberstack.model import ProcessingLevelConflictError
from rememberstack.model import ProcessingLevelUnavailableError
from rememberstack.model import ProcessingTarget
from rememberstack.model import StorageOnlyAdmissionRequiredError
from rememberstack.model import StoredObjectRefusedError
from rememberstack.model.auth import PerimeterScope
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.model.processing_layers import LayerAdmission
from rememberstack.model.processing_layers import LayerConfiguration
from rememberstack.model.processing_layers import processing_level_layers
from rememberstack.profiles.selfhost import SelfHostProfile
from rememberstack.profiles.selfhost import SelfHostSettings
from rememberstack.spine.document_catalog import DocumentCatalog
from rememberstack.spine.managed_metering import _opaque_identity
from rememberstack.spine.managed_metering import managed_opaque_identities
from rememberstack.surfaces.http_api import build_api
from rememberstack.surfaces.http_api import INGESTED_VERSION_STATE_KEY
from rememberstack.surfaces.http_api import STORAGE_ONLY_ADMITTED_STATE_KEY
from rememberstack.surfaces.query_engine import disclose_layers
from rememberstack.surfaces.route_scope import required_scope
from rememberstack.workers.e0 import ConvertHandler
from rememberstack.workers.e0 import UploadIngestor

_DEPLOYMENT_ID = UUID("11111111-1111-1111-1111-111111110185")
_ORG_ID = UUID("22222222-2222-2222-2222-222222220185")
_PROJECT_ID = UUID("33333333-3333-3333-3333-333333330185")
_DOC_ID = UUID("44444444-4444-4444-4444-444444440185")
_VERSION_ID = UUID("55555555-5555-5555-5555-555555550185")
_AT = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)


class _UnusedEngine:
    """Placeholder engine for pure HTTP unit tests."""


def test_models_and_internal_fields_serialization() -> None:
    """Public JSON exposes processing while excluding internal metering fields."""
    assert PROCESSING_LEVELS == ("files_only", "sources", "full")

    levels = IngestProcessingLevels(
        levels=("files_only", "sources", "full"), default="sources"
    )
    assert levels.model_dump(mode="json") == {
        "levels": ["files_only", "sources", "full"],
        "default": "sources",
    }

    ingested = IngestedVersion(
        deployment_id=_DEPLOYMENT_ID,
        doc_id=_DOC_ID,
        version_id=_VERSION_ID,
        content_hash="a" * 64,
        created=True,
        mime="text/plain",
        title="note.txt",
        versioning_mode="snapshot",
        processing="files_only",
        byte_size=42,
        opaque_lineage_id="lin-1",
        opaque_source_version_id="ver-1",
    )
    assert ingested.byte_size == 42
    assert ingested.opaque_lineage_id == "lin-1"
    assert ingested.opaque_source_version_id == "ver-1"
    dumped = ingested.model_dump(mode="json")
    assert dumped["processing"] == "files_only"
    assert "byte_size" not in dumped
    assert "opaque_lineage_id" not in dumped
    assert "opaque_source_version_id" not in dumped

    summary = DocumentVersionSummary(
        version_id=_VERSION_ID,
        version_no=1,
        status="ready",
        ingested_at=_AT,
        processing="sources",
    )
    assert summary.model_dump(mode="json")["processing"] == "sources"

    upload = DocumentUpload(
        filename="report.pdf",
        mime="application/pdf",
        content=b"%PDF-1.4",
        processing="files_only",
    )
    assert upload.processing == "files_only"


def test_managed_opaque_identities_matches_metering_helper() -> None:
    """Storage-only confirmation and v4 metering derive identical opaque IDs."""
    key = SecretStr("shared-test-key")
    lineage, version = managed_opaque_identities(
        identity_key=key,
        deployment_id=_DEPLOYMENT_ID,
        doc_id=_DOC_ID,
        version_id=_VERSION_ID,
    )
    assert lineage == _opaque_identity(
        identity_key=key.get_secret_value().encode("utf-8"),
        domain="lineage",
        deployment_id=_DEPLOYMENT_ID,
        local_id=_DOC_ID,
    )
    assert version == _opaque_identity(
        identity_key=key.get_secret_value().encode("utf-8"),
        domain="source-version",
        deployment_id=_DEPLOYMENT_ID,
        local_id=_VERSION_ID,
    )


def test_layer_configuration_ceilings_and_partial_boundary() -> None:
    """LayerConfiguration computes ceilings, defaults, and static partial disclosure."""
    sources_cfg = LayerConfiguration(
        claims_enabled=False, facts_enabled=False, configured=True
    )
    full_cfg = LayerConfiguration(
        claims_enabled=True, facts_enabled=True, configured=True
    )
    unconfigured = LayerConfiguration(
        claims_enabled=True, facts_enabled=True, configured=False
    )

    assert sources_cfg.allows_processing(processing="files_only") is True
    assert sources_cfg.allows_processing(processing="sources") is True
    assert sources_cfg.allows_processing(processing="full") is False
    assert sources_cfg.default_processing_level() == "sources"
    assert sources_cfg.supported_processing_levels(allow_files_only=True) == (
        "files_only",
        "sources",
    )
    assert sources_cfg.supported_processing_levels(allow_files_only=False) == (
        "sources",
    )

    assert full_cfg.allows_processing(processing="full") is True
    assert full_cfg.default_processing_level() == "full"
    assert full_cfg.supported_processing_levels(allow_files_only=True) == (
        "files_only",
        "sources",
        "full",
    )
    assert full_cfg.supported_processing_levels(allow_files_only=False) == (
        "sources",
        "full",
    )
    assert unconfigured.default_processing_level() == "full"

    assert processing_level_layers(processing="files_only") == frozenset()
    assert processing_level_layers(processing="sources") == frozenset(
        {ProcessingLayer.SOURCES}
    )
    assert processing_level_layers(processing="full") == frozenset(ProcessingLayer)

    admission = LayerAdmission(
        consulted=frozenset({ProcessingLayer.SOURCES}),
        partial=frozenset({ProcessingLayer.SOURCES}),
    )
    assert admission.complete is False
    assert "lower processing level" in admission.boundary_explanation()
    empty_env = Envelope(
        grain=Grain.EVIDENCE,
        temporal_scope=CurrentTemporalScope(evaluated_at=_AT, believed_at=_AT),
        freshness=Freshness(pg_live_ts=_AT),
        negative=Negative(
            kind=NegativeKind.KNOWN_EMPTY, explanation="no matching chunks"
        ),
    )
    disclosed = disclose_layers(envelope=empty_env, admission=admission)
    assert disclosed.negative is not None
    assert disclosed.negative.kind is NegativeKind.BOUNDARY
    assert "lower processing level" in disclosed.negative.explanation

    hit_env = Envelope(
        grain=Grain.EVIDENCE,
        temporal_scope=CurrentTemporalScope(evaluated_at=_AT, believed_at=_AT),
        freshness=Freshness(pg_live_ts=_AT),
    )
    assert disclose_layers(envelope=hit_env, admission=admission).negative is None


def test_selfhost_settings_processing_defaults_and_meter_scope() -> None:
    """SelfHostSettings parses D185 env fields and forwards them to ManagedMeterScope."""
    settings = SelfHostSettings(
        deployment_id=_DEPLOYMENT_ID,
        default_processing="files_only",
        meter_storage_only_enabled=True,
        meter_org_id=_ORG_ID,
        meter_project_id=_PROJECT_ID,
        meter_identity_key=SecretStr("umc_mik_0123456789abcdef0123456789abcdef"),
        meter_ingest_url="http://127.0.0.1:9999/v1/meter",
        meter_ingest_token=SecretStr("umc_mi_test_token"),
    )
    scope = SelfHostProfile._managed_meter_scope(
        cast(
            SelfHostProfile,
            SimpleNamespace(
                _settings=settings, _provider_dispatch_profile=lambda: "d" * 64
            ),
        )
    )
    assert scope is not None
    assert scope.default_processing == "files_only"
    assert scope.allow_storage_only is True

    with pytest.raises(ValidationError):
        SelfHostSettings(
            deployment_id=_DEPLOYMENT_ID,
            default_processing="invalid",  # type: ignore[arg-type]
        )


class _FakeIngestor:
    """Configurable ingestor double for HTTP route tests."""

    def __init__(
        self,
        *,
        levels: IngestProcessingLevels | None = None,
        error: Exception | None = None,
    ) -> None:
        self._levels = levels or IngestProcessingLevels(
            levels=("files_only", "sources", "full"), default="full"
        )
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def processing_levels(self) -> IngestProcessingLevels:
        return self._levels

    def ingest(
        self,
        *,
        deployment_id: UUID,
        upload: DocumentUpload,
        lane: ProcessingLane = ProcessingLane.STEADY,
        principal: Any = None,
        storage_only_admitted: bool = False,
    ) -> IngestedVersion:
        self.calls.append(
            {
                "deployment_id": deployment_id,
                "upload": upload,
                "lane": lane,
                "principal": principal,
                "storage_only_admitted": storage_only_admitted,
            }
        )
        if self._error is not None:
            raise self._error
        return IngestedVersion(
            deployment_id=deployment_id,
            doc_id=_DOC_ID,
            version_id=_VERSION_ID,
            content_hash="b" * 64,
            created=True,
            mime=upload.mime,
            title=upload.title or upload.filename,
            versioning_mode="snapshot",
            processing=upload.processing or self._levels.default,
            byte_size=len(upload.content),
            opaque_lineage_id="opaque-lin",
            opaque_source_version_id="opaque-ver",
        )


def test_http_processing_levels_and_with_processing_routes() -> None:
    """GET /ingest/processing-levels and POST /ingest/with-processing work end-to-end."""
    assert (
        required_scope(method="GET", path="/ingest/processing-levels")
        is PerimeterScope.INGEST
    )
    assert (
        required_scope(method="POST", path="/ingest/with-processing")
        is PerimeterScope.INGEST
    )

    ingestor = _FakeIngestor(
        levels=IngestProcessingLevels(
            levels=("files_only", "sources"), default="sources"
        )
    )
    app = build_api(
        engine=_UnusedEngine(),  # type: ignore[arg-type]
        deployment_id=_DEPLOYMENT_ID,
        ingest=ingestor,  # type: ignore[arg-type]
    )
    observed_state: dict[str, Any] = {}

    @app.middleware("http")
    async def _wrapper_bridge(request: Request, call_next: Any) -> Any:
        if request.headers.get("X-Test-Storage-Only") == "1":
            setattr(request.state, STORAGE_ONLY_ADMITTED_STATE_KEY, True)
        response = await call_next(request)
        observed_state["ingested"] = getattr(
            request.state, INGESTED_VERSION_STATE_KEY, None
        )
        return response

    client = TestClient(app)

    preflight = client.get("/ingest/processing-levels")
    assert preflight.status_code == 200
    assert preflight.json() == {
        "levels": ["files_only", "sources"],
        "default": "sources",
    }

    resp = client.post(
        "/ingest/with-processing",
        params={
            "processing": "files_only",
            "filename": "deck.bin",
            "mime": "application/octet-stream",
        },
        content=b"raw-bytes",
        headers={
            "Content-Type": "application/octet-stream",
            "X-Test-Storage-Only": "1",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["processing"] == "files_only"
    assert "byte_size" not in body
    assert "opaque_lineage_id" not in body
    assert ingestor.calls[0]["upload"].processing == "files_only"
    assert ingestor.calls[0]["storage_only_admitted"] is True

    captured = observed_state["ingested"]
    assert isinstance(captured, IngestedVersion)
    assert captured.byte_size == len(b"raw-bytes")
    assert captured.opaque_lineage_id == "opaque-lin"
    assert captured.opaque_source_version_id == "opaque-ver"

    legacy = client.post(
        "/ingest",
        params={"filename": "note.txt", "mime": "text/plain"},
        content=b"note",
        headers={"Content-Type": "text/plain"},
    )
    assert legacy.status_code == 200
    assert "processing" not in legacy.json()
    assert observed_state["ingested"].processing == "sources"

    bad = client.post(
        "/ingest/with-processing",
        params={
            "processing": "bogus",
            "filename": "deck.bin",
            "mime": "application/octet-stream",
        },
        content=b"raw-bytes",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert bad.status_code == 422

    missing = client.post(
        "/ingest/with-processing",
        params={"filename": "deck.bin", "mime": "application/octet-stream"},
        content=b"raw-bytes",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert missing.status_code == 422


@pytest.mark.parametrize(
    ("error", "expected_status", "expected_code"),
    [
        (
            ProcessingLevelConflictError(
                existing_processing="sources",
                requested_processing="files_only",
                doc_id=_DOC_ID,
            ),
            409,
            "processing_level_conflict",
        ),
        (
            ProcessingLevelUnavailableError(processing="full"),
            409,
            "processing_level_unavailable",
        ),
        (StorageOnlyAdmissionRequiredError(), 403, "storage_only_admission_required"),
        (
            ProcessingLevelAdmissionMismatchError(
                existing_processing="files_only",
                storage_only_admitted=False,
                doc_id=_DOC_ID,
            ),
            409,
            "processing_level_admission_mismatch",
        ),
    ],
)
def test_http_processing_level_error_mapping(
    error: Exception, expected_status: int, expected_code: str
) -> None:
    """D185 domain errors map to structured HTTP error codes without silent fallback."""
    app = build_api(
        engine=_UnusedEngine(),  # type: ignore[arg-type]
        deployment_id=_DEPLOYMENT_ID,
        ingest=_FakeIngestor(error=error),  # type: ignore[arg-type]
    )
    client = TestClient(app)
    resp = client.post(
        "/ingest/with-processing",
        params={"processing": "files_only", "filename": "a.txt", "mime": "text/plain"},
        content=b"hello",
        headers={"Content-Type": "text/plain"},
    )
    assert resp.status_code == expected_status, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == expected_code


def test_http_documents_list_forwards_processing_filter() -> None:
    """GET /documents forwards valid processing filter and rejects unknown values."""
    recorded: list[dict[str, Any]] = []

    class _Inventory:
        def list_documents(
            self,
            *,
            deployment_id: UUID,
            limit: int = 50,
            cursor: str | None = None,
            status: str | None = None,
            processing: str | None = None,
            include_archived: bool = False,
            include_processing: bool = False,
            include_pending_quote: bool = False,
        ) -> DocumentPage:
            recorded.append(
                {
                    "deployment_id": deployment_id,
                    "processing": processing,
                    "status": status,
                }
            )
            return DocumentPage(
                documents=(
                    DocumentSummary(
                        doc_id=_DOC_ID,
                        title="raw.bin",
                        source_kind="upload",
                        source_uri=None,
                        first_seen_at=_AT,
                        latest=DocumentVersionSummary(
                            version_id=_VERSION_ID,
                            version_no=1,
                            status="ready",
                            ingested_at=_AT,
                            processing="files_only"
                            if include_processing or processing
                            else None,
                        ),
                        serving=True,
                    ),
                ),
                next_cursor=None,
            )

    client = TestClient(
        build_api(
            engine=_UnusedEngine(),  # type: ignore[arg-type]
            deployment_id=_DEPLOYMENT_ID,
            documents=_Inventory(),  # type: ignore[arg-type]
        )
    )
    resp = client.get("/documents", params={"processing": "files_only"})
    assert resp.status_code == 200
    assert recorded[-1]["processing"] == "files_only"
    assert resp.json()["documents"][0]["latest"]["processing"] == "files_only"

    assert "processing" not in client.get("/documents").json()["documents"][0]["latest"]
    opted_in = client.get("/documents", params={"include_processing": "true"})
    assert opted_in.json()["documents"][0]["latest"]["processing"] == "files_only"
    bad = client.get("/documents", params={"processing": "partial"})
    assert bad.status_code == 422


def test_convert_handler_refuses_files_only_and_checks_profile(tmp_path: Path) -> None:
    """ConvertHandler never converts files_only and pins v4 profile to version.processing."""
    raw_store = LocalFSObjectStore(root=tmp_path / "raw")
    artifact_store = LocalFSObjectStore(root=tmp_path / "artifacts")
    raw_key = ObjectKey("raw/a/b/c")
    raw_store.write_bytes(key=raw_key, content=b"hello world", storage_class="cold")

    class _FakeCatalog:
        def __init__(self, source: ConvertSource) -> None:
            self._source = source
            self.failed: list[str] = []

        def convert_source(self, *, version_id: UUID) -> ConvertSource:
            assert version_id == self._source.version_id
            return self._source

        def mark_version_failed(self, *, version_id: UUID, error: str) -> None:
            self.failed.append(f"{version_id}:{error}")

        def processing_profile_id(self, *, processing: str | None = None) -> str:
            if processing == "sources":
                return "managed-ingest-sources-v1"
            return "managed-ingest-standard-v1"

    work = ClaimedWork(
        processing_id=uuid4(),
        target_kind=ProcessingTarget.DOCUMENT_VERSION,
        target_id=_VERSION_ID,
        stage=PipelineStage.CONVERT,
        component_version="e0-convert-v1",
        content_hash="c" * 64,
        payload={"version_id": str(_VERSION_ID)},
        attempt=1,
        lane=ProcessingLane.STEADY,
    )

    files_only_source = ConvertSource(
        version_id=_VERSION_ID,
        doc_id=_DOC_ID,
        raw_uri=f"file://{tmp_path / 'raw' / 'raw' / 'a' / 'b' / 'c'}",
        mime="text/plain",
        title="note.txt",
        content_hash="c" * 64,
        processing="files_only",
    )
    catalog = _FakeCatalog(files_only_source)
    handler = ConvertHandler(
        catalog=cast(DocumentCatalog, catalog),
        raw_store=raw_store,
        artifact_store=artifact_store,
        router=ConversionRouter(routes={"text/plain": MarkdownPassthroughConverter()}),
        deployment_id=_DEPLOYMENT_ID,
    )
    with pytest.raises(NonRetryableHandlerError, match="files_only"):
        handler.handle(work=work, meter=SimpleNamespace())  # type: ignore[arg-type]
    assert catalog.failed == []

    # Verify _require_v4_approval rejects a receipt whose layer_profile mismatches
    # source.processing.
    sources_source = ConvertSource(
        version_id=_VERSION_ID,
        doc_id=_DOC_ID,
        raw_uri=files_only_source.raw_uri,
        mime="text/plain",
        title="note.txt",
        content_hash="c" * 64,
        processing="sources",
    )
    mismatched_catalog = _FakeCatalog(sources_source)
    metered_handler = ConvertHandler(
        catalog=cast(DocumentCatalog, mismatched_catalog),
        raw_store=raw_store,
        artifact_store=artifact_store,
        router=ConversionRouter(routes={"text/plain": MarkdownPassthroughConverter()}),
        deployment_id=_DEPLOYMENT_ID,
        meter_scope=ManagedMeterScope(
            org_id=_ORG_ID, project_id=_PROJECT_ID, identity_key=SecretStr("k")
        ),
    )
    bad_approval = SimpleNamespace(
        measurement=SimpleNamespace(
            cost_class="document_passthrough",
            processing_profile_id="p:document_passthrough-standard-v1",
        ),
        authorization=SimpleNamespace(
            dispatch_expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)
        ),
    )
    with pytest.raises(ConversionError, match="d185_processing_level_profile_mismatch"):
        metered_handler._require_v4_approval(
            source=sources_source,
            converter=MarkdownPassthroughConverter(),
            approval=bad_approval,  # type: ignore[arg-type]
        )


def test_ingest_stored_wraps_processing_errors_as_refused(tmp_path: Path) -> None:
    """UploadIngestor.ingest_stored converts D185 admission errors into StoredObjectRefusedError."""
    raw_store = LocalFSObjectStore(root=tmp_path / "raw")
    key = ObjectKey("uploads/0123456789abcdef0123456789abcdef")
    raw_store.write_bytes(key=key, content=b"hello stored", storage_class="cold")

    class _RefusingCatalog:
        def __init__(self) -> None:
            self.discarded: list[str] = []

        def record_upload(self, **_: Any) -> IngestedVersion:
            raise ProcessingLevelAdmissionMismatchError(
                existing_processing="files_only",
                storage_only_admitted=False,
                doc_id=_DOC_ID,
            )

        def record_discard(
            self, *, deployment_id: UUID, key: str, content_hash: str
        ) -> bool:
            del deployment_id, content_hash
            self.discarded.append(key)
            return True

        def raw_object_registered(self, *, key: str) -> bool:
            del key
            return False

    class _AllowAdmission:
        def guard_ingest(self, **_: Any) -> None:
            return None

        def lineage_doc_id(
            self, *, deployment_id: UUID, source_kind: str, source_ref: str
        ) -> UUID:
            del deployment_id, source_kind, source_ref
            return _DOC_ID

    ingestor = UploadIngestor(
        catalog=cast(DocumentCatalog, _RefusingCatalog()),
        raw_store=raw_store,
        admission=_AllowAdmission(),  # type: ignore[arg-type]
        routable_mimes=frozenset({"text/plain"}),
    )
    with pytest.raises(StoredObjectRefusedError, match="files_only"):
        ingestor.ingest_stored(
            deployment_id=_DEPLOYMENT_ID,
            key=key,
            size=len(b"hello stored"),
            mime="text/plain",
            filename="doc.txt",
            processing="sources",
        )
