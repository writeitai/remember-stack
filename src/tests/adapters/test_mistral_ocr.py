"""The Mistral OCR route: normalization fidelity and typed failure proofs.

The fixture mirrors the live `/v1/ocr` response shape (word-level confidence,
layout blocks with pixel bboxes, embedded images, headers/footers, page
dimensions) captured against `mistral-ocr-latest` on 2026-08-28.
"""

import base64
from decimal import Decimal
import json
from pathlib import Path
import random
import string
from typing import Any
from typing import cast
from unittest.mock import Mock

import httpx
import pytest

from rememberstack.adapters.converters import build_conversion_routes
from rememberstack.adapters.converters.mistral_ocr import MistralOcrConverter
from rememberstack.adapters.converters.mistral_ocr import MistralOcrProviderError
from rememberstack.adapters.converters.mistral_ocr import MistralOcrSettings
from rememberstack.adapters.converters.mistral_ocr import ocr_native_id
from rememberstack.core import blockize
from rememberstack.core.extraction_eligibility import block_eligibility
from rememberstack.core.extraction_eligibility import INELIGIBLE_DERIVATION_KINDS
from rememberstack.model import ConversionError
from rememberstack.model import ConversionResult
from rememberstack.model import ConverterLaneError
from rememberstack.model import ProviderCallError
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from tests.adapters.test_document_family_converters import _pdf

_PNG_BYTES = b"\x89PNG-fake-payload"

_RAW_RESPONSE: dict[str, object] = {
    "model": "mistral-ocr-2508",
    "usage_info": {"pages_processed": 2, "doc_size_bytes": 1234},
    "document_annotation": None,
    "pages": [
        {
            "index": 0,
            "markdown": "# Title\n\nBody paragraph one.\n\n![img-0.png](img-0.png)",
            "header": "Running head",
            "footer": "Page 1 of 2",
            "dimensions": {"dpi": 87, "height": 1000, "width": 800},
            "confidence_scores": {
                "average_page_confidence_score": 0.98,
                "minimum_page_confidence_score": 0.91,
                "word_confidence_scores": [
                    {"text": "Title", "confidence": 0.99, "start_index": 2}
                ],
            },
            "blocks": [
                {
                    "type": "title",
                    "content": "# Title",
                    "top_left_x": 100,
                    "top_left_y": 50,
                    "bottom_right_x": 700,
                    "bottom_right_y": 90,
                    "confidence_scores": None,
                },
                {
                    "type": "text",
                    "content": "not present in the markdown",
                    "top_left_x": 0,
                    "top_left_y": 0,
                    "bottom_right_x": 10,
                    "bottom_right_y": 10,
                    "confidence_scores": None,
                },
            ],
            "images": [
                {
                    "id": "img-0.png",
                    "top_left_x": 200,
                    "top_left_y": 400,
                    "bottom_right_x": 600,
                    "bottom_right_y": 800,
                    "image_base64": base64.b64encode(_PNG_BYTES).decode(),
                    "image_annotation": "A bar chart",
                }
            ],
            "tables": [],
            "hyperlinks": ["https://example.org"],
        },
        {
            "index": 1,
            "markdown": "Second page text.",
            "header": None,
            "footer": None,
            "dimensions": {"dpi": 87, "height": 1000, "width": 800},
            "confidence_scores": {"average_page_confidence_score": 0.95},
            "blocks": [],
            "images": [],
            "tables": [],
            "hyperlinks": [],
        },
    ],
}


def _converter(
    handler: httpx.MockTransport | None = None,
    *,
    managed_pdf_profile: ManagedPdfMeterProfile | None = None,
    **overrides: object,
) -> MistralOcrConverter:
    """One converter over a mock transport — no network, no env key."""
    settings = MistralOcrSettings(api_key="test-key", **overrides)  # type: ignore[arg-type]
    converter = MistralOcrConverter(
        settings=settings, managed_pdf_profile=managed_pdf_profile
    )
    if handler is not None:
        converter._client = httpx.Client(  # noqa: SLF001 - test seam
            base_url=settings.base_url, transport=handler
        )
    return converter


def _ok_transport() -> httpx.MockTransport:
    """Serve the canned raw response for any /v1/ocr POST."""

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/ocr"
        body = json.loads(request.content)
        assert body["confidence_scores_granularity"] == "word"
        assert body["extract_header"] is True
        assert body["document"]["type"] == "document_url"
        return httpx.Response(200, json=_RAW_RESPONSE)

    return httpx.MockTransport(handle)


def _convert() -> ConversionResult:
    return _converter(_ok_transport()).convert(
        content=b"%PDF-fake", mime="application/pdf"
    )


