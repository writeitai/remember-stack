"""The Mistral OCR conversion route (D38): PDFs and scans → the D65 envelope.

A provider-backed converter: one `/v1/ocr` call per document, normalized into
`document.md` + source map + derived assets + manifest with nothing dropped —
per-page markdown, typed layout regions with bounding boxes, page/word
confidence, page geometry, embedded images, headers/footers, and the sanitized
raw response as a `provider_response` interchange asset. BYO key (D61): the
route is inert until a deployment binds it in its conversion-route table and
supplies `REMEMBERSTACK_MISTRAL_OCR_API_KEY`.

The document travels as an inline base64 data URL: one deterministic request
path, no provider-side file object to upload, sign, and clean up. The billable
call is reported as a `ConversionResult.usage_events` entry, which the
convert worker meters into the cost ledger (D67).
"""

import base64
from collections.abc import Mapping
from decimal import Decimal
import json
from pathlib import Path
import re
import time
from typing import Any
from typing import Final
from typing import Literal

import httpx
from pydantic import Field
from pydantic import field_validator
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

from rememberstack.adapters.converters.pdf import pdf_page_batches
from rememberstack.adapters.converters.pdf import pdf_page_count
from rememberstack.adapters.converters.pdf import pdf_source_has_body
from rememberstack.adapters.converters.pdf import pdf_source_page_count
from rememberstack.adapters.converters.pdf import pdf_source_size
from rememberstack.adapters.converters.pdf import PdfSource
from rememberstack.adapters.provider_identity import native_provider_id
from rememberstack.adapters.provider_identity import provider_accounting_json
from rememberstack.core.content_detection import has_pdf_body
from rememberstack.model import ConversionCoverage
from rememberstack.model import ConversionError
from rememberstack.model import ConversionResult
from rememberstack.model import ConverterLaneError
from rememberstack.model import ConverterManifest
from rememberstack.model import ConverterUsageEvent
from rememberstack.model import DerivationRange
from rememberstack.model import DerivedAsset
from rememberstack.model import ImageRegionLocator
from rememberstack.model import ManifestComponent
from rememberstack.model import NormalizedRegion
from rememberstack.model import PageDimensions
from rememberstack.model import PageLocator
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import SourceLocator
from rememberstack.model import SourceMapEntry
from rememberstack.model.metering import ManagedPdfMeterProfile
from rememberstack.model.provider_cost import issue_provider_call
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from rememberstack.model.route_custody import ProviderCallSpec

MISTRAL_OCR_CONVERTER_VERSION: Final = "mistral-ocr-2026.08"
"""Pins this route's normalization behavior. The full converter version is
this pin plus a fingerprint of every output-affecting setting, so a model or
option change always creates new representations instead of replaying."""

_INTERCHANGE_ASSET_NAME: Final = "provider/mistral_ocr_response.json"
_UNSAFE_ASSET_CHARS: Final = re.compile(r"[^A-Za-z0-9._-]")
_WHOLE_IMAGE: Final = NormalizedRegion(x=0.0, y=0.0, w=1.0, h=1.0)


class MistralOcrSettings(BaseSettings):
    """One deployment's Mistral OCR binding (BYO key, D61 provider port style)."""

    model_config = SettingsConfigDict(
        env_prefix="REMEMBERSTACK_MISTRAL_OCR_", extra="ignore"
    )

    api_key: SecretStr
    base_url: str = "https://api.mistral.ai"
    model: str = "mistral-ocr-latest"
    timeout_s: float = Field(default=300.0, gt=0)
    max_document_bytes: int = Field(default=50_000_000, gt=0)
    """Provider request ceiling. A larger PDF is sent in page batches that
    each fit it (D147); any other larger input fails deterministically."""
    max_document_pages: int = Field(default=1_000, gt=0)
    """Provider page ceiling per request; a longer PDF is sent in batches.
    Neither ceiling changes the output, so neither joins the version."""
    include_images: bool = True
    table_format: Literal["markdown", "html"] = "markdown"
    extract_headers_and_footers: bool = True
    confidence_granularity: Literal["page", "word"] = "word"
    """Word grain keeps the finest provider confidence in the interchange
    asset; derivation ranges always disclose the page-average score."""
    keep_provider_response: bool = True
    """Retain the sanitized raw response (image payloads stripped) as a
    `provider_response` interchange asset next to the first-class artifacts."""
    price_usd_per_1000_pages: Decimal = Field(default=Decimal("1"), ge=0)
    """The metered list price per thousand processed pages (D67 accounting)."""

    @field_validator("api_key")
    @classmethod
    def _key_must_not_be_blank(cls, value: SecretStr) -> SecretStr:
        """A present-but-blank key must refuse composition, not send empty auth."""
        if not value.get_secret_value().strip():
            raise ValueError("REMEMBERSTACK_MISTRAL_OCR_API_KEY must not be blank")
        return value

    def version_fingerprint(self) -> str:
        """Every output-affecting option, folded into the converter version."""
        return (
            f"{self.model}"
            f":tbl-{self.table_format}"
            f":hf-{int(self.extract_headers_and_footers)}"
            f":conf-{self.confidence_granularity}"
            f":img-{int(self.include_images)}"
            f":keep-{int(self.keep_provider_response)}"
        )

    def converter_version(self) -> str:
        """Compute the route identity without creating a provider client."""
        return f"{MISTRAL_OCR_CONVERTER_VERSION}:{self.version_fingerprint()}"


