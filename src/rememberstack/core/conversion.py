"""The D38 conversion router: raw bytes → Markdown, one pluggable route per MIME.

The router is the per-deployment routing table; converters are interchangeable
implementations of one protocol. The route taken and the converter's identity
are recorded on every representation (D65), so a converter change is always a
version bump, never a silent difference.
"""

from collections.abc import Mapping
import shutil
from typing import Final
from typing import Literal
from typing import Protocol
from typing import runtime_checkable

from rememberstack.core.format_registry import stock_route_names
from rememberstack.model import ConversionCoverage
from rememberstack.model import ConversionError
from rememberstack.model import ConversionResult
from rememberstack.model import ConverterManifest
from rememberstack.model import ConverterUsageEvent
from rememberstack.model import DerivationRange
from rememberstack.model import FileHints
from rememberstack.model import ManifestComponent
from rememberstack.model import UnroutableMimeError
from rememberstack.model.route_custody import ProviderCallCustody
from rememberstack.model.route_custody import ProviderCallSpec
from rememberstack.model.route_custody import VerifiedConversion
from rememberstack.model.route_custody import VerifiedPageCount

PASSTHROUGH_CONVERTER_VERSION: Final = "passthrough-2026.09-bom"
"""Pins the passthrough route's behavior: strict UTF-8 decode, no rewriting,
D65 envelope emission (manifest + total labeling). A contract change here
must bump this so replay never reuses artifacts from the old shape."""

STOCK_CONVERSION_ROUTE_NAMES: Final[dict[str, str]] = stock_route_names(
    libreoffice_available=shutil.which("soffice") is not None
)
"""The engine's default MIME → converter-name table (D138 §3/§4).

Derived from the format registry: every stored MIME of a family whose
converter ships in this build routes to it — ``text`` for Markdown, plain
text, code, configuration and logs; ``markitdown`` for HTML and EPUB;
``office`` for Word documents and presentations; ``spreadsheet``, ``table``
and ``dataset`` profiles for workbooks, delimited files and datasets; ``pdf``,
``email`` and ``notebook``; ``card`` for images, media, archives and
unrecognized bytes. PDF requires an OCR provider: without its key the route
is omitted and uploads park. The formats LibreOffice converts first (doc,
odt, rtf, ppt, odp, ods) route only where its ``soffice`` is on the PATH.
A deployment's conversion-route setting adds
or overrides entries on top of this table; MIME types no route accepts (the
LibreOffice formats without LibreOffice) are stored and parked as
``no_route`` until one does.
"""


@runtime_checkable
class Converter(Protocol):
    """One conversion route: raw bytes of a supported MIME type → Markdown."""

    @property
    def name(self) -> str:
        """The route name recorded on representations (e.g. ``markitdown``)."""
        ...

    @property
    def version(self) -> str:
        """The converter version (D38): a bump creates new representations."""
        ...

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Produce the Markdown reading; raise ``ConversionError`` on bad input."""
        ...


class LaneCheckpointStore(Protocol):
    """Durable private storage for one successful conversion-lane result.

    Keys are the lane name plus that lane's configuration fingerprint.
    Implementations must not publish these objects as search authority.
    """

    def load(self, *, lane: str, fingerprint: str) -> bytes | None:
        """Return the checkpoint payload, or None when it has not been saved."""
        ...

    def save(self, *, lane: str, fingerprint: str, payload: bytes) -> None:
        """Persist one successful lane result; an occupied key is a no-op."""
        ...


@runtime_checkable
class LaneUsageRecorder(Protocol):
    """Records one billed conversion-lane attempt under the worker's meter.

    The convert worker passes this into a lane-checkpoint converter so spend is
    attributed before a successful result becomes reusable. Raising here must
    not mark that lane's checkpoint reusable. Cached lanes must not be recorded
    again. A crash after the provider returns and before this call can still
    repeat a paid call; that is not exactly-once.
    """

    def record(self, *, event: ConverterUsageEvent, outcome: str = "ok") -> None:
        """Persist this attempt's usage under the existing per-attempt meter."""
        ...


@runtime_checkable
class LaneCheckpointConverter(Protocol):
    """A converter that can reuse successful lane output across retries."""

    accepts_lane_checkpoints: bool

    @property
    def name(self) -> str:
        """The route name recorded on representations."""
        ...

    @property
    def version(self) -> str:
        """The converter version (D38): a bump creates new representations."""
        ...

    def convert(
        self,
        *,
        content: bytes,
        mime: str,
        checkpoints: LaneCheckpointStore | None = None,
        record_usage: LaneUsageRecorder | None = None,
    ) -> ConversionResult:
        """Produce the Markdown reading, reusing checkpoints when provided."""
        ...


@runtime_checkable
class FileHintConverter(Protocol):
    """A converter that also reads the file's name and source path (D138).

    The convert worker passes the version's D134 file name and source path
    to such a route; every other route receives only bytes and MIME.
    """

    accepts_file_hints: bool

    @property
    def name(self) -> str:
        """The route name recorded on representations."""
        ...

    @property
    def version(self) -> str:
        """The converter version (D38): a bump creates new representations."""
        ...

    def convert(
        self, *, content: bytes, mime: str, hints: FileHints | None = None
    ) -> ConversionResult:
        """Produce the Markdown reading, naming the file when hints are given."""
        ...