def test_document_md_orders_header_body_footer_per_page() -> None:
    """Headers and footers exist as testimony, in reading order, per page."""
    result = _convert()
    assert result.document_md.startswith("Running head\n\n# Title")
    assert "Page 1 of 2" in result.document_md
    assert result.document_md.rstrip().endswith("Second page text.")


def test_labeling_is_total_and_carries_page_confidence() -> None:
    """Every character is labeled; ranges disclose the page-average score."""
    result = _convert()
    ranges = result.manifest.derivation_ranges
    assert ranges[0].start == 0
    assert ranges[-1].end == len(result.document_md)
    assert all(
        following.start == labeled.end
        for labeled, following in zip(ranges, ranges[1:], strict=False)
    )
    kinds = [labeled.derivation_kind for labeled in ranges]
    assert kinds == ["page_header", "ocr", "page_footer", "ocr"]
    assert [labeled.confidence for labeled in ranges] == [0.98, 0.98, 0.98, 0.95]


def test_layout_blocks_become_region_grain_source_map_entries() -> None:
    """Anchored blocks map to typed regions with normalized bboxes."""
    result = _convert()
    assert result.source_map is not None
    titled = [entry for entry in result.source_map if entry.region_kind == "title"]
    (entry,) = titled
    (locator,) = entry.locators
    assert locator.kind == "page"
    assert locator.page == 1
    assert locator.precision == "region"
    assert locator.bbox is not None
    assert locator.bbox.x == 100 / 800
    assert locator.bbox.h == (90 - 50) / 1000
    assert result.document_md[entry.start : entry.end] == "# Title"


def test_unanchored_block_is_a_disclosed_gap_not_a_silent_drop() -> None:
    """A block the markdown cannot anchor becomes a warning and coverage gap."""
    result = _convert()
    assert any("could not be anchored" in warning for warning in result.warnings)
    assert result.manifest.coverage.complete is False
    assert result.manifest.coverage.gaps == result.warnings


def test_embedded_images_become_located_captioned_assets() -> None:
    """Image bytes leave the response and land as first-class located assets."""
    result = _convert()
    images = [
        asset for asset in result.derived_assets if asset.kind == "embedded_image"
    ]
    (asset,) = images
    assert asset.name == "pages/p0001/img-0.png"
    assert asset.media_type == "image/png"
    assert asset.content == _PNG_BYTES
    assert asset.description == "A bar chart"
    (locator,) = asset.locators
    assert locator.kind == "page"
    assert locator.bbox is not None


def test_interchange_asset_keeps_the_response_without_image_payloads() -> None:
    """The raw response survives as interchange, image bytes stripped."""
    result = _convert()
    interchange = [
        asset for asset in result.derived_assets if asset.kind == "provider_response"
    ]
    (asset,) = interchange
    decoded = json.loads(asset.content)
    assert decoded["model"] == "mistral-ocr-2508"
    page = decoded["pages"][0]
    assert "image_base64" not in page["images"][0]
    assert page["confidence_scores"]["word_confidence_scores"]


def test_manifest_records_provider_execution_and_page_geometry() -> None:
    """The self-account names the provider model and per-page raster geometry."""
    result = _convert()
    (component,) = result.manifest.components
    assert component.name == "mistral-ocr"
    assert component.version == "mistral-ocr-2508"
    assert component.execution == "provider:mistral"
    assert [dims.page for dims in result.manifest.page_dimensions] == [1, 2]
    assert result.manifest.page_dimensions[0].width == 800


def test_oversized_document_fails_deterministically_before_any_call() -> None:
    """The configured byte ceiling is a typed input failure, not a retry loop."""
    converter = _converter(max_document_bytes=4)
    with pytest.raises(ConversionError):
        converter.convert(content=b"12345", mime="application/pdf")


def test_4xx_is_a_conversion_error_and_5xx_stays_retryable() -> None:
    """Input faults dead-letter; provider faults propagate for retry."""

    def rejecting(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "bad document"})

    with pytest.raises(ConversionError):
        _converter(httpx.MockTransport(rejecting)).convert(
            content=b"x", mime="application/pdf"
        )

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    with pytest.raises(MistralOcrProviderError):
        _converter(httpx.MockTransport(failing)).convert(
            content=b"x", mime="application/pdf"
        )


def test_a_200_without_usable_pages_is_a_provider_failure() -> None:
    """An empty or malformed page set must never become a ready empty document."""

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["document"]["type"] == "image_url"
        return httpx.Response(200, json={"model": "m", "pages": []})

    with pytest.raises(MistralOcrProviderError, match="no usable pages"):
        _converter(httpx.MockTransport(handle)).convert(
            content=b"png-bytes", mime="image/png"
        )


