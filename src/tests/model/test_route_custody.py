"""D170: verified reads and provider-call custody across a by-URL route."""

from __future__ import annotations

from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import httpx
from pydantic import ValidationError
import pytest

from rememberstack.adapters.converters.mistral_ocr import MistralOcrProviderError
from rememberstack.adapters.converters.pdf import PdfConverter
from rememberstack.model import ConversionError
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.provider_cost import bind_provider_dispatch
from rememberstack.model.provider_cost import issue_provider_call
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from rememberstack.model.provider_cost import ProviderDispatchDenied
from rememberstack.model.route_custody import capture_provider_calls
from rememberstack.model.route_custody import issue_route_custody
from rememberstack.model.route_custody import ProviderCallEvidence
from rememberstack.model.route_custody import ProviderCallGrant
from rememberstack.model.route_custody import ProviderCallSpec
from rememberstack.model.route_custody import RouteProviderCustody
from rememberstack.model.route_custody import VerifiedPageCount
from rememberstack.model.route_custody import VerifiedRead
from tests.adapters.test_document_family_converters import _pdf
from tests.adapters.test_mistral_ocr import _converter as _ocr_converter

_VECTORS = (
    Path(__file__).resolve().parents[3]
    / "docs/development/d170-route-custody-vectors.json"
)
_CALL_ID = UUID("7c0c6f1e-5d4b-4c3a-9a8b-1e2f3a4b5c6d")
_CORRELATION = "6f1d3c2a-9b7e-4c1d-8a2f-0e5b7c9d1a34"
_PROFILE = ManagedPdfMeterProfile(
    max_source_bytes=100_000,
    max_pages=3,
    max_tokens_per_page=32,
    max_ocr_response_bytes=1_000_000,
)
_GRANT = ProviderCallGrant(
    call_id=_CALL_ID, provider="mistral_ocr", model="mistral-ocr-latest", unit="page"
)


def _vectors() -> dict[str, Any]:
    return json.loads(_VECTORS.read_bytes())


def _answer(*, status: int = 200, markdown: str = "Invoice 2026-114") -> httpx.Response:
    """The probed Mistral OCR shape: correlation and Kong ids, no body id."""
    return httpx.Response(
        status,
        headers={
            "mistral-correlation-id": _CORRELATION,
            "x-kong-request-id": "1c2b3a49-8d7e-4f6a-9b0c-1d2e3f4a5b6c",
        },
        json={
            "document_annotation": None,
            "model": "mistral-ocr-latest",
            "pages": [{"index": 0, "markdown": markdown}],
            "usage_info": {"pages_processed": 1},
        },
    )


def _route(handler: Any) -> tuple[PdfConverter, list[httpx.Request]]:
    """The engine's managed PDF route over a mock OCR endpoint."""
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    return (
        PdfConverter(
            ocr=_ocr_converter(
                httpx.MockTransport(handle), managed_pdf_profile=_PROFILE
            )
        ),
        sent,
    )


def test_managed_pdf_route_declares_its_one_ocr_request() -> None:
    route, _ = _route(lambda _: _answer())
    assert route.provider_calls(mime="application/pdf") == (
        ProviderCallSpec(
            provider="mistral_ocr", model="mistral-ocr-latest", unit="page"
        ),
    )
    with pytest.raises(ValueError, match="one bounded request"):
        PdfConverter(ocr=_ocr_converter()).provider_calls(mime="application/pdf")


@pytest.mark.parametrize("markdown", ["Invoice 2026-114", ""], ids=["text", "blank"])
def test_one_pre_issued_ocr_slot_is_resolved_from_the_answer(markdown: str) -> None:
    route, sent = _route(lambda _: _answer(markdown=markdown))
    with capture_provider_calls(grants=(_GRANT,)) as capture:
        route.convert(content=_pdf(pages=[markdown or None]), mime="application/pdf")
    assert capture is not None
    assert len(sent) == 1
    (evidence,) = capture.evidence()
    assert evidence.model_dump(mode="json") == _vectors()["evidence"]["ocr_page"]