class MistralOcrProviderError(Exception):
    """A transient provider/transport failure: the worker retries, then DLQs.

    Deliberately not a `ConversionError`: nothing proves the *input* is bad,
    so the document must not dead-letter on the first 5xx or timeout.
    """


class MistralOcrConverter:
    """The provider-backed OCR route for PDFs and document images."""

    def __init__(
        self,
        *,
        settings: MistralOcrSettings | None = None,
        managed_pdf_profile: ManagedPdfMeterProfile | None = None,
    ) -> None:
        """Bind one HTTP client to the configured endpoint and key."""
        self._settings = (
            settings if settings is not None else MistralOcrSettings.model_validate({})
        )
        self._managed_pdf_profile = managed_pdf_profile
        if managed_pdf_profile is not None and (
            managed_pdf_profile.max_source_bytes > self._settings.max_document_bytes
            or managed_pdf_profile.max_pages > self._settings.max_document_pages
        ):
            raise ValueError("managed PDF profile must fit one OCR request")
        self._client = httpx.Client(
            base_url=self._settings.base_url,
            headers={
                "Authorization": f"Bearer {self._settings.api_key.get_secret_value()}"
            },
            timeout=self._settings.timeout_s,
        )

    @property
    def name(self) -> str:
        """The route name recorded on representations."""
        return "mistral_ocr"

    @property
    def version(self) -> str:
        """Normalization pin plus the settings fingerprint (D38): any model or
        option change creates new representations instead of replaying old ones."""
        version = self._settings.converter_version()
        if self._managed_pdf_profile is not None:
            return f"{version}:managed-page-order-v1"
        return version

    def provider_calls(self, *, mime: str) -> tuple[ProviderCallSpec, ...]:
        """The one OCR request a managed PDF conversion makes (D170).

        A convert service declares this to the worker, which commits the
        request's durable slot before the service runs this converter under
        ``capture_provider_calls``. Only the managed PDF profile bounds the
        conversion to one request; an unmanaged route may batch.
        """
        if self._managed_pdf_profile is None or mime != "application/pdf":
            raise ValueError("only a managed PDF OCR route has one bounded request")
        return (
            ProviderCallSpec(
                provider="mistral_ocr", model=self._settings.model, unit="page"
            ),
        )

    def convert_path(self, *, path: Path, mime: str) -> ConversionResult:
        """:meth:`convert` for a document on local disk (D147).

        A PDF over the provider's ceilings is sent in page batches read
        lazily from the file, so only one batch is in memory; anything that
        fits is read and sent whole, exactly as :meth:`convert` sends it.
        """
        if mime == "application/pdf" and pdf_source_has_body(source=path):
            pages = pdf_source_page_count(source=path)
            self._require_managed_bounds(size=pdf_source_size(source=path), pages=pages)
            if self._over_ceiling(size=pdf_source_size(source=path), pages=pages):
                return self._batched_pdf(source=path, source_pages=pages)
        if pdf_source_size(source=path) > self._settings.max_document_bytes:
            raise ConversionError(
                f"document of {pdf_source_size(source=path)} bytes exceeds the "
                f"configured mistral_ocr ceiling of {self._settings.max_document_bytes}"
            )
        return self.convert(content=path.read_bytes(), mime=mime)

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """OCR one document via `/v1/ocr` and normalize the full response.

        A PDF over the provider's byte or page ceiling is OCR'd in page
        batches and stitched in page order (D147); below both ceilings the
        request and the result are exactly the single-call ones.
        """
        source_pages = (
            pdf_page_count(content=content)
            if mime == "application/pdf" and has_pdf_body(content=content)
            else None
        )
        self._require_managed_bounds(size=len(content), pages=source_pages)
        if source_pages is not None and self._over_ceiling(
            size=len(content), pages=source_pages
        ):
            return self._batched_pdf(source=content, source_pages=source_pages)
        if len(content) > self._settings.max_document_bytes:
            raise ConversionError(
                f"document of {len(content)} bytes exceeds the configured "
                f"mistral_ocr ceiling of {self._settings.max_document_bytes}"
            )
        started_ns = time.monotonic_ns()
        raw = self._process(
            content=content,
            mime=mime,
            allow_empty_pages=source_pages is not None,
            bounded_pdf_pages=source_pages
            if self._managed_pdf_profile is not None
            else None,
        )
        latency_ms = (time.monotonic_ns() - started_ns) // 1_000_000
        usage = _usage(
            raw=raw,
            settings=self._settings,
            latency_ms=int(latency_ms),
            source_pages=source_pages,
        )
        if source_pages is not None:
            pages = raw.get("pages")
            indexes = (
                [page.get("index") for page in pages]
                if isinstance(pages, list)
                and all(isinstance(page, dict) for page in pages)
                else []
            )
            if not all(type(index) is int for index in indexes) or sorted(
                indexes
            ) != list(range(source_pages)):
                raise ConverterLaneError(
                    f"PDF OCR incomplete: expected {source_pages} source pages, "
                    f"received page indexes {indexes}",
                    usage_events=(ConverterUsageEvent(call_key="ocr", usage=usage),),
                    failed_call_keys=("ocr",),
                    retryable=False,
                )
            if self._managed_pdf_profile is not None:
                assert isinstance(pages, list)
                raw = {**raw, "pages": sorted(pages, key=lambda page: page["index"])}
        try:
            result = _normalize(
                raw=raw,
                settings=self._settings,
                source_is_image=mime.startswith("image/"),
                collect_pdf_text=self._managed_pdf_profile is not None,
            )
        except Exception as err:
            # the 200 was billed: carry the usage on the failure so every
            # attempt's spend reaches the ledger even when normalization breaks
            raise ProviderCallError(
                f"mistral ocr normalization failed after a billed call: {err}",
                usage=usage,
            ) from err
        return result.model_copy(
            update={"usage_events": (ConverterUsageEvent(call_key="ocr", usage=usage),)}
        )

    def _over_ceiling(self, *, size: int, pages: int) -> bool:
        """Whether one request could not carry this PDF."""
        return (
            size > self._settings.max_document_bytes
            or pages > self._settings.max_document_pages
        )

    def _require_managed_bounds(self, *, size: int, pages: int | None) -> None:
        profile = self._managed_pdf_profile
        if profile is not None and (
            size > profile.max_source_bytes
            or pages is None
            or pages > profile.max_pages
        ):
            raise ConversionError("d123_ocr_source_exceeds_request_profile")

    def _batched_pdf(self, *, source: PdfSource, source_pages: int) -> ConversionResult:
        """OCR a PDF over the provider's ceilings in page batches.

        Each batch is its own call; the pages come back numbered from zero,
        are renumbered from the batch's first page, and are folded into one
        response that is metered and normalized exactly like a single call.
        A failure after billed batches carries their usage.
        """
        settings = self._settings
        started_ns = time.monotonic_ns()
        merged: dict[str, Any] | None = None
        pages: list[dict[str, Any]] = []
        billed = 0
        totals: list[object] = []
        described: list[dict[str, Any]] = []

        def billed_usage() -> tuple[ConverterUsageEvent, ...]:
            usage = _usage(
                raw=merged or {},
                settings=settings,
                latency_ms=(time.monotonic_ns() - started_ns) // 1_000_000,
                source_pages=billed,
            )
            return (ConverterUsageEvent(call_key="ocr", usage=usage),)

        batches = pdf_page_batches(
            source=source,
            max_bytes=settings.max_document_bytes,
            max_pages=settings.max_document_pages,
        )
        try:
            for first, count, batch in batches:
                raw = self._process(
                    content=batch, mime="application/pdf", allow_empty_pages=True
                )
                billed += count
                batch_pages = raw.get("pages")
                indexes = (
                    [page.get("index") for page in batch_pages]
                    if isinstance(batch_pages, list)
                    and all(isinstance(page, dict) for page in batch_pages)
                    else []
                )
                if merged is None:
                    merged = raw
                if not all(type(index) is int for index in indexes) or sorted(
                    indexes
                ) != list(range(count)):
                    raise ConverterLaneError(
                        f"PDF OCR incomplete: expected {count} pages from the batch "
                        f"at page {first + 1}, received page indexes {indexes}",
                        usage_events=billed_usage(),
                        failed_call_keys=("ocr",),
                        retryable=False,
                    )
                assert isinstance(batch_pages, list)
                pages.extend(
                    {**page, "index": page["index"] + first}
                    for page in sorted(batch_pages, key=lambda page: page["index"])
                )
                totals.append(raw.get("usage_info"))
                described.append(
                    {
                        "first_page": first + 1,
                        "page_count": count,
                        **{key: value for key, value in raw.items() if key != "pages"},
                    }
                )
        except (ConversionError, MistralOcrProviderError, OSError) as err:
            # Splitting, its disk spool or a later call failed after earlier
            # batches were billed: their usage must still reach the ledger.
            if not billed:
                raise
            raise ConverterLaneError(
                f"PDF OCR stopped after {billed} of {source_pages} pages: {err}",
                usage_events=billed_usage(),
                failed_call_keys=("ocr",),
                retryable=not isinstance(err, ConversionError),
            ) from err
        finally:
            batches.close()
        assert merged is not None
        if billed != source_pages:
            raise ConverterLaneError(
                f"PDF OCR incomplete: expected {source_pages} source pages, "
                f"the batches covered {billed}",
                usage_events=billed_usage(),
                failed_call_keys=("ocr",),
                retryable=False,
            )
        # Every batch's own response metadata stays in the interchange asset.
        merged = {**merged, "pages": pages, "batches": described}
        if isinstance(merged.get("usage_info"), dict):
            # Diagnostic totals across every batch's response.
            merged["usage_info"] = {
                key: sum(
                    info[key]
                    for info in totals
                    if isinstance(info, dict) and type(info.get(key)) is int
                )
                if type(value) is int
                else value
                for key, value in merged["usage_info"].items()
            }
        usage = billed_usage()[0].usage
        try:
            result = _normalize(raw=merged, settings=settings, source_is_image=False)
        except Exception as err:
            raise ProviderCallError(
                f"mistral ocr normalization failed after billed calls: {err}",
                usage=usage,
            ) from err
        return result.model_copy(
            update={"usage_events": (ConverterUsageEvent(call_key="ocr", usage=usage),)}
        )

    def _process(
        self,
        *,
        content: bytes,
        mime: str,
        allow_empty_pages: bool = False,
        bounded_pdf_pages: int | None = None,
    ) -> dict[str, Any]:
        """One `/v1/ocr` call; 4xx is the input's fault, the rest retries."""
        encoded = base64.b64encode(content).decode("ascii")
        data_url = f"data:{mime};base64,{encoded}"
        document: dict[str, str] = (
            {"type": "image_url", "image_url": data_url}
            if mime.startswith("image/")
            else {"type": "document_url", "document_url": data_url}
        )
        payload: dict[str, object] = {
            "model": self._settings.model,
            "document": document,
            "include_image_base64": self._settings.include_images,
            "table_format": self._settings.table_format,
            "extract_header": self._settings.extract_headers_and_footers,
            "extract_footer": self._settings.extract_headers_and_footers,
            "confidence_scores_granularity": self._settings.confidence_granularity,
        }
        call = issue_provider_call(
            provider="mistral_ocr", model=self._settings.model, unit="page"
        )
        try:
            response = (
                self._bounded_pdf_response(
                    payload=payload,
                    pages=bounded_pdf_pages,
                    capture_error_accounting=call is not None,
                )
                if bounded_pdf_pages is not None
                else self._client.post("/v1/ocr", json=payload)
            )
        except httpx.HTTPError as err:
            raise MistralOcrProviderError(
                f"mistral ocr transport failure: {type(err).__name__}"
            ) from err
        accounting = None
        rejected_evidence = None
        if call is not None:
            try:
                accounting = provider_accounting_json(response)
            except ValueError:
                pass
        if call is not None and isinstance(accounting, dict):
            usage = accounting.get("usage_info")
            units = usage.get("pages_processed") if isinstance(usage, dict) else None
            native_id = ocr_native_id(body=accounting, response=response)
            model = accounting.get("model")
            if type(units) is int and units >= 0 and native_id is not None:
                try:
                    call.record(
                        native_id=native_id,
                        cost_usd=Decimal(0),
                        billable_units=units,
                        serving_model=model if isinstance(model, str) else None,
                    )
                except ProviderCostEvidenceRejected as error:
                    if response.status_code == 200:
                        raise
                    rejected_evidence = error
        if response.status_code != 200:
            # Bounded PDF errors may echo source text. Only report their status.
            detail = response.text[:300] if bounded_pdf_pages is None else ""
            if response.status_code in (400, 413, 422):
                raise ConversionError(
                    f"mistral ocr rejected the document deterministically "
                    f"(HTTP {response.status_code}): {detail}"
                ) from rejected_evidence
            raise MistralOcrProviderError(
                f"mistral ocr call failed (HTTP {response.status_code}): {detail}"
            ) from rejected_evidence
        try:
            decoded = response.json()
        except ValueError:
            if allow_empty_pages:
                return {"pages": None}
            raise
        if not isinstance(decoded, dict):
            if allow_empty_pages:
                return {"pages": None}
            raise MistralOcrProviderError("mistral ocr returned a non-object JSON body")
        pages = decoded.get("pages")
        if not allow_empty_pages and (
            not isinstance(pages, list)
            or not pages
            or not all(isinstance(page, dict) for page in pages)
        ):
            raise MistralOcrProviderError(
                "mistral ocr returned no usable pages for the document"
            )
        return decoded

    def _bounded_pdf_response(
        self, *, payload: dict[str, object], pages: int, capture_error_accounting: bool
    ) -> httpx.Response:
        """Keep the v4 response within the accepted work profile before decoding."""
        profile = self._managed_pdf_profile
        assert profile is not None
        started = time.monotonic()
        buffered = bytearray()
        with self._client.stream(
            "POST", "/v1/ocr", json=payload, headers={"Accept-Encoding": "identity"}
        ) as response:
            if response.status_code != 200 and not capture_error_accounting:
                return httpx.Response(response.status_code, content=b"")
            reason = None
            if (
                response.headers.get("content-encoding", "identity").lower()
                != "identity"
            ):
                reason = "d123_ocr_response_encoding"
            else:
                try:
                    for chunk in response.iter_bytes(chunk_size=65_536):
                        if len(buffered) + len(chunk) > profile.max_ocr_response_bytes:
                            reason = "d123_ocr_response_byte_limit"
                            break
                        if time.monotonic() - started > self._settings.timeout_s:
                            reason = "d123_ocr_response_time_limit"
                            break
                        buffered.extend(chunk)
                except httpx.HTTPError:
                    if response.status_code == 200:
                        raise
                    return httpx.Response(response.status_code, content=b"")
            if reason is None:
                return httpx.Response(
                    response.status_code,
                    content=bytes(buffered),
                    headers=[
                        (name, identity)
                        for name in _IDENTITY_HEADERS
                        for identity in response.headers.get_list(name)
                    ],
                )
            if response.status_code != 200:
                # Preserve the HTTP error and leave accounting unresolved when
                # a complete error envelope cannot fit within the profile.
                return httpx.Response(response.status_code, content=b"")
        elapsed_ms = int((time.monotonic() - started) * 1000)
        raise ConverterLaneError(
            reason,
            usage_events=(
                ConverterUsageEvent(
                    call_key="ocr",
                    usage=_usage(
                        raw={},
                        settings=self._settings,
                        latency_ms=elapsed_ms,
                        source_pages=pages,
                    ),
                ),
            ),
            failed_call_keys=("ocr",),
            retryable=False,
        )


