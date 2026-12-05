"""Transport contract tests for the content-free meter receipt adapter."""

from datetime import datetime
from datetime import UTC
import hashlib
import json
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import SecretStr
from pydantic import ValidationError
import pytest

from rememberstack.adapters.selfhost.managed_metering import ControlPlaneMeterReceipts
from rememberstack.model import ManagedDocumentVersionOutcome
from rememberstack.model import ManagedIngestMeasurement
from rememberstack.model import MeterAdmissionResult
from rememberstack.model import MeterReceiptConflict
from rememberstack.model import MeterReceiptUnauthorized
from rememberstack.model import MeterReceiptUnavailable
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import MeterReceiptAwaitingCustody
from rememberstack.model.metering import ProviderCostAttestation

_ORG = UUID("10000000-0000-0000-0000-000000000001")
_PROJECT = UUID("20000000-0000-0000-0000-000000000001")
_DEPLOYMENT = UUID("30000000-0000-0000-0000-000000000001")
_MEASUREMENT = UUID("40000000-0000-0000-0000-000000000001")


def _measurement() -> ManagedIngestMeasurement:
    """Build one canonical page receipt without any source metadata."""
    return ManagedIngestMeasurement(
        measurement_id=_MEASUREMENT,
        ingest_attempt_id="ing_1",
        org_id=_ORG,
        project_id=_PROJECT,
        deployment_id=_DEPLOYMENT,
        opaque_lineage_id="lineage-1",
        opaque_source_version_id="source-version-1",
        format_family="pdf",
        cost_class="doc-scan",
        native_quantity=12,
        unit="page",
        canonical_source_bytes=1400,
        classifier_version="route-cost-class-v1",
        measurement_algorithm_version="pdf-page-tree-v1",
        processing_profile_id="doc-scan-standard-v1",
        measured_at=datetime(2026, 9, 1, tzinfo=UTC),
    )


def test_v4_uses_authenticated_canonical_bytes_for_both_receipts() -> None:
    fixture_path = (
        Path(__file__).resolve().parents[3] / "docs/development/d123-meter-vectors.json"
    )
    fixture = json.loads(fixture_path.read_bytes())
    measurement = fixture["measurements"]["pdf"]
    terminal = fixture["outcomes"]["pdf_dense"]
    vectors = {"measurements": measurement, "outcomes": terminal}
    received = []

    def handle(request: httpx.Request) -> httpx.Response:
        resource = request.url.path.rsplit("/", 1)[-1]
        received.append(resource)
        assert request.headers["Authorization"] == "Bearer umc_mi_fixture"
        assert request.headers["Content-Type"] == "application/json"
        assert (
            hashlib.sha256(request.content).hexdigest() == vectors[resource]["sha256"]
        )
        assert json.loads(request.content) == vectors[resource]["body"]
        if resource == "outcomes":
            assert "X-Remember-Meter-Pending-Quote" not in request.headers
            return httpx.Response(200, json={"acknowledged": True})
        assert request.headers["X-Remember-Meter-Pending-Quote"] == "1"
        return httpx.Response(
            200,
            json={
                "decision": "parked",
                "reason_code": "quote_acceptance_required",
                "pending_processing_quote": {
                    "quote_id": str(_MEASUREMENT),
                    "quote_digest": "a" * 64,
                    "measurement_digest": measurement["sha256"],
                    "quote_sequence": 1,
                    "expires_at": "2026-12-05T00:00:00Z",
                },
            },
        )

    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.example.test/v1/meter",
        token=SecretStr("umc_mi_fixture"),
        transport=httpx.MockTransport(handle),
    )
    decision = adapter.admit_measurement(
        measurement=ManagedIngestMeasurementV4.model_validate(measurement["body"])
    )
    assert decision.pending_processing_quote is not None
    assert decision.pending_processing_quote.measurement_digest == measurement["sha256"]
    assert decision.dispatch_authorization is None
    adapter.acknowledge_outcome(
        outcome=ManagedDocumentVersionOutcomeV4.model_validate(terminal["body"])
    )
    assert received == ["measurements", "outcomes"]


def test_adapter_sends_only_content_free_receipt_and_reads_both_holds() -> None:
    """The adapter neither invents operands nor accepts a one-hold approval."""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert "X-Remember-Meter-Pending-Quote" not in request.headers
        seen["authorization"] = request.headers["Authorization"]
        seen["body"] = request.read().decode()
        return httpx.Response(
            200,
            json={
                "decision": "approved",
                "processing_hold_id": "50000000-0000-0000-0000-000000000001",
                "storage_growth_hold_id": "60000000-0000-0000-0000-000000000001",
            },
        )

    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.invalid/v1/meter",
        token=SecretStr("umc_mi_secret"),
        transport=httpx.MockTransport(handler),
    )
    decision = adapter.admit_measurement(measurement=_measurement())
    assert decision.decision == "approved"
    assert seen["authorization"] == "Bearer umc_mi_secret"
    body = str(seen["body"])
    assert '"cost_class":"doc-scan"' in body and '"native_quantity":12' in body
    for forbidden in ("filename", "content_hash", "source_uri", "hello"):
        assert forbidden not in body