def test_registry_builds_the_route_only_with_a_configured_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing PDF OCR key parks the PDF instead of composing text fallback."""
    monkeypatch.delenv("REMEMBERSTACK_MISTRAL_OCR_API_KEY", raising=False)
    assert "application/pdf" not in build_conversion_routes(
        route_names={"application/pdf": "mistral_ocr"}
    )

    monkeypatch.setenv("REMEMBERSTACK_MISTRAL_OCR_API_KEY", "test-key")
    routes = build_conversion_routes(
        route_names={"application/pdf": "mistral_ocr", "image/png": "mistral_ocr"}
    )
    assert routes["application/pdf"].name == "pdf"
    assert routes["application/pdf"] is not routes["image/png"]


def test_pdf_metering_uses_source_pages_and_empty_page_has_status() -> None:
    """Provider diagnostics cannot reduce the accepted source-page quantity."""
    raw = json.loads(json.dumps(_RAW_RESPONSE))
    raw["usage_info"]["pages_processed"] = 1
    raw["pages"][0]["blocks"] = []
    raw["pages"][1]["markdown"] = ""

    def handle(request: httpx.Request) -> httpx.Response:
        """Return one successful but empty OCR page."""
        return httpx.Response(200, json=raw)

    result = _converter(httpx.MockTransport(handle)).convert(
        content=_pdf(pages=["Digital", None]), mime="application/pdf"
    )
    assert result.usage_events[0].usage.cost_usd == Decimal("0.002")
    assert "[No visible text found by OCR]" in result.document_md
    assert result.manifest.coverage.complete
    status = [
        labeled
        for labeled in result.manifest.derivation_ranges
        if labeled.derivation_kind == "pdf_page_status"
    ]
    assert len(status) == 1
    assert status[0].evidence_mode == "computed"
    assert "pdf_page_status" in INELIGIBLE_DERIVATION_KINDS
    eligible = block_eligibility(
        blocks=blockize(document_md=result.document_md),
        ranges=result.manifest.derivation_ranges,
    )
    assert not eligible[-1]
    assert result.source_map is not None
    assert {
        entry.locators[0].page
        for entry in result.source_map
        if entry.locators[0].kind == "page"
    } == {1, 2}  # pyright: ignore[reportAttributeAccessIssue]


def test_managed_pdf_response_cap_preserves_landed_provider_cost() -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx.Response(200, content=b" " * 513)

    converter = _converter(
        httpx.MockTransport(handle),
        managed_pdf_profile=ManagedPdfMeterProfile(
            max_source_bytes=100_000,
            max_pages=2,
            max_tokens_per_page=32,
            max_ocr_response_bytes=512,
        ),
    )
    with pytest.raises(
        ConverterLaneError, match="d123_ocr_response_byte_limit"
    ) as failure:
        converter.convert(
            content=_pdf(pages=["text layer", None]), mime="application/pdf"
        )
    assert len(calls) == 1
    assert not failure.value.retryable
    assert failure.value.usage_events[0].usage.cost_usd == Decimal("0.002")


@pytest.mark.parametrize("evidence", ["valid", "oversize", "wrong-tariff"])
def test_managed_pdf_error_preserves_exact_usage_within_the_response_cap(
    monkeypatch: pytest.MonkeyPatch, evidence: str
) -> None:
    call = Mock()
    rejected = ProviderCostEvidenceRejected("wrong serving model")
    if evidence == "wrong-tariff":
        call.record.side_effect = rejected
    monkeypatch.setattr(
        "rememberstack.adapters.converters.mistral_ocr.issue_provider_call",
        Mock(return_value=call),
    )
    body = {
        "model": "mistral-ocr-2508",
        "usage_info": {"pages_processed": 1},
        "message": "source text" * (513 if evidence == "oversize" else 1),
    }
    converter = _converter(
        httpx.MockTransport(
            lambda _: httpx.Response(
                503, json=body, headers={"mistral-correlation-id": "ocr-1"}
            )
        ),
        managed_pdf_profile=ManagedPdfMeterProfile(
            max_source_bytes=100_000,
            max_pages=2,
            max_tokens_per_page=32,
            max_ocr_response_bytes=512,
        ),
    )
    with pytest.raises(MistralOcrProviderError, match="503") as failure:
        converter.convert(
            content=_pdf(pages=["text layer", None]), mime="application/pdf"
        )
    assert "source text" not in str(failure.value)
    assert failure.value.__cause__ is (rejected if evidence == "wrong-tariff" else None)
    if evidence == "oversize":
        call.record.assert_not_called()
    else:
        call.record.assert_called_once_with(
            native_id="ocr-1",
            cost_usd=Decimal(0),
            billable_units=1,
            serving_model="mistral-ocr-2508",
        )


_CORRELATION = "6f1d3c2a-9b7e-4c1d-8a2f-0e5b7c9d1a34"
_KONG = "1c2b3a49-8d7e-4f6a-9b0c-1d2e3f4a5b6c"


def _real_ocr_answer(*, markdown: str) -> httpx.Response:
    """The response shape of the 2026-12-05 probe: no body id, no x-request-id."""
    return httpx.Response(
        200,
        headers={"mistral-correlation-id": _CORRELATION, "x-kong-request-id": _KONG},
        json={
            "document_annotation": None,
            "model": "mistral-ocr-latest",
            "pages": [{"index": 0, "markdown": markdown}],
            "usage_info": {"pages_processed": 1},
        },
    )


@pytest.mark.parametrize("markdown", ["Invoice 2026-114", ""], ids=["text", "blank"])
def test_real_ocr_answers_resolve_their_slot_by_correlation_id(
    monkeypatch: pytest.MonkeyPatch, markdown: str
) -> None:
    """Both probed one-page answers bill one page under the correlation id."""
    call = Mock()
    monkeypatch.setattr(
        "rememberstack.adapters.converters.mistral_ocr.issue_provider_call",
        Mock(return_value=call),
    )
    converter = _converter(
        httpx.MockTransport(lambda _: _real_ocr_answer(markdown=markdown)),
        managed_pdf_profile=ManagedPdfMeterProfile(
            max_source_bytes=100_000,
            max_pages=3,
            max_tokens_per_page=32,
            max_ocr_response_bytes=1_000_000,
        ),
    )
    result = converter.convert(
        content=_pdf(pages=[markdown or None]), mime="application/pdf"
    )
    assert result.ocr_page_text is not None
    ((page, text),) = result.ocr_page_text
    assert (page, text.strip()) == (1, markdown)
    call.record.assert_called_once_with(
        native_id=_CORRELATION,
        cost_usd=Decimal(0),
        billable_units=1,
        serving_model="mistral-ocr-latest",
    )


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        pytest.param([("mistral-correlation-id", "a")], {}, "a", id="correlation"),
        pytest.param(
            [("mistral-correlation-id", "a"), ("x-request-id", "a")],
            {"id": "a"},
            "a",
            id="agreeing",
        ),
        pytest.param(
            [("mistral-correlation-id", "a"), ("mistral-correlation-id", "a")],
            {},
            "a",
            id="repeated",
        ),
        pytest.param([("x-request-id", "a")], {"id": "a"}, None, id="no-correlation"),
        pytest.param(
            [("mistral-correlation-id", "a"), ("x-request-id", "b")],
            {},
            None,
            id="other-request-id",
        ),
        pytest.param(
            [("mistral-correlation-id", "a")], {"id": "b"}, None, id="other-body-id"
        ),
        pytest.param(
            [("mistral-correlation-id", "a")], {"id": None}, None, id="null-body-id"
        ),
        pytest.param(
            [("mistral-correlation-id", "a"), ("mistral-correlation-id", "b")],
            {},
            None,
            id="two-correlations",
        ),
        pytest.param([("mistral-correlation-id", "a,b")], {}, None, id="comma"),
        pytest.param([("mistral-correlation-id", " ")], {}, None, id="blank"),
    ],
)
def test_ocr_native_identity_requires_one_agreeing_correlation_id(
    headers: list[tuple[str, str]], body: dict[str, object], expected: str | None
) -> None:
    response = httpx.Response(200, headers=headers, json=body)
    assert ocr_native_id(body=body, response=response) == expected


def test_ocr_without_correlation_id_leaves_its_slot_unresolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An x-request-id alone is not the OCR identity: no evidence, no zero."""
    call = Mock()
    monkeypatch.setattr(
        "rememberstack.adapters.converters.mistral_ocr.issue_provider_call",
        Mock(return_value=call),
    )
    answer = _real_ocr_answer(markdown="text")
    converter = _converter(
        httpx.MockTransport(
            lambda _: httpx.Response(
                200, headers={"x-request-id": _CORRELATION}, content=answer.content
            )
        ),
        managed_pdf_profile=ManagedPdfMeterProfile(
            max_source_bytes=100_000,
            max_pages=3,
            max_tokens_per_page=32,
            max_ocr_response_bytes=1_000_000,
        ),
    )
    converter.convert(content=_pdf(pages=["text"]), mime="application/pdf")
    call.record.assert_not_called()
    call.unbilled.assert_not_called()


