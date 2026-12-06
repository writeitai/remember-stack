"""D170 PostgreSQL acceptance: v4 metering and cost custody over a by-URL route.

The convert service below stands in for a credential-free service in another
process: it downloads the object behind the pre-signed URL, measures what it
read, runs the engine's own converter under ``capture_provider_calls`` and
sends everything back through JSON. The worker's raw store refuses every
read, so these proofs also show that the worker never reads customer bytes.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from rememberstack.adapters.converters.pdf import PdfConverter
from rememberstack.adapters.selfhost import LocalFSObjectStore
from rememberstack.core import Converter
from rememberstack.core import MarkdownPassthroughConverter
from rememberstack.core import VerifiedUrlConverter
from rememberstack.core import VerifiedUrlPageCounter
from rememberstack.core.file_card import CardConverter
from rememberstack.model import ClaimedWork
from rememberstack.model import ConversionResult
from rememberstack.model import ConverterLaneError
from rememberstack.model import ConvertSource
from rememberstack.model import FileHints
from rememberstack.model import ObjectKey
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import RunResultOutcome
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.provider_cost import SupplierTariff
from rememberstack.model.route_custody import capture_provider_calls
from rememberstack.model.route_custody import ProviderCallCustody
from rememberstack.model.route_custody import ProviderCallEvidence
from rememberstack.model.route_custody import ProviderCallGrant
from rememberstack.model.route_custody import ProviderCallSpec
from rememberstack.model.route_custody import VerifiedConversion
from rememberstack.model.route_custody import VerifiedPageCount
from rememberstack.model.route_custody import VerifiedRead
from rememberstack.spine.document_catalog import DocumentCatalog
from tests.adapters.test_document_family_converters import _pdf
from tests.adapters.test_mistral_ocr import _converter as _ocr_converter
from tests.spine.test_managed_metering_sql import _DEPLOYMENT_ID
from tests.spine.test_managed_metering_sql import _due
from tests.spine.test_managed_metering_sql import _measurement
from tests.spine.test_managed_metering_sql import _PNG
from tests.spine.test_managed_metering_sql import _rig
from tests.spine.test_managed_metering_sql import _structure_count
from tests.spine.test_managed_metering_sql import _V4_SCOPE
from tests.spine.test_managed_metering_sql import bootstrapped as bootstrapped
from tests.spine.test_managed_metering_sql import database_engine as database_engine
from tests.spine.test_managed_metering_sql import Rig

_QUALIFIED_OCR = SupplierTariff(
    provider="mistral_ocr",
    model="mistral-ocr-latest",
    unit="page",
    usd_per_unit=Decimal("0.004"),
)
"""The tariff qualified for remember.dev (93b08b8d, 2026-12-05)."""

_SCOPE = _V4_SCOPE.model_copy(update={"provider_cost_tariffs": (_QUALIFIED_OCR,)})


class _UrlOnlyStore(LocalFSObjectStore):
    """The worker's raw store: it lends objects by URL and refuses to read them."""

    def presign_get(self, *, key: ObjectKey, ttl_s: int) -> str:
        """A URL naming the key."""
        return f"https://raw.invalid/{key.root}?ttl={ttl_s}"

    def read_bytes(self, *, key: ObjectKey) -> bytes:
        """Never: the worker must not read a customer's bytes."""
        raise AssertionError(f"the worker read {key.root}")

    def iter_bytes(self, *, key: ObjectKey, chunk_size: int) -> Any:
        """Never: the worker must not stream a customer's bytes."""
        raise AssertionError(f"the worker streamed {key.root}")


class _PresigningStore(LocalFSObjectStore):
    """A raw store that can lend objects by URL and still read them locally."""

    def presign_get(self, *, key: ObjectKey, ttl_s: int) -> str:
        """A URL naming the key."""
        return f"https://raw.invalid/{key.root}?ttl={ttl_s}"


