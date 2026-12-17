"""Large-file uploads through the host's multipart routes (D183).

A body over :data:`MAX_SINGLE_REQUEST_BYTES` is not sent as one
``POST /ingest``. The client starts the host's large-file upload
(``POST /uploads``), sends the parts straight to storage with the pre-signed
URLs it answers, at most :data:`PARTS_IN_FLIGHT` at once, and completes the
upload (``POST /uploads/{upload_id}/complete``), which registers the file and
answers exactly as ``POST /ingest`` does. After a successful start, any
failure or cancellation stops the part requests and sends one
``DELETE /uploads/{upload_id}``.

Only two kinds of request are repeated: a part after a temporary failure
(storage replaces a part number's earlier bytes), and the complete after
``429`` or an unknown outcome (the host registers only the object its upload
ID names). The binding rules are ``plan/designs/large_file_client_upload_design.md``.

A pre-signed part URL is a credential for writing that part: it never appears
in an exception, and part requests never carry the API's ``Authorization``.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Sequence
from concurrent.futures import as_completed
from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
import math
from pathlib import Path
import re
import threading
import time
from typing import Final
from typing import Protocol
from urllib.parse import quote
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel
from pydantic import Field
from pydantic import StrictInt
from pydantic import StrictStr
from pydantic import ValidationError

from remember.errors import MemoryApiError
from remember.errors import RateLimited
from remember.models import IngestedVersion
from remember.models import ProcessingLevel

#: The largest body either client sends in one request: remember.dev's
#: request cap (its engine cap and Cloudflare's 100 MB proxy limit).
MAX_SINGLE_REQUEST_BYTES: Final = 100_000_000
#: Parts in flight at once; each is held in memory while it is sent.
PARTS_IN_FLIGHT: Final = 4

_PART_ATTEMPTS: Final = 5
_PART_RETRY_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504, 524})
_PART_MAX_WAIT_S: Final = 60.0
_SLICE_BYTES: Final = 1024 * 1024
#: Complete attempts stop this long after the first one.
_COMPLETE_BUDGET_S: Final = 30 * 60.0
_COMPLETE_RATE_LIMIT_WAIT_S: Final = 5.0
_COMPLETE_RATE_LIMIT_MIN_WAIT_S: Final = 1.0
_COMPLETE_RATE_LIMIT_MAX_WAIT_S: Final = 60.0
#: Statuses after which the complete's outcome is unknown (0: no response).
_COMPLETE_UNKNOWN_STATUSES: Final = frozenset({0, 502, 503, 504, 524})
_COMPLETE_UNKNOWN_RETRIES: Final = 4
_ABORT_TIMEOUT_S: Final = 30.0
_LOOPBACK_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})
#: An upload ID is one path segment of unreserved characters.
_UPLOAD_ID: Final = re.compile(r"[A-Za-z0-9._~-]+")

# The clock and waits of the retry loops (replaced in tests).
_clock = time.monotonic
_sleep = time.sleep


def _wait(event: threading.Event, seconds: float) -> bool:
    """Wait ``seconds`` unless ``event`` is set first; whether it was set."""
    return event.wait(seconds)


class _Send(Protocol):
    """The SDK's single send to the deployment's API (``MemoryClient._send``)."""

    def __call__(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        timeout_s: float | None = None,
    ) -> httpx.Response:
        """Send one request to the API base URL with the SDK's credential."""
        ...


class _Decoded(Protocol):
    """The SDK's error mapping and JSON decoding (``MemoryClient._decoded``)."""

    def __call__(self, response: httpx.Response, *, method: str, path: str) -> object:
        """Raise the SDK's typed error for a failure, or return the JSON body."""
        ...


class _StartedPart(BaseModel):
    """Where to send one part."""

    part_number: StrictInt
    url: StrictStr


class _Started(BaseModel):
    """The host's answer to ``POST /uploads``, after its upload ID."""

    part_size: StrictInt = Field(gt=0)
    parts: list[_StartedPart]
    processing: ProcessingLevel | None = None


@dataclass(frozen=True)
class FileSource:
    """A file on disk, read one part at a time."""

    path: Path
    size: int

    def read(self, *, offset: int, length: int) -> bytes:
        """Read one part; a short read means the file changed."""
        with self.path.open("rb") as file:
            file.seek(offset)
            data = file.read(length)
        if len(data) != length:
            raise OSError(
                f"{self.path} changed while it was being uploaded; nothing was stored"
            )
        return data

    def check_unchanged(self) -> None:
        """Refuse to complete a file whose size changed during the upload."""
        if self.path.stat().st_size != self.size:
            raise OSError(
                f"{self.path} changed while it was being uploaded; nothing was stored"
            )