def test_missing_pdf_ocr_page_is_typed_and_preserves_metered_usage() -> None:
    """A billed response gap fails without producing a partial reading."""
    raw = json.loads(json.dumps(_RAW_RESPONSE))
    raw["pages"] = raw["pages"][:1]

    def handle(request: httpx.Request) -> httpx.Response:
        """Return a response missing its second source page."""
        return httpx.Response(200, json=raw)

    with pytest.raises(ConverterLaneError, match="PDF OCR incomplete") as error:
        _converter(httpx.MockTransport(handle)).convert(
            content=_pdf(pages=["Digital", None]), mime="application/pdf"
        )
    assert not error.value.retryable
    assert error.value.usage_events[0].usage.cost_usd == Decimal("0.002")


def test_pdf_page_with_only_header_and_footer_has_no_false_empty_marker() -> None:
    """Visible OCR text in either field means the page is not empty."""
    raw = json.loads(json.dumps(_RAW_RESPONSE))
    raw["pages"][0]["blocks"] = []
    raw["pages"][1]["markdown"] = ""
    raw["pages"][1]["header"] = "Invoice 1042"
    raw["pages"][1]["footer"] = "Page 2"

    def handle(request: httpx.Request) -> httpx.Response:
        """Return OCR text only in the second page's header and footer."""
        return httpx.Response(200, json=raw)

    result = _converter(httpx.MockTransport(handle)).convert(
        content=_pdf(pages=["Digital", None]), mime="application/pdf"
    )
    assert "Invoice 1042" in result.document_md
    assert "Page 2" in result.document_md
    assert "[No visible text found by OCR]" not in result.document_md
    assert result.manifest.coverage.complete
    assert result.source_map is not None
    assert any(
        entry.locators[0].kind == "page" and entry.locators[0].page == 2
        for entry in result.source_map
    )  # pyright: ignore[reportAttributeAccessIssue]