def test_an_unslotted_request_is_refused_before_it_is_sent() -> None:
    route, sent = _route(lambda _: _answer())
    with (
        capture_provider_calls(grants=()) as capture,
        pytest.raises(ProviderDispatchDenied, match="no pre-issued slot"),
    ):
        route.convert(content=_pdf(pages=["text"]), mime="application/pdf")
    assert sent == []
    assert capture is not None
    assert capture.evidence() == ()


def test_a_grant_is_used_once_and_only_for_its_own_binding() -> None:
    with capture_provider_calls(grants=(_GRANT,)):
        with pytest.raises(ProviderDispatchDenied):
            issue_provider_call(provider="mistral_ocr", model="other", unit="page")
        assert issue_provider_call(
            provider="mistral_ocr", model="mistral-ocr-latest", unit="page"
        )
        with pytest.raises(ProviderDispatchDenied):
            issue_provider_call(
                provider="mistral_ocr", model="mistral-ocr-latest", unit="page"
            )


def test_a_lost_response_returns_no_evidence_for_its_slot() -> None:
    def lost(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("lost", request=request)

    route, sent = _route(lost)
    with (
        capture_provider_calls(grants=(_GRANT,)) as capture,
        pytest.raises(MistralOcrProviderError, match="transport failure"),
    ):
        route.convert(content=_pdf(pages=["text"]), mime="application/pdf")
    assert len(sent) == 1
    assert capture is not None
    assert capture.evidence() == ()


def test_a_billed_error_keeps_its_cost_evidence() -> None:
    route, _ = _route(lambda _: _answer(status=422))
    with (
        capture_provider_calls(grants=(_GRANT,)) as capture,
        pytest.raises(ConversionError, match="HTTP 422"),
    ):
        route.convert(content=_pdf(pages=["text"]), mime="application/pdf")
    assert capture is not None
    (evidence,) = capture.evidence()
    assert evidence.model_dump(mode="json") == _vectors()["evidence"]["ocr_page"]


def test_a_route_that_never_sends_reports_its_grant_unused() -> None:
    route, sent = _route(lambda _: _answer())
    with (
        capture_provider_calls(grants=(_GRANT,)) as capture,
        pytest.raises(ConversionError, match="d123_ocr_source_exceeds_request_profile"),
    ):
        route.convert(content=_pdf(pages=["a", "b", "c", "d"]), mime="application/pdf")
    assert sent == []
    assert capture is not None
    (evidence,) = capture.evidence()
    assert evidence.model_dump(mode="json") == _vectors()["evidence"]["unused"]


def test_a_closed_capture_refuses_every_later_request() -> None:
    with capture_provider_calls(grants=(_GRANT,)) as capture:
        assert capture is not None
    with pytest.raises(ProviderDispatchDenied, match="closed"):
        capture.issue(provider="mistral_ocr", model="mistral-ocr-latest", unit="page")
    with capture_provider_calls(grants=(_GRANT,)) as reading:
        assert reading is not None
        (unused,) = reading.evidence()
        assert unused.disposition == "unused"
        with pytest.raises(ProviderDispatchDenied, match="closed"):
            issue_provider_call(
                provider="mistral_ocr", model="mistral-ocr-latest", unit="page"
            )


def test_without_custody_no_scope_is_bound() -> None:
    outer = Mock()
    with bind_provider_dispatch(scope=outer), capture_provider_calls(grants=None) as c:
        assert c is None
        assert (
            issue_provider_call(provider="mistral_ocr", model="m", unit="page") is None
        )
    outer.issue.assert_not_called()


def test_wire_vectors_round_trip() -> None:
    vectors = _vectors()
    assert ProviderCallGrant.model_validate(vectors["grant"]) == _GRANT
    assert _GRANT.model_dump(mode="json") == vectors["grant"]
    for wire in vectors["evidence"].values():
        assert ProviderCallEvidence.model_validate(wire).model_dump(mode="json") == wire
    content = _pdf(pages=["text"])
    read = VerifiedRead.of_bytes(content)
    assert read.sha256 == hashlib.sha256(content).hexdigest()
    count = VerifiedPageCount.model_validate(vectors["page_count"])
    assert count.model_dump(mode="json") == vectors["page_count"]


@pytest.mark.parametrize(
    "wire",
    [
        {"call_id": str(_CALL_ID), "disposition": "cost", "cost_usd": "0"},
        {"call_id": str(_CALL_ID), "disposition": "cost", "native_id": "a"},
        {
            "call_id": str(_CALL_ID),
            "disposition": "cost",
            "native_id": " ",
            "cost_usd": "0",
        },
        {"call_id": str(_CALL_ID), "disposition": "unused", "native_id": "a"},
        {"call_id": str(_CALL_ID), "disposition": "unbilled", "billable_units": 1},
        {
            "call_id": str(_CALL_ID),
            "disposition": "cost",
            "native_id": "a",
            "cost_usd": "-1",
        },
    ],
)
def test_malformed_evidence_is_refused(wire: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ProviderCallEvidence.model_validate(wire)


def test_verified_read_refuses_another_object(tmp_path: Path) -> None:
    content = b"%PDF-1.7 recorded bytes"
    path = tmp_path / "input"
    path.write_bytes(content)
    read = VerifiedRead.of_file(path)
    assert read == VerifiedRead.of_bytes(content)
    read.require(byte_size=len(content), sha256=hashlib.sha256(content).hexdigest())
    for size, digest in (
        (len(content) + 1, hashlib.sha256(content).hexdigest()),
        (len(content), "0" * 64),
        (None, hashlib.sha256(content).hexdigest()),
    ):
        with pytest.raises(ConversionError, match="d123_canonical_source_changed"):
            read.require(byte_size=size, sha256=digest)


def test_worker_custody_resolves_every_slot_then_refuses_a_stranger() -> None:
    priced, unused = Mock(), Mock()
    other = ProviderCallGrant(
        call_id=UUID(int=2), provider="mistral_ocr", model="m", unit="page"
    )
    custody = RouteProviderCustody(calls=((_GRANT, priced), (other, unused)))
    vectors = _vectors()["evidence"]
    with pytest.raises(ProviderCostEvidenceRejected, match="names no slot"):
        custody.report(
            evidence=(
                ProviderCallEvidence.model_validate(
                    {**vectors["unused"], "call_id": str(UUID(int=3))}
                ),
                ProviderCallEvidence.model_validate(vectors["ocr_page"]),
                ProviderCallEvidence(call_id=other.call_id, disposition="unused"),
            )
        )
    priced.record.assert_called_once_with(
        native_id=_CORRELATION,
        cost_usd=Decimal(0),
        billable_units=1,
        serving_model="mistral-ocr-latest",
    )
    unused.unbilled.assert_called_once_with()
    assert custody.reported_unused()
    spent = RouteProviderCustody(calls=((_GRANT, Mock()),))
    spent.report(evidence=(ProviderCallEvidence.model_validate(vectors["ocr_page"]),))
    assert not spent.reported_unused()


def test_worker_issues_one_slot_per_declared_request() -> None:
    assert issue_route_custody(specs=(_GRANT,)) is None
    slots = [Mock(), None]
    scope = Mock()
    scope.issue.side_effect = slots
    with bind_provider_dispatch(scope=scope):
        custody = issue_route_custody(specs=(_GRANT,))
        assert custody is not None
        (grant,) = custody.grants
        assert (grant.provider, grant.model, grant.unit) == (
            "mistral_ocr",
            "mistral-ocr-latest",
            "page",
        )
        first = Mock()
        scope.issue.side_effect = [first, None]
        with pytest.raises(ProviderDispatchDenied, match="no durable slot"):
            issue_route_custody(specs=(_GRANT, _GRANT))
    first.unbilled.assert_called_once_with()