@dataclass(frozen=True)
class BytesSource:
    """Bytes the caller passed, sliced one part at a time."""

    content: bytes

    @property
    def size(self) -> int:
        """The body's length."""
        return len(self.content)

    def read(self, *, offset: int, length: int) -> bytes:
        """Slice one part."""
        return self.content[offset : offset + length]

    def check_unchanged(self) -> None:
        """Bytes cannot change."""


class _Cancelled(Exception):
    """Another part failed or the call was interrupted; stop sending."""


def upload_large_file(
    *,
    send: _Send,
    decoded: _Decoded,
    validate: Callable[[object], IngestedVersion],
    storage: httpx.Client,
    source: FileSource | BytesSource,
    mime: str,
    filename: str,
    title: str | None,
    source_path: str | None,
    allow_forgotten: bool,
    processing: ProcessingLevel | None = None,
    unsupported: Sequence[str],
    on_progress: Callable[[int, int], None] | None,
) -> IngestedVersion | None:
    """Send ``source`` through the host's large-file upload.

    Returns the complete's JSON answer (an ``IngestedVersion``), or ``None``
    when the deployment has no large-file upload, so the caller sends one
    ``POST /ingest`` (or ``POST /ingest/with-processing``) instead.
    ``unsupported`` names the options the call set that the upload cannot
    carry; on a host that has the upload, the call is refused with
    ``ValueError`` after the upload it started is aborted.
    """
    answer = _start(
        send=send, decoded=decoded, size=source.size, mime=mime, processing=processing
    )
    if answer is None:
        return None
    payload, status = answer
    upload_path = f"/uploads/{quote(_upload_id(payload, status=status), safe='')}"
    try:
        started = _started(payload, status=status, size=source.size)
        if processing is not None and started.processing != processing:
            raise MemoryApiError(
                status_code=status,
                code="processing_level_unconfirmed",
                detail=(
                    f"POST /uploads did not confirm requested processing level"
                    f" {processing!r}; the upload was aborted and nothing was stored."
                ),
                retryable=False,
            )
        if unsupported:
            raise ValueError(
                "Files over 100,000,000 bytes are sent with the large-file upload,"
                " which records the filename, title, source path and MIME type"
                f" only; it cannot carry {', '.join(unsupported)}. Send the file"
                " without them"
                + (
                    ", then add the tags with `remember documents tag <doc_id>"
                    " --add <tag>` (update_document_tags(add=...))."
                    if "tags" in unsupported
                    else "."
                )
            )
        if on_progress is not None:
            on_progress(0, source.size)
        etags = _send_parts(
            storage=storage, source=source, started=started, on_progress=on_progress
        )
        source.check_unchanged()
        body: dict[str, object] = {
            "parts": [
                {"part_number": number, "etag": etags[number]}
                for number in sorted(etags)
            ],
            "filename": filename,
        }
        if title is not None:
            body["title"] = title
        if source_path is not None:
            body["source_path"] = source_path
        if allow_forgotten:
            body["allow_forgotten"] = True
        # Only a missing start route can signal fallback to a single POST.
        return validate(
            _complete(send=send, decoded=decoded, path=upload_path, body=body)
        )
    except BaseException as error:
        _abort(send=send, path=upload_path, error=error)
        raise


def _start(
    *,
    send: _Send,
    decoded: _Decoded,
    size: int,
    mime: str,
    processing: ProcessingLevel | None = None,
) -> tuple[object, int] | None:
    """Start the upload once: its answer and status, or ``None`` without the route."""
    body: dict[str, object] = {"size": size, "mime": mime}
    if processing is not None:
        body["processing"] = processing
    response = send("POST", "/uploads", json=body)
    if response.status_code == 404 and _no_such_route(response):
        # The engine's own 404 for an unknown route: a self-hosted engine,
        # which takes any size in one request. Any other 404 is raised.
        return None
    return decoded(response, method="POST", path="/uploads"), response.status_code


def _no_such_route(response: httpx.Response) -> bool:
    """Whether a 404 is exactly the engine's answer for a route it lacks."""
    try:
        return response.json() == {"detail": "Not Found"}
    except ValueError:
        return False