@runtime_checkable
class UrlConverter(Protocol):
    """A converter that reads its input itself, from a short-lived URL (D147).

    When the raw store can lend objects by pre-signed URL, the convert worker
    hands such a route the URL, the size and the MIME type instead of
    reading the bytes; it still writes the artifacts and records the result.
    Every other route, and every store that cannot presign, keeps the bytes
    path. Usage the route incurs travels in ``ConversionResult.usage_events``.
    """

    accepts_url: bool
    #: Lifetime of the URL the worker signs for this route, in seconds; long
    #: enough for the route's whole call.
    url_ttl_s: int

    @property
    def name(self) -> str:
        """The route name recorded on representations."""
        ...

    @property
    def version(self) -> str:
        """The converter version (D38): a bump creates new representations."""
        ...

    def convert_from_url(
        self, *, url: str, size: int, mime: str, hints: FileHints
    ) -> ConversionResult:
        """Produce the Markdown reading of the object behind ``url``."""
        ...


@runtime_checkable
class PageCountingConverter(Protocol):
    """A paged route that counts its source's pages without converting it.

    A metered deployment records a PDF's page count before any OCR call, so
    the control plane can hold the charge first (D139). Counting reads only
    the page tree, never a text layer.
    """

    def count_pages(self, *, content: bytes) -> int:
        """The source's structural page count; raise ``ConversionError`` if unreadable."""
        ...


@runtime_checkable
class UrlPageCountingConverter(Protocol):
    """A paged URL route (D147) that counts its source's pages from the URL.

    The by-URL counterpart of :class:`PageCountingConverter`: the convert
    worker never reads the object, so the route fetches it to count.
    """

    def count_pages_from_url(self, *, url: str, size: int) -> int:
        """The structural page count of the object behind ``url``."""
        ...


@runtime_checkable
class VerifiedUrlConverter(Protocol):
    """A by-URL route a metered v4 deployment may use (D170).

    A metered deployment with a PDF token profile measures and bills exact
    bytes, so it never takes a route's word for which object it read. Such a
    route returns the byte length and SHA-256 of the object it read with every
    answer, and the convert worker compares them with the source version's
    recorded size and content hash (``d123_canonical_source_changed`` on a
    mismatch). ``sha256`` is that recorded hash, so the route can refuse a
    different object before any provider request.

    ``provider_calls`` declares every paid request one conversion of ``mime``
    may make. Under provider-cost custody the worker commits a durable slot
    for each before calling ``convert_verified`` and passes them as
    ``custody``. The route runs its adapters under
    :func:`~rememberstack.model.route_custody.capture_provider_calls` with
    ``custody.grants`` (refusing any request without a grant) and reports
    their evidence through ``custody.report`` before it returns or raises,
    including ``unused`` for grants it never sent, for example when it refuses
    before running. ``custody`` is None when the attempt has no provider-cost
    custody; the route then runs without a capture scope. A provider-free
    route (text, cards) declares no requests.
    """

    accepts_verified_url: bool
    #: Lifetime of the URL the worker signs for this route, in seconds.
    url_ttl_s: int

    @property
    def name(self) -> str:
        """The route name recorded on representations."""
        ...

    @property
    def version(self) -> str:
        """The converter version (D38): a bump creates new representations."""
        ...

    def provider_calls(self, *, mime: str) -> tuple[ProviderCallSpec, ...]:
        """Every paid provider request one conversion of ``mime`` may make."""
        ...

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
        """Read and convert the object behind ``url``; return what was read."""
        ...


@runtime_checkable
class VerifiedUrlPageCounter(Protocol):
    """A paged by-URL route that counts pages and proves what it read (D170).

    Counting reads only the page tree and never calls a provider.
    """

    def count_pages_verified(
        self, *, url: str, size: int, sha256: str
    ) -> VerifiedPageCount:
        """The structural page count of the object behind ``url``."""
        ...


class ConversionRouter:
    """Route an input MIME type to its configured converter (D38 routing table)."""

    def __init__(self, *, routes: Mapping[str, Converter]) -> None:
        """Bind the deployment's MIME → converter table."""
        self._routes = dict(routes)

    def converter_for(self, *, mime: str) -> Converter:
        """Return the route for a MIME type; an unrouted type is a typed error."""
        converter = self._routes.get(mime)
        if converter is None:
            raise UnroutableMimeError(f"no conversion route accepts mime {mime!r}")
        return converter


class MarkdownPassthroughConverter:
    """The identity route for inputs that already are Markdown or plain text."""

    @property
    def name(self) -> str:
        """The route name recorded on representations."""
        return "passthrough"

    @property
    def version(self) -> str:
        """The pinned passthrough behavior version."""
        return PASSTHROUGH_CONVERTER_VERSION

    def convert(self, *, content: bytes, mime: str) -> ConversionResult:
        """Decode the bytes as UTF-8 text; undecodable input is a typed failure."""
        try:
            document_md = content.decode("utf-8-sig")
        except UnicodeDecodeError as err:
            raise ConversionError(
                f"input declared {mime!r} is not valid UTF-8 text"
            ) from err
        return ConversionResult(
            document_md=document_md,
            manifest=ConverterManifest(
                components=(
                    ManifestComponent(
                        name="passthrough",
                        version=PASSTHROUGH_CONVERTER_VERSION,
                        execution="library-local",
                    ),
                ),
                coverage=ConversionCoverage(policy="identity-full-text", complete=True),
                derivation_ranges=entire_document_labeling(
                    document_md=document_md,
                    derivation_kind="passthrough",
                    evidence_mode="source_expression",
                ),
            ),
        )


def entire_document_labeling(
    *,
    document_md: str,
    derivation_kind: str,
    evidence_mode: Literal[
        "source_expression", "computed", "model_observation", "model_interpretation"
    ],
) -> tuple[DerivationRange, ...]:
    """Label the whole output as one range — labeling is total, even for text (§5)."""
    if not document_md:
        return ()
    return (
        DerivationRange(
            start=0,
            end=len(document_md),
            derivation_kind=derivation_kind,
            evidence_mode=evidence_mode,
        ),
    )