class FakeConvertService:
    """One remote route over a credential-free convert service (D170)."""

    accepts_verified_url = True
    url_ttl_s = 60

    def __init__(self, *, store: LocalFSObjectStore, route: Converter) -> None:
        """Bind the service's own view of the raw bucket and the engine route."""
        self.store = store
        self.route = route
        self.declare: tuple[ProviderCallSpec, ...] | None = None
        self.misread = False
        self.lose_answer = False
        self.outside_capture = False
        self.counted = 0
        self.converted = 0
        self.grants_seen: list[tuple[ProviderCallGrant, ...] | None] = []

    @property
    def name(self) -> str:
        """The route the worker meters and records."""
        return self.route.name

    @property
    def version(self) -> str:
        """The service converter's version."""
        return self.route.version

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Never: the worker must hand this route a URL, not bytes."""
        raise AssertionError(f"the worker asked a by-URL route to read {mime} bytes")

    def provider_calls(self, *, mime: str) -> tuple[ProviderCallSpec, ...]:
        """The engine route's declared requests, unless a test overrides them."""
        if self.declare is not None:
            return self.declare
        plan = getattr(self.route, "provider_calls", None)
        return () if plan is None else plan(mime=mime)

    def count_pages_verified(
        self, *, url: str, size: int, sha256: str
    ) -> VerifiedPageCount:
        """Download, count the page tree and answer over JSON."""
        del size, sha256
        content = self._download(url=url)
        self.counted += 1
        count_pages = getattr(self.route, "count_pages")  # noqa: B009
        answer = VerifiedPageCount(
            read=self._read(content=content), pages=count_pages(content=content)
        )
        return VerifiedPageCount.model_validate_json(answer.model_dump_json())

    def convert_verified(
        self,
        *,
        url: str,
        size: int,
        sha256: str,
        mime: str,
        hints: FileHints,
        custody: ProviderCallCustody | None,
    ) -> VerifiedConversion:
        """Download, refuse another object, convert under capture, answer."""
        del hints
        content = self._download(url=url)
        self.converted += 1
        grants = (
            None
            if custody is None
            else tuple(
                ProviderCallGrant.model_validate_json(grant.model_dump_json())
                for grant in custody.grants
            )
        )
        self.grants_seen.append(grants)
        capture = None
        result: ConversionResult | None = None
        try:
            with capture_provider_calls(grants=grants) as capture:
                VerifiedRead.of_bytes(content).require(byte_size=size, sha256=sha256)
                if not self.outside_capture:
                    result = self.route.convert(content=content, mime=mime)
            if self.outside_capture:
                # A broken service runs the converter after its capture closed;
                # in its own process no worker dispatch scope exists either.
                with capture_provider_calls(grants=None):
                    result = self.route.convert(content=content, mime=mime)
            assert result is not None
        finally:
            if custody is not None and capture is not None and not self.lose_answer:
                custody.report(
                    evidence=[
                        ProviderCallEvidence.model_validate_json(
                            evidence.model_dump_json()
                        )
                        for evidence in capture.evidence()
                    ]
                )
        if self.lose_answer:
            raise ConverterLaneError("the convert service's answer was lost")
        # The private page text is excluded from model_dump: carry it explicitly.
        wire = {
            **json.loads(result.model_dump_json()),
            "ocr_page_text": result.ocr_page_text,
        }
        return VerifiedConversion(
            read=self._read(content=content),
            result=ConversionResult.model_validate_json(json.dumps(wire)),
        )

    def _download(self, *, url: str) -> bytes:
        key = url.removeprefix("https://raw.invalid/").split("?", 1)[0]
        return self.store.read_bytes(key=ObjectKey(key))

    def _read(self, *, content: bytes) -> VerifiedRead:
        """What the service reports it read; a misreading service lies."""
        return VerifiedRead.of_bytes(content + b"%changed" if self.misread else content)


