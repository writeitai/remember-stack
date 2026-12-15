"""Unit tests for D184 managed sources-to-full layer upgrade contracts and rules."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from decimal import Decimal
import json
from uuid import uuid4

import httpx
from pydantic import SecretStr
from pydantic import ValidationError
import pytest

from rememberstack.adapters.selfhost.managed_metering import ControlPlaneMeterReceipts
from rememberstack.core.managed_tokens import ENCODER_SHA256
from rememberstack.core.managed_tokens import NORMALIZER_VERSION
from rememberstack.core.managed_tokens import TOKENIZER_VERSION
from rememberstack.core.metering import canonical_v4_receipt_bytes
from rememberstack.core.metering import v4_processing_profile_id
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedLayerUpgradeMeasurementV1
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.metering import METER_UPGRADE_MEASUREMENT_V1
from rememberstack.model.metering import parse_token_measurement
from rememberstack.model.provider_cost import SupplierTariff
from rememberstack.spine.layer_upgrade import upgrade_measurement_id
from rememberstack.spine.processing_layers import _Gap
from rememberstack.spine.processing_layers import _VersionState
from rememberstack.spine.provider_cost import _profile_allows_stage

_DISPATCH_PROFILE = "a" * 64
_DIGEST_A = "1" * 64
_DIGEST_B = "2" * 64


def _sample_upgrade(
    *,
    cost_class: str = "doc-text",
    profile_suffix: str | None = None,
    **overrides: object,
) -> ManagedLayerUpgradeMeasurementV1:
    """Build a valid D184 upgrade measurement with optional overrides."""
    tariffs = (
        SupplierTariff(
            provider="mistral_ocr",
            model="mistral-ocr-latest",
            unit="page",
            usd_per_unit=Decimal("0.004"),
        ),
    )
    pdf_profile = (
        ManagedPdfMeterProfile(
            max_source_bytes=50_000_000,
            max_pages=100,
            max_tokens_per_page=3000,
            max_ocr_response_bytes=100_000_000,
        )
        if cost_class == "doc-scan"
        else None
    )
    suffix = profile_suffix or f"{cost_class}-standard-v1"
    profile_id = v4_processing_profile_id(
        converter_version="passthrough-v1",
        layer_profile=suffix,
        pdf_token_profile=pdf_profile,
        provider_cost_tariffs=tariffs,
        provider_dispatch_profile=_DISPATCH_PROFILE,
    )
    payload: dict[str, object] = {
        "measurement_id": uuid4(),
        "upgrade_request_id": uuid4(),
        "parent_measurement_id": uuid4(),
        "parent_measurement_digest": _DIGEST_A,
        "parent_outcome_digest": _DIGEST_B,
        "ingest_attempt_id": "layer-upgrade:req:ver",
        "org_id": uuid4(),
        "project_id": uuid4(),
        "deployment_id": uuid4(),
        "opaque_lineage_id": "opaque-lin-1",
        "opaque_source_version_id": "opaque-ver-1",
        "format_family": "markdown" if cost_class == "doc-text" else "pdf",
        "cost_class": cost_class,
        "canonical_source_bytes": 4096,
        "classifier_version": "route-cost-class-d123-v1",
        "measurement_algorithm_version": "d123-canonical-tokens-v1",
        "processing_profile_id": profile_id,
        "measured_at": datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),
        "converter_version": "passthrough-v1",
        "tokenizer_version": TOKENIZER_VERSION,
        "normalizer_version": NORMALIZER_VERSION,
        "encoder_sha256": ENCODER_SHA256,
    }
    if cost_class == "doc-text":
        payload["measured_tokens"] = 1200
    else:
        payload["source_unit"] = "page"
        payload["source_quantity"] = 4
        payload["max_tokens"] = 12_000
    payload.update(overrides)
    return ManagedLayerUpgradeMeasurementV1.model_validate(payload)


def test_upgrade_measurement_validates_one_way_sources_to_full_contract() -> None:
    """Valid text and PDF upgrades parse cleanly; invalid shapes fail closed."""
    text_upgrade = _sample_upgrade(cost_class="doc-text")
    assert text_upgrade.contract_version == METER_UPGRADE_MEASUREMENT_V1
    assert text_upgrade.role == "layer_upgrade"
    assert text_upgrade.matches_conversion(final_tokens=1200, completed_pages=None)
    assert not text_upgrade.matches_conversion(final_tokens=1201, completed_pages=None)
    assert not text_upgrade.matches_conversion(final_tokens=1200, completed_pages=1)

    pdf_upgrade = _sample_upgrade(cost_class="doc-scan")
    assert pdf_upgrade.matches_conversion(final_tokens=5000, completed_pages=4)
    assert not pdf_upgrade.matches_conversion(final_tokens=5000, completed_pages=3)
    assert not pdf_upgrade.matches_conversion(final_tokens=12_001, completed_pages=4)

    same_id = uuid4()
    with pytest.raises(ValidationError, match="differ from parent"):
        _sample_upgrade(measurement_id=same_id, parent_measurement_id=same_id)

    with pytest.raises(ValidationError, match="standard profile"):
        _sample_upgrade(profile_suffix="doc-text-claims-v1")

    with pytest.raises(ValidationError, match="standard profile"):
        _sample_upgrade(profile_suffix="doc-text-sources-v1")

    with pytest.raises(ValidationError):
        _sample_upgrade(target_layers=("claims",))

    with pytest.raises(ValidationError):
        _sample_upgrade(from_layers=("claims",))


def test_parse_token_measurement_and_canonical_digest() -> None:
    """Canonical serialization and parser dispatch keep v4 and upgrade distinct."""
    upgrade = _sample_upgrade(cost_class="doc-text")
    raw = canonical_v4_receipt_bytes(receipt=upgrade)
    parsed = parse_token_measurement(raw=raw)
    assert isinstance(parsed, ManagedLayerUpgradeMeasurementV1)
    assert parsed == upgrade
    assert v4_receipt_digest(receipt=parsed) == v4_receipt_digest(receipt=upgrade)
    body = json.loads(raw)
    assert body["measured_at"].endswith("Z")
    assert body["contract_version"] == METER_UPGRADE_MEASUREMENT_V1
    assert "source_quantity" not in body

    v4 = ManagedIngestMeasurementV4(
        measurement_id=uuid4(),
        ingest_attempt_id="ingest:1",
        org_id=uuid4(),
        project_id=uuid4(),
        deployment_id=uuid4(),
        opaque_lineage_id="lin",
        opaque_source_version_id="ver",
        format_family="markdown",
        cost_class="doc-text",
        canonical_source_bytes=100,
        classifier_version="route-cost-class-d123-v1",
        measurement_algorithm_version="d123-canonical-tokens-v1",
        processing_profile_id=upgrade.processing_profile_id,
        measured_at=datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),
        converter_version="passthrough-v1",
        tokenizer_version=TOKENIZER_VERSION,
        normalizer_version=NORMALIZER_VERSION,
        encoder_sha256=ENCODER_SHA256,
        measured_tokens=42,
    )
    assert isinstance(
        parse_token_measurement(raw=canonical_v4_receipt_bytes(receipt=v4)),
        ManagedIngestMeasurementV4,
    )


def test_layer_upgrade_profile_refuses_sources_stages_and_allows_claims_facts() -> None:
    """D184 Rule 4 guard: layer_upgrade can never dispatch source-layer work."""
    profile = "d123-" + ("b" * 64) + ":doc-text-standard-v1"
    for source_stage in (
        PipelineStage.CONVERT,
        PipelineStage.STRUCTURE,
        PipelineStage.CHUNK,
        PipelineStage.EMBED_CHUNK,
    ):
        assert _profile_allows_stage(
            processing_profile_id=profile,
            stage=source_stage,
            measurement_scope="ingest",
        )
        assert not _profile_allows_stage(
            processing_profile_id=profile,
            stage=source_stage,
            measurement_scope="layer_upgrade",
        )

    for upgrade_stage in (
        PipelineStage.EXTRACT_CLAIMS,
        PipelineStage.GROUND_CLAIMS,
        PipelineStage.EMBED_CLAIM,
        PipelineStage.NORMALIZE_RELATIONS,
        PipelineStage.ADJUDICATE_OBSERVATIONS,
        PipelineStage.ADJUDICATE_SUPERSESSION,
        PipelineStage.LABEL_RELATION,
        PipelineStage.RECONCILE,
    ):
        assert _profile_allows_stage(
            processing_profile_id=profile,
            stage=upgrade_stage,
            measurement_scope="layer_upgrade",
        )


def test_version_state_settled_reserves_snapshot_order_for_pending_upgrade() -> None:
    """Pending upgrades hold their place in snapshot order; discharged living gaps do not."""
    base = _VersionState(
        version_id=uuid4(),
        version_no=1,
        deleted=False,
        sources_complete=True,
        occurrences_complete=False,
        claims_frontier=False,
        facts_frontier=False,
        claims_reconcile_status=None,
        admitted_layers=frozenset({ProcessingLayer.SOURCES}),
        pending_upgrade_layers=frozenset(),
        gaps={
            ProcessingLayer.CLAIMS: _Gap(
                lane=ProcessingLane.BACKFILL, entered=False, discharged=False
            ),
            ProcessingLayer.FACTS: _Gap(
                lane=ProcessingLane.BACKFILL, entered=False, discharged=False
            ),
        },
    )
    # Without an upgrade enrolled, a sources-only version does not block later full uploads.
    assert base.settled(layer=ProcessingLayer.CLAIMS)
    assert base.settled(layer=ProcessingLayer.FACTS)

    # With a pending/parked upgrade, the version reserves its place in snapshot order.
    pending = _VersionState(
        **{
            **{field: getattr(base, field) for field in base.__dataclass_fields__},
            "pending_upgrade_layers": frozenset(
                {ProcessingLayer.CLAIMS, ProcessingLayer.FACTS}
            ),
        }
    )
    assert not pending.settled(layer=ProcessingLayer.CLAIMS)
    assert not pending.settled(layer=ProcessingLayer.FACTS)

    # If a living edit discharges the gap, it becomes settled immediately.
    discharged = _VersionState(
        **{
            **{
                field: getattr(pending, field) for field in pending.__dataclass_fields__
            },
            "gaps": {
                ProcessingLayer.CLAIMS: _Gap(
                    lane=ProcessingLane.BACKFILL, entered=False, discharged=True
                ),
                ProcessingLayer.FACTS: _Gap(
                    lane=ProcessingLane.BACKFILL, entered=False, discharged=True
                ),
            },
        }
    )
    assert discharged.settled(layer=ProcessingLayer.CLAIMS)
    assert discharged.settled(layer=ProcessingLayer.FACTS)


def test_upgrade_measurement_id_is_deterministic_and_scoped() -> None:
    """Retries for the same (request, version) derive the exact same measurement ID."""
    req1, req2 = uuid4(), uuid4()
    ver1, ver2 = uuid4(), uuid4()
    assert upgrade_measurement_id(
        upgrade_request_id=req1, version_id=ver1
    ) == upgrade_measurement_id(upgrade_request_id=req1, version_id=ver1)
    assert upgrade_measurement_id(
        upgrade_request_id=req1, version_id=ver1
    ) != upgrade_measurement_id(upgrade_request_id=req2, version_id=ver1)
    assert upgrade_measurement_id(
        upgrade_request_id=req1, version_id=ver1
    ) != upgrade_measurement_id(upgrade_request_id=req1, version_id=ver2)


def test_http_adapter_posts_canonical_upgrade_measurement() -> None:
    """ControlPlaneMeterReceipts sends canonical upgrade bytes on the bounded admission path."""
    upgrade = _sample_upgrade(cost_class="doc-text")
    digest = v4_receipt_digest(receipt=upgrade)
    seen_bodies: list[bytes] = []

    class _AsyncCaptureTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            seen_bodies.append(request.content)
            return httpx.Response(
                200,
                json={
                    "decision": "approved",
                    "processing_hold_id": str(uuid4()),
                    "storage_growth_hold_id": str(uuid4()),
                    "dispatch_authorization": {
                        "quote_id": str(uuid4()),
                        "quote_digest": "c" * 64,
                        "measurement_digest": digest,
                        "dispatch_expires_at": (
                            datetime.now(timezone.utc) + timedelta(hours=1)
                        ).isoformat(),
                    },
                },
            )

    client = ControlPlaneMeterReceipts(
        base_url="https://meter.example/v1/meter",
        token=SecretStr("umc_mi_test"),
        transport=_AsyncCaptureTransport(),  # type: ignore[arg-type]
    )
    decision = client.admit_measurement(measurement=upgrade)
    assert decision.decision == "approved"
    assert decision.dispatch_authorization is not None
    assert decision.dispatch_authorization.measurement_digest == digest
    assert seen_bodies == [canonical_v4_receipt_bytes(receipt=upgrade)]


def test_http_adapter_treats_upgrade_early_terminal_reasons_as_awaiting_custody() -> (
    None
):
    """Early upgrade cancellation before measurement custody stays retryable on 409."""
    from rememberstack.model.metering import MeterReceiptAwaitingCustody

    for reason in ("source_archived", "gap_discharged", "upgrade_cancelled"):
        outcome = ManagedDocumentVersionOutcomeV4(
            measurement_id=uuid4(),
            measurement_digest=_DIGEST_A,
            document_version_id=None,
            outcome="failed",
            completed_at=datetime.now(timezone.utc),
            reason_code=reason,
            profile_complete=False,
        )
        client = ControlPlaneMeterReceipts(
            base_url="https://meter.example/v1/meter",
            token=SecretStr("umc_mi_test"),
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    409, json={"detail": {"code": "measurement_unavailable"}}
                )
            ),
        )
        with pytest.raises(MeterReceiptAwaitingCustody):
            client.acknowledge_outcome(outcome=outcome)