_CORRELATION_HEADER = "mistral-correlation-id"
_IDENTITY_HEADERS = (_CORRELATION_HEADER, "x-request-id")


def ocr_native_id(
    *, body: Mapping[str, object], response: httpx.Response
) -> str | None:
    """The OCR request's native identity: its ``mistral-correlation-id`` header.

    Mistral OCR answers carry no ``x-request-id`` header and no body ``id``
    (probed 2026-12-05 with ``mistral-ocr-latest``); they carry
    ``mistral-correlation-id``. That header must hold exactly one non-empty
    value without a comma. An ``x-request-id`` header or a body ``id``, if a
    response carries one, must agree with it, or the identity is ambiguous and
    the provider-call slot stays unresolved.
    """
    identity = native_provider_id(
        body={}, response=response, header_name=_CORRELATION_HEADER
    )
    if identity is None:
        return None
    if any(value != identity for value in response.headers.get_list("x-request-id")):
        return None
    if "id" in body and body["id"] != identity:
        return None
    return identity


def _usage(
    *,
    raw: dict[str, Any],
    settings: MistralOcrSettings,
    latency_ms: int,
    source_pages: int | None = None,
) -> ProviderCallUsage:
    """Meter accepted PDF source pages; other routes use provider diagnostics."""
    info = raw.get("usage_info")
    if source_pages is not None:
        pages = source_pages
    elif isinstance(info, dict) and isinstance(info.get("pages_processed"), int):
        pages = info["pages_processed"]
    else:
        pages = len(raw.get("pages") or [])
    cost = settings.price_usd_per_1000_pages * Decimal(pages) / Decimal(1000)
    return ProviderCallUsage(
        model_name=str(raw.get("model") or settings.model),
        tokens_in=0,
        tokens_out=0,
        cost_usd=cost,
        latency_ms=max(0, latency_ms),
    )