def test_empty_pdf_ocr_response_is_nonretryable_and_metered() -> None:
    """A billed 200 with no pages still charges accepted source pages."""

    def handle(request: httpx.Request) -> httpx.Response:
        """Return no pages after the provider accepts the PDF."""
        return httpx.Response(200, json={"model": "m", "pages": []})

    with pytest.raises(ConverterLaneError, match="PDF OCR incomplete") as error:
        _converter(httpx.MockTransport(handle)).convert(
            content=_pdf(pages=["Digital", None]), mime="application/pdf"
        )
    assert not error.value.retryable
    assert error.value.usage_events[0].usage.cost_usd == Decimal("0.002")


def test_malformed_billed_pdf_response_preserves_source_page_usage() -> None:
    """A 200 with invalid JSON still records the accepted PDF page count."""

    def handle(request: httpx.Request) -> httpx.Response:
        """Return a malformed billed response."""
        return httpx.Response(200, text="not JSON")

    with pytest.raises(ConverterLaneError, match="PDF OCR incomplete") as error:
        _converter(httpx.MockTransport(handle)).convert(
            content=_pdf(pages=["Digital", None]), mime="application/pdf"
        )
    assert not error.value.retryable
    assert error.value.usage_events[0].usage.cost_usd == Decimal("0.002")


def test_markdown_image_links_point_at_the_stored_asset_paths() -> None:
    """Relative provider links are rewritten so figures resolve under media/."""
    result = _convert()
    assert "](media/pages/p0001/img-0.png)" in result.document_md
    assert "](img-0.png)" not in result.document_md


def test_version_fingerprints_every_output_affecting_setting() -> None:
    """A model or option change is a new converter version — never a replay."""
    base = _converter()
    changed_model = _converter(model="mistral-ocr-2508")
    changed_option = _converter(confidence_granularity="page")
    assert base.version.startswith("mistral-ocr-2026.08:")
    assert base.version != changed_model.version
    assert base.version != changed_option.version
    assert base.version == _converter().version


def test_usage_meters_pages_at_the_configured_price() -> None:
    """The billable call reports cost from pages_processed, not tokens."""
    result = _convert()
    (event,) = result.usage_events
    assert event.call_key == "ocr"
    assert event.usage.model_name == "mistral-ocr-2508"
    assert event.usage.cost_usd == Decimal("0.002")
    assert event.usage.tokens_in == 0


def test_blank_pdf_api_key_parks_without_composing_an_empty_bearer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compose's empty key acts like an absent PDF provider."""
    monkeypatch.setenv("REMEMBERSTACK_MISTRAL_OCR_API_KEY", "   ")
    assert "application/pdf" not in build_conversion_routes(
        route_names={"application/pdf": "mistral_ocr"}
    )


def test_repeated_block_text_anchors_each_occurrence_separately() -> None:
    """Identical form labels map to their own regions via cursor anchoring."""
    raw = {
        "model": "m",
        "pages": [
            {
                "index": 0,
                "markdown": "Total: 5\n\nTotal: 5",
                "dimensions": {"dpi": 87, "height": 100, "width": 100},
                "blocks": [
                    {
                        "type": "text",
                        "content": "Total: 5",
                        "top_left_x": 0,
                        "top_left_y": 0,
                        "bottom_right_x": 50,
                        "bottom_right_y": 10,
                    },
                    {
                        "type": "text",
                        "content": "Total: 5",
                        "top_left_x": 0,
                        "top_left_y": 50,
                        "bottom_right_x": 50,
                        "bottom_right_y": 60,
                    },
                ],
                "images": [],
            }
        ],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=raw)

    result = _converter(httpx.MockTransport(handle)).convert(
        content=b"x", mime="application/pdf"
    )
    assert result.source_map is not None
    blocks = [e for e in result.source_map if e.region_kind == "text"]
    assert len(blocks) == 2
    assert blocks[0].start != blocks[1].start
    first, second = blocks[0].locators[0], blocks[1].locators[0]
    assert first.kind == "page" and second.kind == "page"
    assert first.bbox is not None and second.bbox is not None
    assert first.bbox.y != second.bbox.y