def _invalid_start(status: int) -> MemoryApiError:
    """A start answer the client cannot use; never quotes a part URL."""
    return MemoryApiError(
        status_code=status, detail="POST /uploads returned an invalid answer"
    )


def _upload_id(payload: object, *, status: int) -> str:
    """The answer's upload ID, one path segment other than ``.`` and ``..``."""
    upload_id = payload.get("upload_id") if isinstance(payload, dict) else None
    if (
        not isinstance(upload_id, str)
        or not _UPLOAD_ID.fullmatch(upload_id)
        or upload_id in {".", ".."}
    ):
        raise _invalid_start(status)
    return upload_id


def _started(payload: object, *, status: int, size: int) -> _Started:
    """The parts, which must cover the file exactly once at safe URLs."""
    try:
        started = _Started.model_validate(payload)
    except ValidationError:
        # Not chained: the validation error quotes the input's part URLs.
        raise _invalid_start(status) from None
    count = math.ceil(size / started.part_size)
    if len(started.parts) != count or not all(
        part.part_number == number and _storage_url(part.url)
        for number, part in enumerate(started.parts, 1)
    ):
        raise _invalid_start(status)
    return started


def _storage_url(url: str) -> bool:
    """Absolute, no user information, https or http on a loopback host."""
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        return False
    if not hostname or parts.username is not None or parts.password is not None:
        return False
    return parts.scheme == "https" or (
        parts.scheme == "http" and hostname in _LOOPBACK_HOSTS
    )


# HTTPX logs the full request URL at INFO. Each dedicated upload worker
# holds only its current URL, which disappears when the worker exits.
_part_worker = threading.local()


def _safe_http_log(record: logging.LogRecord) -> bool:
    """Suppress only HTTPX request lines containing this worker's signed URL."""
    url = getattr(_part_worker, "url", None)
    return url is None or url not in (record.args or ())


def _send_parts(
    *,
    storage: httpx.Client,
    source: FileSource | BytesSource,
    started: _Started,
    on_progress: Callable[[int, int], None] | None,
) -> dict[int, str]:
    """Store every part, at most :data:`PARTS_IN_FLIGHT` at once; their ETags."""
    cancelled = threading.Event()
    count = len(started.parts)
    etags: dict[int, str] = {}
    stored = 0
    executor = ThreadPoolExecutor(
        max_workers=PARTS_IN_FLIGHT, thread_name_prefix="remember-upload"
    )
    futures: dict[Future[str], tuple[int, int]] = {}
    # addFilter deduplicates this single function. Never remove another
    # upload's protection while its worker is logging a signed request.
    logging.getLogger("httpx").addFilter(_safe_http_log)
    try:
        for part in started.parts:
            offset = (part.part_number - 1) * started.part_size
            length = min(started.part_size, source.size - offset)
            future = executor.submit(
                _send_part,
                storage=storage,
                source=source,
                url=part.url,
                number=part.part_number,
                count=count,
                offset=offset,
                length=length,
                cancelled=cancelled,
            )
            futures[future] = (part.part_number, length)
        for future in as_completed(futures):
            number, length = futures[future]
            etags[number] = future.result()
            stored += length
            if on_progress is not None:
                on_progress(stored, source.size)
    except BaseException:
        # Stop the parts in flight (each within one slice) and the queued
        # ones, so none lands after the abort.
        cancelled.set()
        for future in futures:
            future.cancel()
        raise
    finally:
        executor.shutdown(wait=True)
    return etags


def _send_part(
    *,
    storage: httpx.Client,
    source: FileSource | BytesSource,
    url: str,
    number: int,
    count: int,
    offset: int,
    length: int,
    cancelled: threading.Event,
) -> str:
    """``PUT`` one part, repeating only temporary failures; its ETag."""
    if cancelled.is_set():
        raise _Cancelled()
    data = source.read(offset=offset, length=length)
    _part_worker.url = httpx.URL(url)
    host = urlsplit(url).hostname or "storage"
    for attempt in range(1, _PART_ATTEMPTS + 1):
        if cancelled.is_set():
            raise _Cancelled()
        status = 0
        wait: float | None = None
        try:
            response = storage.put(
                url,
                content=_slices(data, cancelled=cancelled),
                headers={"Content-Length": str(length)},
            )
        except httpx.TransportError as error:
            cause = type(error).__name__
        else:
            status = response.status_code
            if response.is_success:
                etag = response.headers.get("ETag")
                if not etag:
                    raise _part_failed(
                        number=number,
                        count=count,
                        host=host,
                        status=status,
                        cause="no ETag in the answer",
                    )
                return etag
            cause = f"HTTP {status}"
            if status not in _PART_RETRY_STATUSES:
                raise _part_failed(
                    number=number, count=count, host=host, status=status, cause=cause
                )
            wait = _retry_after(response)
        if attempt == _PART_ATTEMPTS:
            raise _part_failed(
                number=number, count=count, host=host, status=status, cause=cause
            )
        delay = wait if wait is not None else float(2 ** (attempt - 1))
        if _wait(cancelled, min(delay, _PART_MAX_WAIT_S)):
            raise _Cancelled()
    raise AssertionError("unreachable")  # pragma: no cover