def _normalize(
    *,
    raw: dict[str, Any],
    settings: MistralOcrSettings,
    source_is_image: bool,
    collect_pdf_text: bool = False,
) -> ConversionResult:
    """Fold one raw OCR response into the D65 envelope, disclosing every gap."""
    document_parts: list[str] = []
    ranges: list[DerivationRange] = []
    source_map: list[SourceMapEntry] = []
    assets: list[DerivedAsset] = []
    dimensions: list[PageDimensions] = []
    warnings: list[str] = []
    ocr_page_text: list[tuple[int, str]] = []
    offset = 0

    pages = [page for page in raw.get("pages", []) if isinstance(page, dict)]
    for position, page in enumerate(pages):
        number = int(page.get("index", position)) + 1
        dims = page.get("dimensions") or {}
        if dims.get("width") and dims.get("height"):
            dimensions.append(
                PageDimensions(
                    page=number,
                    width=dims["width"],
                    height=dims["height"],
                    dpi=dims.get("dpi"),
                )
            )

        page_assets = _image_assets(
            page=page,
            number=number,
            source_is_image=source_is_image,
            retain_images=settings.include_images,
            warnings=warnings,
        )
        assets.extend(asset for asset, _ in page_assets)
        link_map = {identifier: asset.name for asset, identifier in page_assets}
        body = _rewrite_asset_links(
            markdown=page.get("markdown") or "", link_map=link_map
        )

        confidence = _page_confidence(page=page)
        segments = _page_segments(page=page, body=body, last=position == len(pages) - 1)
        if collect_pdf_text and isinstance(page.get("markdown"), str):
            ocr_page_text.append((number, "".join(text for text, _ in segments)))
        if not segments and not source_is_image:
            segments = [
                (
                    f"## Page {number}\n\n[No visible text found by OCR]\n\n",
                    "pdf_page_status",
                )
            ]
        elif not segments:
            warnings.append(f"page {number} produced no text")
        page_start = offset
        markdown_start = offset
        for text, kind in segments:
            start = offset
            document_parts.append(text)
            offset += len(text)
            if kind == "ocr":
                markdown_start = start
            ranges.append(
                DerivationRange(
                    start=start,
                    end=offset,
                    derivation_kind=kind,
                    evidence_mode=(
                        "computed" if kind == "pdf_page_status" else "source_expression"
                    ),
                    confidence=confidence,
                )
            )
        if offset > page_start:
            source_map.append(
                SourceMapEntry(
                    start=page_start,
                    end=offset,
                    locators=(
                        _whole_source_locator(
                            number=number, source_is_image=source_is_image
                        ),
                    ),
                )
            )
        source_map.extend(
            _block_entries(
                page=page,
                body=body,
                link_map=link_map,
                number=number,
                markdown_start=markdown_start,
                source_is_image=source_is_image,
                warnings=warnings,
            )
        )

    if settings.keep_provider_response:
        assets.append(_interchange_asset(raw=raw))

    model = str(raw.get("model") or settings.model)
    return ConversionResult(
        document_md="".join(document_parts),
        manifest=ConverterManifest(
            components=(
                ManifestComponent(
                    name="mistral-ocr", version=model, execution="provider:mistral"
                ),
            ),
            coverage=ConversionCoverage(
                policy=(
                    "all-pages"
                    f":{settings.table_format}-tables"
                    f":{settings.confidence_granularity}-confidence"
                ),
                complete=not warnings,
                gaps=tuple(warnings),
            ),
            derivation_ranges=tuple(ranges),
            page_dimensions=tuple(dimensions),
        ),
        source_map=tuple(source_map) if source_map else None,
        derived_assets=tuple(assets),
        warnings=tuple(warnings),
        ocr_page_text=tuple(ocr_page_text) if collect_pdf_text else None,
    )