def test_adapter_replays_terminal_outcome_until_explicit_ack() -> None:
    """A syntactically successful response without ACK remains retryable."""
    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.invalid/v1/meter",
        token=SecretStr("umc_mi_secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"acknowledged": False})
        ),
    )
    with pytest.raises(MeterReceiptUnavailable):
        adapter.acknowledge_outcome(
            outcome=ManagedDocumentVersionOutcome(
                measurement_id=_MEASUREMENT,
                outcome="failed",
                completed_at=datetime(2026, 9, 1, tzinfo=UTC),
                reason_code="pipeline_terminal_failure",
                profile_complete=False,
            )
        )


def test_changed_identity_conflict_is_not_treated_as_transient_approval() -> None:
    """A CP 409 never releases pipeline work."""
    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.invalid/v1/meter",
        token=SecretStr("umc_mi_secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(409, json={"detail": "receipt_conflict"})
        ),
    )
    with pytest.raises(MeterReceiptConflict):
        adapter.admit_measurement(measurement=_measurement())


def test_legacy_receiver_defers_custody_of_an_unseen_forgotten_source() -> None:
    """Keep the original outcome bytes until a compatible receiver accepts custody."""
    replies = iter(
        (
            httpx.Response(409, json={"detail": {"code": "measurement_unavailable"}}),
            httpx.Response(200, json={"acknowledged": True}),
        )
    )
    bodies: list[bytes] = []

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(request.read())
        return next(replies)

    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.invalid/v1/meter",
        token=SecretStr("umc_mi_secret"),
        transport=httpx.MockTransport(handle),
    )
    forgotten = ManagedDocumentVersionOutcomeV4(
        measurement_id=_MEASUREMENT,
        measurement_digest="a" * 64,
        outcome="failed",
        completed_at=datetime(2026, 9, 1, tzinfo=UTC),
        reason_code="source_forgotten",
        profile_complete=False,
    )
    with pytest.raises(MeterReceiptAwaitingCustody):
        adapter.acknowledge_outcome(outcome=forgotten)
    adapter.acknowledge_outcome(outcome=forgotten)
    assert bodies[0] == bodies[1]


def test_rejected_credential_is_distinct_from_payload_conflict() -> None:
    """401/403 can recover after fleet rotation and remain retryable auth errors."""
    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.invalid/v1/meter",
        token=SecretStr("umc_mi_secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(401, json={"detail": "unauthorized"})
        ),
    )
    with pytest.raises(MeterReceiptUnauthorized):
        adapter.admit_measurement(measurement=_measurement())


def test_generic_bad_request_remains_retryable_transport_failure() -> None:
    """A proxy/WAF 400 is not durable evidence of a canonical receipt conflict."""
    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.invalid/v1/meter",
        token=SecretStr("umc_mi_secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(400, json={"detail": "bad request"})
        ),
    )
    with pytest.raises(MeterReceiptUnavailable):
        adapter.admit_measurement(measurement=_measurement())


def test_non_approved_decisions_cannot_smuggle_hold_ids() -> None:
    """A malformed parked response cannot crash the SQL acceptance write."""
    with pytest.raises(ValidationError):
        MeterAdmissionResult(
            decision="parked",
            processing_hold_id=UUID("50000000-0000-0000-0000-000000000001"),
            storage_growth_hold_id=UUID("60000000-0000-0000-0000-000000000001"),
        )


def test_a_receipt_unit_must_be_its_cost_class_unit() -> None:
    """Page evidence cannot be labelled as cheaper characters, or vice versa."""
    with pytest.raises(ValidationError, match="unit does not match"):
        _measurement().model_copy(
            update={"unit": "normalized_character"}
        ).model_validate(_measurement().model_dump() | {"unit": "normalized_character"})
    with pytest.raises(ValidationError, match="must be positive"):
        ManagedIngestMeasurement.model_validate(
            _measurement().model_dump() | {"native_quantity": 0}
        )


def test_provider_cost_posts_canonical_bytes_with_the_deployment_bearer() -> None:
    evidence = ProviderCostAttestation(
        org_id=_ORG,
        project_id=_PROJECT,
        deployment_id=_DEPLOYMENT,
        measurement_id=_MEASUREMENT,
        measurement_digest="a" * 64,
        ingest_attempt_id="ing_1",
        quote_id=UUID("50000000-0000-0000-0000-000000000001"),
        quote_digest="b" * 64,
        document_version_id="version-1",
        outcome_digest="c" * 64,
        call_count=1,
        provider_cost_usd="0.000000123456789012",
        supplier_tariff_digests=("d" * 64,),
        ledger_digest="e" * 64,
    )
    requests: list[bytes] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/meter/processed-input/cost-attestations"
        assert request.headers["Authorization"] == "Bearer umc_mi_fixture"
        requests.append(request.content)
        if len(requests) == 1:
            return httpx.Response(
                503, json={"detail": {"code": "provider_cost_outcome_unavailable"}}
            )
        return httpx.Response(200, json={"acknowledged": True})

    adapter = ControlPlaneMeterReceipts(
        base_url="https://meter.example.test/v1/meter",
        token=SecretStr("umc_mi_fixture"),
        transport=httpx.MockTransport(handle),
    )
    with pytest.raises(MeterReceiptUnavailable):
        adapter.acknowledge_provider_cost(evidence=evidence)
    adapter.acknowledge_provider_cost(evidence=evidence)
    assert (
        requests
        == [
            json.dumps(
                evidence.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
        ]
        * 2
    )