def _ocr(
    *, status: int = 200, pages: tuple[str, ...] = ("alpha beta", "")
) -> Callable[[httpx.Request], httpx.Response]:
    """The probed Mistral OCR answer shape for ``pages``."""

    def answer(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            status,
            headers={
                "mistral-correlation-id": "corr-0001",
                "x-kong-request-id": "kong-0001",
            },
            json={
                "document_annotation": None,
                "model": "mistral-ocr-latest",
                "pages": [
                    {"index": index, "markdown": markdown}
                    for index, markdown in enumerate(pages)
                ],
                "usage_info": {"pages_processed": len(pages)},
            },
        )

    return answer


def _remote(
    *,
    engine: Engine,
    tmp_path: Path,
    mime: str,
    route: Converter,
    scope: ManagedMeterScope = _SCOPE,
) -> tuple[Rig, FakeConvertService]:
    service = FakeConvertService(
        store=LocalFSObjectStore(root=tmp_path / "raw"), route=route
    )
    assert isinstance(service, VerifiedUrlConverter)
    assert isinstance(service, VerifiedUrlPageCounter)
    rig = _rig(
        engine=engine,
        tmp_path=tmp_path,
        scope=scope,
        routes={mime: service},
        raw_store=_UrlOnlyStore(root=tmp_path / "raw"),
    )
    return rig, service


def _pdf_route(*, sent: list[httpx.Request], answer: Any) -> PdfConverter:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request)

    return PdfConverter(
        ocr=_ocr_converter(
            httpx.MockTransport(handle), managed_pdf_profile=_V4_SCOPE.pdf_token_profile
        )
    )


def _slots(*, engine: Engine) -> list[tuple[str | None, int | None]]:
    with engine.connect() as connection:
        return [
            (row.disposition, row.billable_units)
            for row in connection.execute(
                text(
                    "SELECT disposition::text AS disposition, billable_units"
                    " FROM managed_provider_calls ORDER BY attempt, issued_at"
                )
            )
        ]


def _failure(*, engine: Engine, version_id: UUID) -> tuple[str, str | None]:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT status::text AS status, error FROM document_versions"
                " WHERE version_id = :id"
            ),
            {"id": version_id},
        ).one()
    return row.status, row.error


def _finish_structure(*, rig: Rig) -> None:
    work = rig.ledger.claim_one(
        deployment_id=_DEPLOYMENT_ID,
        stage=PipelineStage.STRUCTURE,
        lane=ProcessingLane.STEADY,
    )
    assert isinstance(work, ClaimedWork)
    rig.ledger.complete(processing_id=work.processing_id, attempt=work.attempt)


def test_the_qualified_ocr_tariff_keeps_its_digest() -> None:
    assert (
        _QUALIFIED_OCR.digest
        == "930902cec5f21f2bafafe5faf7790939b8b5cdc71aa1d455356e8c6ac0069414"
    )