def test_image_inputs_get_image_region_locators() -> None:
    """A standalone scan has no pages: locators use the image coordinate space."""
    raw = {
        "model": "m",
        "pages": [
            {
                "index": 0,
                "markdown": "Sign text",
                "dimensions": {"dpi": 72, "height": 200, "width": 100},
                "blocks": [
                    {
                        "type": "text",
                        "content": "Sign text",
                        "top_left_x": 10,
                        "top_left_y": 20,
                        "bottom_right_x": 90,
                        "bottom_right_y": 40,
                    }
                ],
                "images": [],
            }
        ],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["document"]["type"] == "image_url"
        return httpx.Response(200, json=raw)

    result = _converter(httpx.MockTransport(handle)).convert(
        content=b"png", mime="image/png"
    )
    assert result.source_map is not None
    kinds = {locator.kind for entry in result.source_map for locator in entry.locators}
    assert kinds == {"image_region"}
    whole = [
        locator
        for entry in result.source_map
        for locator in entry.locators
        if locator.precision == "image"
    ]
    assert whole and whole[0].region.w == 1.0


def test_normalization_failure_after_a_billed_call_carries_usage() -> None:
    """The 200 was paid for: the failure must hand its usage to the meter."""
    broken = json.loads(json.dumps(_RAW_RESPONSE))
    broken["pages"][0]["images"][0]["id"] = None
    broken["pages"][0]["images"][0]["top_left_x"] = "not-a-number"

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=broken)

    with pytest.raises(ProviderCallError) as excinfo:
        _converter(httpx.MockTransport(handle)).convert(
            content=b"x", mime="application/pdf"
        )
    assert excinfo.value.usage is not None
    assert excinfo.value.usage.cost_usd == Decimal("0.002")


def test_disabled_image_retention_is_a_disclosed_gap() -> None:
    """include_images=false discloses every unretained figure, never silence."""
    result = _converter(_ok_transport_lenient(), include_images=False).convert(
        content=b"%PDF", mime="application/pdf"
    )
    assert not any(a.kind == "embedded_image" for a in result.derived_assets)
    assert any("not retained" in warning for warning in result.warnings)
    assert result.manifest.coverage.complete is False


def _ok_transport_lenient() -> httpx.MockTransport:
    """Serve the canned response without asserting request option shape."""

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_RAW_RESPONSE)

    return httpx.MockTransport(handle)


def _page_echo_transport(calls: list[int]) -> httpx.MockTransport:
    """OCR each request's PDF by reading its pages' text layer (test only)."""
    import pypdfium2

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        encoded = body["document"]["document_url"].split(",", 1)[1]
        document = pypdfium2.PdfDocument(base64.b64decode(encoded))
        try:
            texts = [
                document[index].get_textpage().get_text_range().strip()
                for index in range(len(document))
            ]
        finally:
            document.close()
        calls.append(len(texts))
        return httpx.Response(
            200,
            json={
                "model": "mistral-ocr-latest",
                "pages": [
                    {"index": index, "markdown": f"# {text}\n", "dimensions": {}}
                    for index, text in enumerate(texts)
                ],
                "usage_info": {"pages_processed": len(texts)},
            },
        )

    return httpx.MockTransport(handle)


_TEN_PAGES: list[str | None] = [f"Section {number}" for number in range(1, 11)]


def test_a_pdf_over_the_page_ceiling_is_ocred_in_batches_in_page_order() -> None:
    """D147: batches renumber their pages and stitch into one reading."""
    calls: list[int] = []
    content = _pdf(pages=_TEN_PAGES)
    batched = _converter(_page_echo_transport(calls), max_document_pages=4).convert(
        content=content, mime="application/pdf"
    )
    assert calls == [4, 4, 2]
    whole_calls: list[int] = []
    whole = _converter(_page_echo_transport(whole_calls)).convert(
        content=content, mime="application/pdf"
    )
    assert whole_calls == [10]
    # Page-wise identical provider output gives the identical reading.
    assert batched.document_md == whole.document_md
    assert batched.source_map == whole.source_map
    assert batched.manifest.derivation_ranges == whole.manifest.derivation_ranges
    assert batched.usage_events[0].usage.cost_usd == Decimal("0.010")