def _rewrite_asset_links(*, markdown: str, link_map: dict[str, str]) -> str:
    """Point the provider's relative image links at the stored asset paths.

    Mistral markdown references embedded images by their bare id
    (``![…](img-0.jpeg)``); the bytes land under ``media/<asset name>``, so
    the reading must link there or every figure renders broken.
    """
    for identifier, asset_name in link_map.items():
        markdown = markdown.replace(f"]({identifier})", f"](media/{asset_name})")
    return markdown


def _page_segments(
    *, page: dict[str, Any], body: str, last: bool
) -> list[tuple[str, str]]:
    """Order one page's testimony: header, body, footer — each its own label."""
    segments: list[tuple[str, str]] = []
    header = (page.get("header") or "").strip()
    if header:
        segments.append((header + "\n\n", "page_header"))
    stripped = body.rstrip()
    if stripped:
        segments.append((stripped + "\n", "ocr"))
    footer = (page.get("footer") or "").strip()
    if footer:
        segments.append(("\n" + footer + "\n", "page_footer"))
    if segments and not last:
        text, kind = segments[-1]
        segments[-1] = (text + "\n", kind)
    return segments


def _page_confidence(*, page: dict[str, Any]) -> float | None:
    """The provider's page-average score, clamped to the schema's [0, 1]."""
    scores = page.get("confidence_scores")
    if not isinstance(scores, dict):
        return None
    value = scores.get("average_page_confidence_score")
    if not isinstance(value, (int, float)):
        return None
    return min(1.0, max(0.0, float(value)))