def test_v4_pdf_by_verified_url_measures_completes_and_proves_its_cost(
    database_engine: Engine, tmp_path: Path
) -> None:
    sent: list[httpx.Request] = []
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr()),
    )
    version_id = rig.upload(
        name="scan.pdf", mime="application/pdf", content=_pdf(pages=["alpha", None])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert (service.counted, service.converted, sent) == (1, 0, [])
    assert rig.meter.drain_once().measurements_accepted == 1
    (receipt,) = rig.receipts.v4_measurements
    assert (receipt.source_unit, receipt.source_quantity, receipt.max_tokens) == (
        "page",
        2,
        64,
    )
    assert receipt.converter_version == service.version
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert len(sent) == 1
    (grants,) = service.grants_seen
    assert grants is not None and len(grants) == 1
    assert (grants[0].provider, grants[0].model, grants[0].unit) == (
        "mistral_ocr",
        "mistral-ocr-latest",
        "page",
    )
    assert _slots(engine=database_engine) == [("cost", 2)]
    _finish_structure(rig=rig)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert rig.meter.drain_once().outcomes_accepted == 1
    (terminal,) = rig.receipts.v4_outcome_attempts
    assert (terminal.outcome, terminal.completed_pages, terminal.final_tokens) == (
        "succeeded",
        2,
        2,
    )
    (cost,) = rig.receipts.provider_cost_attempts
    assert (cost.call_count, cost.provider_cost_usd, cost.supplier_tariff_digests) == (
        1,
        "0.008",
        (_QUALIFIED_OCR.digest,),
    )


def test_v4_text_by_verified_url_measures_completes_and_proves_zero_cost(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="text/plain",
        route=MarkdownPassthroughConverter(),
    )
    version_id = rig.upload(
        name="notes.txt", mime="text/plain", content=b"remote text reading"
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert service.grants_seen == [()]
    assert rig.meter.drain_once().measurements_accepted == 1
    (receipt,) = rig.receipts.v4_measurements
    assert receipt.measured_tokens == 3
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert service.grants_seen == [(), ()]
    _finish_structure(rig=rig)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert rig.meter.drain_once().outcomes_accepted == 1
    (terminal,) = rig.receipts.v4_outcome_attempts
    assert (terminal.outcome, terminal.final_tokens) == ("succeeded", 3)
    (cost,) = rig.receipts.provider_cost_attempts
    assert (cost.call_count, cost.provider_cost_usd) == (0, "0")
    assert _slots(engine=database_engine) == []


@pytest.mark.parametrize("stage", ["pdf-count", "text-convert"])
def test_v4_verified_url_refuses_a_reading_of_another_object(
    database_engine: Engine, tmp_path: Path, stage: str
) -> None:
    sent: list[httpx.Request] = []
    pdf = stage == "pdf-count"
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf" if pdf else "text/plain",
        route=_pdf_route(sent=sent, answer=_ocr())
        if pdf
        else MarkdownPassthroughConverter(),
    )
    service.misread = True
    version_id = (
        rig.upload(name="a.pdf", mime="application/pdf", content=_pdf(pages=["a"]))
        if pdf
        else rig.upload(name="a.txt", mime="text/plain", content=b"text")
    )
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert _measurement(engine=database_engine, version_id=version_id) is None
    assert _failure(engine=database_engine, version_id=version_id) == (
        "failed",
        "d123_canonical_source_changed",
    )
    assert sent == []


def test_v4_pdf_spend_is_kept_when_the_converted_object_is_another(
    database_engine: Engine, tmp_path: Path
) -> None:
    sent: list[httpx.Request] = []
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr()),
    )
    version_id = rig.upload(
        name="scan.pdf", mime="application/pdf", content=_pdf(pages=["alpha", None])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    service.misread = True
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert len(sent) == 1
    assert _slots(engine=database_engine) == [("cost", 2)]
    assert _failure(engine=database_engine, version_id=version_id) == (
        "failed",
        "d123_canonical_source_changed",
    )


@pytest.mark.parametrize(
    ("pages", "max_source_bytes", "reason", "counted"),
    [
        pytest.param(1, 64, "d123_pdf_source_byte_limit", 0, id="bytes"),
        pytest.param(4, 100_000, "d123_pdf_page_limit", 1, id="pages"),
    ],
)
def test_v4_verified_url_applies_the_pdf_byte_and_page_limits(
    database_engine: Engine,
    tmp_path: Path,
    pages: int,
    max_source_bytes: int,
    reason: str,
    counted: int,
) -> None:
    profile = _V4_SCOPE.pdf_token_profile
    assert profile is not None
    sent: list[httpx.Request] = []
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr()),
        scope=_SCOPE.model_copy(
            update={
                "pdf_token_profile": ManagedPdfMeterProfile(
                    **{**profile.model_dump(), "max_source_bytes": max_source_bytes}
                )
            }
        ),
    )
    version_id = rig.upload(
        name="big.pdf", mime="application/pdf", content=_pdf(pages=[None] * pages)
    )
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert service.counted == counted
    assert _measurement(engine=database_engine, version_id=version_id) is None
    assert _failure(engine=database_engine, version_id=version_id) == ("failed", reason)
    assert sent == []