def test_a_pdf_over_the_byte_ceiling_is_split_and_every_page_is_ocred() -> None:
    calls: list[int] = []
    content = _pdf(pages=_TEN_PAGES)
    result = _converter(
        _page_echo_transport(calls), max_document_bytes=len(content) // 2
    ).convert(content=content, mime="application/pdf")
    assert sum(calls) == 10 and len(calls) > 1
    assert [
        line for line in result.document_md.splitlines() if line.startswith("#")
    ] == [f"# {text}" for text in _TEN_PAGES]


def test_a_single_page_over_the_byte_ceiling_cannot_be_sent() -> None:
    content = _pdf(pages=["Only page"])
    with pytest.raises(ConversionError, match="alone"):
        _converter(_page_echo_transport([]), max_document_bytes=50).convert(
            content=content, mime="application/pdf"
        )


def test_a_failed_batch_after_billed_batches_carries_their_usage() -> None:
    echo = _page_echo_transport([])
    seen: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(1)
        if len(seen) == 2:
            return httpx.Response(503, text="busy")
        return echo.handle_request(request)

    with pytest.raises(ConverterLaneError) as failure:
        _converter(httpx.MockTransport(handle), max_document_pages=4).convert(
            content=_pdf(pages=_TEN_PAGES), mime="application/pdf"
        )
    assert failure.value.retryable
    assert failure.value.usage_events[0].usage.cost_usd == Decimal("0.004")


def test_a_pdf_on_disk_converts_in_batches_without_reading_it_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D147: ``convert_path`` reads batches lazily; the file is never read whole."""
    from rememberstack.adapters.converters.pdf import PdfConverter

    calls: list[int] = []
    path = tmp_path / "large.pdf"
    path.write_bytes(_pdf(pages=_TEN_PAGES))
    monkeypatch.setattr(
        Path, "read_bytes", lambda self: pytest.fail("the PDF was read whole")
    )
    result = PdfConverter(
        ocr=_converter(_page_echo_transport(calls), max_document_pages=3)
    ).convert_path(path=path, mime="application/pdf")
    assert calls == [3, 3, 3, 1]
    assert result.source_map is not None
    pages = {
        entry.locators[0].page  # pyright: ignore[reportAttributeAccessIssue]
        for entry in result.source_map
        if entry.locators[0].kind == "page"
    }
    assert pages == set(range(1, 11))


def test_below_both_ceilings_the_request_is_the_single_whole_document() -> None:
    """Unchanged behaviour: one request carrying exactly the original bytes."""
    bodies: list[str] = []
    echo = _page_echo_transport([])

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content)["document"]["document_url"])
        return echo.handle_request(request)

    content = _pdf(pages=_TEN_PAGES)
    _converter(httpx.MockTransport(handle)).convert(
        content=content, mime="application/pdf"
    )
    assert bodies == [
        "data:application/pdf;base64," + base64.b64encode(content).decode("ascii")
    ]


def test_a_splitter_failure_after_billed_batches_carries_their_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Usage already billed survives a later split failure (D147)."""
    from rememberstack.adapters.converters import mistral_ocr

    real = mistral_ocr.pdf_page_batches

    def one_then_fail(**kwargs: object):  # noqa: ANN202
        batches = real(**kwargs)  # type: ignore[arg-type]
        yield next(batches)
        raise ConversionError("PDF page 5 alone is too large")

    monkeypatch.setattr(mistral_ocr, "pdf_page_batches", one_then_fail)
    with pytest.raises(ConverterLaneError) as failure:
        _converter(_page_echo_transport([]), max_document_pages=4).convert(
            content=_pdf(pages=_TEN_PAGES), mime="application/pdf"
        )
    assert not failure.value.retryable
    assert failure.value.usage_events[0].usage.cost_usd == Decimal("0.004")


def test_batch_pages_are_stitched_by_index_not_response_order() -> None:
    """A batch answering its pages out of order still reads in page order."""
    echo = _page_echo_transport([])

    def reversed_pages(request: httpx.Request) -> httpx.Response:
        response = echo.handle_request(request)
        body = json.loads(response.content)
        body["pages"].reverse()
        return httpx.Response(200, json=body)

    result = _converter(
        httpx.MockTransport(reversed_pages), max_document_pages=2
    ).convert(content=_pdf(pages=_TEN_PAGES), mime="application/pdf")
    headings = [
        line for line in result.document_md.splitlines() if line.startswith("#")
    ]
    assert headings == [f"# {text}" for text in _TEN_PAGES]