def _whole_source_locator(*, number: int, source_is_image: bool) -> SourceLocator:
    """The page-grain locator: a page for PDFs, the whole image for scans."""
    if source_is_image:
        return ImageRegionLocator(region=_WHOLE_IMAGE, precision="image")
    return PageLocator(page=number, precision="page")


def _region_locator(
    *, number: int, region: NormalizedRegion | None, source_is_image: bool
) -> SourceLocator:
    """A region-grain locator honest about its precision and coordinate space."""
    if source_is_image:
        if region is None:
            return ImageRegionLocator(region=_WHOLE_IMAGE, precision="image")
        return ImageRegionLocator(region=region, precision="region")
    if region is None:
        return PageLocator(page=number, precision="page")
    return PageLocator(page=number, bbox=region, precision="region")


def _block_entries(
    *,
    page: dict[str, Any],
    body: str,
    link_map: dict[str, str],
    number: int,
    markdown_start: int,
    source_is_image: bool,
    warnings: list[str],
) -> list[SourceMapEntry]:
    """Typed layout regions become region-grain source-map entries.

    Anchoring walks the body with a cursor in block (reading) order so
    repeated text — form labels, repeated headings — maps each occurrence to
    its own region instead of piling every bbox onto the first match.
    """
    entries: list[SourceMapEntry] = []
    unanchored = 0
    cursor = 0
    for block in page.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        content = _rewrite_asset_links(
            markdown=str(block.get("content") or ""), link_map=link_map
        )
        if not content:
            unanchored += 1
            continue
        found = body.find(content, cursor)
        if found < 0:
            found = body.find(content)
        if found < 0:
            unanchored += 1
            continue
        if found >= cursor:
            cursor = found + len(content)
        region = _region(page=page, item=block)
        entries.append(
            SourceMapEntry(
                start=markdown_start + found,
                end=markdown_start + found + len(content),
                locators=(
                    _region_locator(
                        number=number, region=region, source_is_image=source_is_image
                    ),
                ),
                region_kind=str(block.get("type") or "text"),
            )
        )
    if unanchored:
        warnings.append(
            f"page {number}: {unanchored} layout block(s) could not be "
            "anchored in the page markdown"
        )
    return entries