def test_v4_lost_answer_leaves_its_slot_unresolved_and_no_cost_proof(
    database_engine: Engine, tmp_path: Path
) -> None:
    sent: list[httpx.Request] = []
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr()),
    )
    version_id = rig.upload(
        name="scan.pdf", mime="application/pdf", content=_pdf(pages=["alpha", None])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    service.lose_answer = True
    assert rig.convert() is RunResultOutcome.RETRY_SCHEDULED
    assert len(sent) == 1
    assert _slots(engine=database_engine) == [(None, None)]
    service.lose_answer = False
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_state SET not_before = now()"
                " WHERE target_id = :id AND stage::text = 'convert'"
            ),
            {"id": version_id},
        )
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert _slots(engine=database_engine) == [(None, None), ("cost", 2)]
    _finish_structure(rig=rig)
    rig.readiness.ready.add(version_id)
    _due(engine=database_engine)
    assert rig.meter.drain_once().outcomes_accepted == 1
    assert rig.receipts.provider_cost_attempts == []
    with database_engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT provider_cost_close_reason FROM managed_ingest_measurements"
                )
            ).scalar_one()
            == "unresolved_or_conflicting_call"
        )


def test_v4_billed_ocr_error_resolves_its_slot(
    database_engine: Engine, tmp_path: Path
) -> None:
    sent: list[httpx.Request] = []
    rig, _ = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr(status=422, pages=("",))),
    )
    version_id = rig.upload(
        name="scan.pdf", mime="application/pdf", content=_pdf(pages=[None])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert len(sent) == 1
    assert _slots(engine=database_engine) == [("cost", 1)]
    status, error = _failure(engine=database_engine, version_id=version_id)
    assert status == "failed" and error is not None and "HTTP 422" in error


def test_v4_route_refuses_a_provider_request_without_a_slot(
    database_engine: Engine, tmp_path: Path
) -> None:
    """The service's adapter asks for another model than the one granted."""
    other = SupplierTariff(
        provider="mistral_ocr", model="other-ocr", unit="page", usd_per_unit=Decimal(1)
    )
    sent: list[httpx.Request] = []
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr()),
        scope=_SCOPE.model_copy(
            update={"provider_cost_tariffs": (_QUALIFIED_OCR, other)}
        ),
    )
    rig.upload(name="scan.pdf", mime="application/pdf", content=_pdf(pages=["a"]))
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    service.declare = (
        ProviderCallSpec(provider="mistral_ocr", model="other-ocr", unit="page"),
    )
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    (grants,) = service.grants_seen
    assert grants is not None and grants[0].model == "other-ocr"
    assert sent == []
    assert _slots(engine=database_engine) == [("unbilled", None)]


@pytest.mark.parametrize("declared", [0, 2])
def test_v4_pdf_route_must_declare_exactly_one_ocr_request(
    database_engine: Engine, tmp_path: Path, declared: int
) -> None:
    sent: list[httpx.Request] = []
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr()),
    )
    version_id = rig.upload(
        name="scan.pdf", mime="application/pdf", content=_pdf(pages=["a"])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    service.declare = (
        ProviderCallSpec(
            provider="mistral_ocr", model="mistral-ocr-latest", unit="page"
        ),
    ) * declared
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert (service.converted, sent) == (0, [])
    assert _slots(engine=database_engine) == []
    assert _failure(engine=database_engine, version_id=version_id) == (
        "failed",
        "d123_pdf_requires_one_ocr_request",
    )


def test_v4_success_whose_ocr_grant_came_back_unused_is_refused(
    database_engine: Engine, tmp_path: Path
) -> None:
    """A service that ran OCR outside its capture cannot seal a zero cost."""
    sent: list[httpx.Request] = []
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="application/pdf",
        route=_pdf_route(sent=sent, answer=_ocr()),
    )
    version_id = rig.upload(
        name="scan.pdf", mime="application/pdf", content=_pdf(pages=["alpha", None])
    )
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    service.outside_capture = True
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert len(sent) == 1
    assert _slots(engine=database_engine) == [("unbilled", None)]
    assert _failure(engine=database_engine, version_id=version_id) == (
        "failed",
        "d123_paid_request_reported_unused",
    )
    assert _structure_count(engine=database_engine, version_id=version_id) == 0