def _slices(data: bytes, *, cancelled: threading.Event) -> Iterator[bytes]:
    """The part's bytes in 1 MiB slices, stopping once the upload is cancelled."""
    view = memoryview(data)
    for start in range(0, len(view), _SLICE_BYTES):
        if cancelled.is_set():
            raise _Cancelled()
        yield bytes(view[start : start + _SLICE_BYTES])


def _part_failed(
    *, number: int, count: int, host: str, status: int, cause: str
) -> MemoryApiError:
    """A part that could not be stored; never names its pre-signed URL."""
    return MemoryApiError(
        status_code=status,
        code="upload_part_failed",
        detail=(
            f"Part {number} of {count} could not be stored at {host} ({cause})."
            " The upload was aborted; nothing was stored."
        ),
        retryable=False,
    )


def _retry_after(response: httpx.Response) -> float | None:
    """A ``Retry-After`` in seconds, when the answer gives one."""
    value = response.headers.get("Retry-After", "").strip()
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _complete(
    *, send: _Send, decoded: _Decoded, path: str, body: dict[str, object]
) -> object:
    """Complete the upload, repeating it only after ``429`` or an unknown outcome."""
    complete_path = f"{path}/complete"
    give_up_at = _clock() + _COMPLETE_BUDGET_S
    unknown = 0
    last_unknown: MemoryApiError | None = None
    while True:
        try:
            response = send("POST", complete_path, json=body)
            return decoded(response, method="POST", path=complete_path)
        except RateLimited as error:
            last: MemoryApiError = error
            asked = error.retry_after
            wait = (
                asked
                if asked is not None and math.isfinite(asked) and asked >= 0
                else _COMPLETE_RATE_LIMIT_WAIT_S
            )
            wait = min(
                max(wait, _COMPLETE_RATE_LIMIT_MIN_WAIT_S),
                _COMPLETE_RATE_LIMIT_MAX_WAIT_S,
            )
        except MemoryApiError as error:
            if error.status_code not in _COMPLETE_UNKNOWN_STATUSES or (
                # A D165 storage outage the host says not to repeat.
                error.status_code == 503 and error.retryable is False
            ):
                raise
            last = last_unknown = error
            if unknown == _COMPLETE_UNKNOWN_RETRIES:
                raise _outcome_unknown(error) from error
            unknown += 1
            wait = float(2**unknown)
        if _clock() + wait > give_up_at:
            if last_unknown is not None:
                # An earlier attempt may have registered the file.
                raise _outcome_unknown(last_unknown) from last
            raise last
        _sleep(wait)


def _outcome_unknown(error: MemoryApiError) -> MemoryApiError:
    """The complete may have registered the file; say so instead of guessing."""
    return MemoryApiError(
        status_code=error.status_code,
        code="upload_outcome_unknown",
        detail=(
            "The file was uploaded, but the deployment did not confirm its"
            f" registration ({error.detail}). It may still appear as a document:"
            " check `remember documents list` before sending it again."
        ),
        retryable=False,
    )


def _abort(*, send: _Send, path: str, error: BaseException) -> None:
    """Abort the upload once; the original error stays the one raised."""
    try:
        response = send("DELETE", path, timeout_s=_ABORT_TIMEOUT_S)
        response.close()
        if response.is_success:
            return
        outcome = f"HTTP {response.status_code}"
    except Exception as failure:  # noqa: BLE001 — never mask the original error
        outcome = type(failure).__name__
    error.add_note(
        f"Aborting the upload failed ({outcome}); storage deletes its unfinished"
        " parts within 7 days."
    )