def _region(*, page: dict[str, Any], item: dict[str, Any]) -> NormalizedRegion | None:
    """Pixel bbox → normalized unit-square region; degrade to None honestly."""
    dims = page.get("dimensions") or {}
    width, height = dims.get("width"), dims.get("height")
    coords = tuple(
        item.get(key)
        for key in ("top_left_x", "top_left_y", "bottom_right_x", "bottom_right_y")
    )
    if not width or not height or any(c is None for c in coords):
        return None
    x0, y0, x1, y1 = (float(c) for c in coords)  # type: ignore[arg-type]
    x0, y0 = max(0.0, min(x0, width)), max(0.0, min(y0, height))
    x1, y1 = max(0.0, min(x1, width)), max(0.0, min(y1, height))
    if x1 <= x0 or y1 <= y0:
        return None
    return NormalizedRegion(
        x=x0 / width, y=y0 / height, w=(x1 - x0) / width, h=(y1 - y0) / height
    )


def _image_assets(
    *,
    page: dict[str, Any],
    number: int,
    source_is_image: bool,
    retain_images: bool,
    warnings: list[str],
) -> list[tuple[DerivedAsset, str]]:
    """Embedded images become located, captioned `media/` assets.

    Returns each asset with the provider's raw identifier so the caller can
    rewrite markdown links from the identifier to the stored asset path.
    Figures that cannot be stored — retention disabled, or the provider sent
    no bytes — become disclosed gaps, never silent omissions.
    """
    assets: list[tuple[DerivedAsset, str]] = []
    for position, image in enumerate(page.get("images") or []):
        if not isinstance(image, dict):
            continue
        identifier = str(image.get("id") or f"img-{position}")
        if not retain_images:
            warnings.append(
                f"page {number} image {identifier!r} not retained "
                "(include_images disabled)"
            )
            continue
        encoded = image.get("image_base64") or ""
        if encoded.startswith("data:"):
            encoded = encoded.split(",", 1)[-1]
        try:
            decoded = base64.b64decode(encoded, validate=True) if encoded else b""
        except ValueError:
            decoded = b""
        if not decoded:
            warnings.append(f"page {number} image {identifier!r} had no bytes")
            continue
        region = _region(page=page, item=image)
        annotation = image.get("image_annotation")
        assets.append(
            (
                DerivedAsset(
                    name=f"pages/p{number:04d}/{_safe_asset_segment(identifier)}",
                    kind="embedded_image",
                    media_type=_image_media_type(identifier=identifier),
                    content=decoded,
                    locators=(
                        _region_locator(
                            number=number,
                            region=region,
                            source_is_image=source_is_image,
                        ),
                    ),
                    description=str(annotation) if annotation else None,
                ),
                identifier,
            )
        )
    return assets


def _interchange_asset(*, raw: dict[str, Any]) -> DerivedAsset:
    """The raw response as interchange, minus image payloads stored first-class."""
    slim = json.loads(json.dumps(raw))
    for page in slim.get("pages", []):
        if isinstance(page, dict):
            for image in page.get("images") or []:
                if isinstance(image, dict):
                    image.pop("image_base64", None)
    return DerivedAsset(
        name=_INTERCHANGE_ASSET_NAME,
        kind="provider_response",
        media_type="application/json",
        content=json.dumps(slim, indent=2, sort_keys=True).encode("utf-8"),
    )


def _safe_asset_segment(identifier: str) -> str:
    """One provider identifier as a safe AssetName path segment."""
    cleaned = _UNSAFE_ASSET_CHARS.sub("-", identifier).strip(".-")
    return cleaned or "asset"


def _image_media_type(*, identifier: str) -> str:
    """Best-effort media type from the provider's image id extension."""
    lowered = identifier.lower()
    if lowered.endswith(".png"):
        return "image/png"
    if lowered.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    return "application/octet-stream"