def test_v4_verified_route_without_url_reading_is_refused(
    database_engine: Engine, tmp_path: Path
) -> None:
    """A store that cannot presign would drive the route through uncustodied bytes."""
    service = FakeConvertService(
        store=LocalFSObjectStore(root=tmp_path / "raw"),
        route=MarkdownPassthroughConverter(),
    )
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_SCOPE,
        routes={"text/plain": service},
    )
    version_id = rig.upload(name="a.txt", mime="text/plain", content=b"text")
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert service.converted == 0
    assert _failure(engine=database_engine, version_id=version_id) == (
        "failed",
        "d123_verified_route_requires_url_reading",
    )


def test_v4_text_route_declaring_paid_requests_is_refused(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="text/plain",
        route=MarkdownPassthroughConverter(),
    )
    service.declare = (
        ProviderCallSpec(
            provider="mistral_ocr", model="mistral-ocr-latest", unit="page"
        ),
    )
    version_id = rig.upload(name="a.txt", mime="text/plain", content=b"text")
    assert rig.convert() is RunResultOutcome.DEAD_LETTERED
    assert service.converted == 0
    assert _failure(engine=database_engine, version_id=version_id) == (
        "failed",
        "d123_unadmitted_provider_calls",
    )


def test_v4_image_is_carded_by_a_verified_url_card_route(
    database_engine: Engine, tmp_path: Path
) -> None:
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="image/png",
        route=CardConverter(),
    )
    version_id = rig.upload(name="photo.png", mime="image/png", content=_PNG)
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert (service.converted, service.grants_seen) == (1, [()])
    assert _measurement(engine=database_engine, version_id=version_id) is None


def test_v4_image_without_a_recorded_size_is_carded_in_the_worker(
    database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legacy version has no size to verify by URL, so it never reaches the route."""
    service = FakeConvertService(
        store=LocalFSObjectStore(root=tmp_path / "raw"), route=CardConverter()
    )
    rig = _rig(
        engine=database_engine,
        tmp_path=tmp_path,
        scope=_SCOPE,
        routes={"image/png": service},
        raw_store=_PresigningStore(root=tmp_path / "raw"),
    )
    loaded = DocumentCatalog.convert_source

    def legacy(self: DocumentCatalog, *, version_id: UUID) -> ConvertSource:
        return loaded(self, version_id=version_id).model_copy(
            update={"byte_size": None}
        )

    monkeypatch.setattr(DocumentCatalog, "convert_source", legacy)
    rig.upload(name="photo.png", mime="image/png", content=_PNG)
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert (service.converted, service.grants_seen) == (0, [])


def test_v4_without_tariffs_converts_by_verified_url_without_custody(
    database_engine: Engine, tmp_path: Path
) -> None:
    """A v4 deployment with no cost evidence hands the route no grants at all."""
    rig, service = _remote(
        engine=database_engine,
        tmp_path=tmp_path,
        mime="text/plain",
        route=MarkdownPassthroughConverter(),
        scope=_V4_SCOPE,
    )
    rig.upload(name="notes.txt", mime="text/plain", content=b"remote text reading")
    assert rig.convert() is RunResultOutcome.ADMISSION_PARKED
    assert rig.meter.drain_once().measurements_accepted == 1
    assert rig.convert() is RunResultOutcome.SUCCEEDED
    assert service.grants_seen == [None, None]