def test_batching_leaves_pdfium_unlocked() -> None:
    from rememberstack.adapters.converters import pdf as pdf_module

    _converter(_page_echo_transport([]), max_document_pages=3).convert(
        content=_pdf(pages=_TEN_PAGES), mime="application/pdf"
    )
    assert not pdf_module._PDFIUM_LOCK.locked()  # noqa: SLF001


def test_no_candidate_batch_runs_past_the_byte_ceiling_on_uneven_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Small pages then heavy ones: candidates stay under the limit (D147)."""
    from rememberstack.adapters.converters import pdf as pdf_module

    trials: list[int] = []
    real = pdf_module._save_pages  # noqa: SLF001

    def record(**kwargs: object) -> int:
        saved = real(**kwargs)  # type: ignore[arg-type]
        trials.append(saved)
        return saved

    monkeypatch.setattr(pdf_module, "_save_pages", record)
    letters = random.Random(7)
    texts: list[str | None] = [f"Small {n}" for n in range(8)]
    texts += [  # incompressible, so each heavy page saves to about 30 kB
        f"Heavy {n} " + "".join(letters.choices(string.ascii_letters, k=40_000))
        for n in range(8)
    ]
    limit = 100_000  # about three heavy pages
    calls: list[int] = []
    result = _converter(_page_echo_transport(calls), max_document_bytes=limit).convert(
        content=_pdf(pages=texts), mime="application/pdf"
    )
    assert sum(calls) == 16 and len(calls) > 1
    assert max(trials) <= limit
    headings = [
        " ".join(line.split()[:3])
        for line in result.document_md.splitlines()
        if line.startswith("#")
    ]
    assert headings == [" ".join(f"# {text}".split()[:3]) for text in texts if text]


def test_each_page_is_measured_from_a_freshly_opened_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measuring never holds more than one page's data in pdfium (D147)."""
    from rememberstack.adapters.converters import pdf as pdf_module

    open_documents: list[object] = []
    most_open = 0
    real_open = pdf_module._open_source  # noqa: SLF001

    def tracked(**kwargs: Any) -> Any:  # noqa: ANN401
        nonlocal most_open
        document = real_open(**kwargs)
        open_documents.append(document)
        most_open = max(most_open, len(open_documents))
        real_close = document.close

        def close() -> None:
            open_documents.remove(document)
            real_close()

        setattr(document, "close", close)  # noqa: B010
        return document

    monkeypatch.setattr(pdf_module, "_open_source", tracked)
    sizes = pdf_module._measure_pages(  # noqa: SLF001
        source=_pdf(pages=_TEN_PAGES), first=0, count=10
    )
    assert len(sizes) == 10 and all(size > 0 for size in sizes)
    assert most_open == 1
    assert open_documents == []


def test_a_failed_spool_write_raises_instead_of_saving_an_empty_batch() -> None:
    """pdfium drops write-callback exceptions; the split re-raises them."""
    from rememberstack.adapters.converters import pdf as pdf_module

    class _FullDisk:
        def write(self, data: bytes) -> int:
            raise OSError(28, "No space left on device")

    with pytest.raises(OSError, match="No space"):
        pdf_module._save_pages(  # noqa: SLF001
            source=_pdf(pages=_TEN_PAGES),
            first=0,
            count=2,
            out=cast("Any", _FullDisk()),
        )


def test_a_spool_failure_after_billed_batches_carries_their_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disk error while splitting keeps billed usage and is retryable."""
    from rememberstack.adapters.converters import mistral_ocr

    real = mistral_ocr.pdf_page_batches

    def one_then_fail(**kwargs: object):  # noqa: ANN202
        batches = real(**kwargs)  # type: ignore[arg-type]
        yield next(batches)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(mistral_ocr, "pdf_page_batches", one_then_fail)
    with pytest.raises(ConverterLaneError) as failure:
        _converter(_page_echo_transport([]), max_document_pages=4).convert(
            content=_pdf(pages=_TEN_PAGES), mime="application/pdf"
        )
    assert failure.value.retryable
    assert failure.value.usage_events[0].usage.cost_usd == Decimal("0.004")


def test_every_batch_response_is_kept_in_the_interchange_asset() -> None:
    result = _converter(_page_echo_transport([]), max_document_pages=4).convert(
        content=_pdf(pages=_TEN_PAGES), mime="application/pdf"
    )
    (asset,) = [
        asset for asset in result.derived_assets if asset.kind == "provider_response"
    ]
    decoded = json.loads(asset.content)
    assert [page["index"] for page in decoded["pages"]] == list(range(10))
    assert [
        (batch["first_page"], batch["page_count"], batch["usage_info"])
        for batch in decoded["batches"]
    ] == [
        (1, 4, {"pages_processed": 4}),
        (5, 4, {"pages_processed": 4}),
        (9, 2, {"pages_processed": 2}),
    ]
    assert decoded["usage_info"] == {"pages_processed": 10}
