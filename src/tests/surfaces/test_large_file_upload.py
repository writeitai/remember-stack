"""The SDK sends bodies over the single-request cap through the large-file upload (D183)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import UTC
import json
from pathlib import Path
import threading
import time
from typing import Any
from uuid import uuid4

import httpx
import pytest

from remember import large_upload
import remember.client as client_module
from remember.client import Client
from remember.client import MemoryClient
from remember.errors import MemoryApiError
from remember.errors import RateLimited

API = "https://memory.test"
STORAGE = "storage.test"
SIGNATURE = "X-Amz-Signature=presigned-secret"


def _version() -> dict[str, object]:
    return {
        "deployment_id": str(uuid4()),
        "doc_id": str(uuid4()),
        "version_id": str(uuid4()),
        "content_hash": "a" * 64,
        "created": True,
        "mime": "application/pdf",
        "title": "big",
        "versioning_mode": "snapshot",
    }


class Host:
    """An in-process fake of the hosted upload routes and their storage."""

    def __init__(
        self,
        *,
        part_size: int = 4,
        start: Callable[[dict[str, Any]], httpx.Response] | None = None,
        part: Callable[[int, int], httpx.Response | None] | None = None,
        complete: Callable[[int], httpx.Response | None] | None = None,
        processing_levels: dict[str, object] | None = None,
    ) -> None:
        self.part_size = part_size
        self._start = start
        self._part = part
        self._complete = complete
        self._processing_levels = processing_levels
        self.lock = threading.Lock()
        self.log: list[tuple[str, str]] = []
        self.start_bodies: list[dict[str, Any]] = []
        self.stored: dict[int, bytes] = {}
        self.part_attempts: dict[int, int] = {}
        self.in_flight = 0
        self.most_in_flight = 0
        self.part_headers: list[httpx.Headers] = []
        self.complete_bodies: list[dict[str, Any]] = []
        self.ingest_params: list[list[tuple[str, str]]] = []
        self.aborts = 0
        self.version = _version()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            self.log.append((request.method, request.url.path))
        if request.url.host == STORAGE:
            return self._store(request)
        path = request.url.path
        if request.method == "GET" and path == "/ingest/processing-levels":
            if self._processing_levels is None:
                return httpx.Response(404, json={"detail": "Not Found"})
            return httpx.Response(200, json=self._processing_levels)
        if request.method == "POST" and path == "/uploads":
            body = json.loads(request.content)
            with self.lock:
                self.start_bodies.append(body)
            if self._start is not None:
                return self._start(body)
            count = -(-body["size"] // self.part_size)
            payload: dict[str, object] = {
                "upload_id": "descriptor.mac",
                "part_size": self.part_size,
                "parts": [
                    {
                        "part_number": number,
                        "url": f"https://{STORAGE}/raw/k?partNumber={number}&{SIGNATURE}",
                    }
                    for number in range(1, count + 1)
                ],
                "expires_at": "2026-12-14T18:00:00Z",
            }
            if "processing" in body:
                payload["processing"] = body["processing"]
            return httpx.Response(200, json=payload)
        if request.method == "POST" and path == "/uploads/descriptor.mac/complete":
            body = json.loads(request.content)
            with self.lock:
                self.complete_bodies.append(body)
                attempt = len(self.complete_bodies)
            if self._complete is not None:
                answer = self._complete(attempt)
                if answer is not None:
                    return answer
            result = dict(self.version)
            if self.start_bodies and "processing" in self.start_bodies[-1]:
                result["processing"] = self.start_bodies[-1]["processing"]
            return httpx.Response(200, json=result)
        if request.method == "DELETE" and path == "/uploads/descriptor.mac":
            with self.lock:
                self.aborts += 1
            return httpx.Response(204)
        if request.method == "POST" and path in {"/ingest", "/ingest/with-processing"}:
            request.read()
            self.ingest_params.append(list(request.url.params.multi_items()))
            result = dict(self.version)
            if path == "/ingest/with-processing":
                result["processing"] = request.url.params.get("processing")
            return httpx.Response(200, json=result)
        return httpx.Response(404, json={"detail": "Not Found"})

    def _store(self, request: httpx.Request) -> httpx.Response:
        number = int(request.url.params["partNumber"])
        with self.lock:
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
            attempt = self.part_attempts.get(number, 0) + 1
            self.part_attempts[number] = attempt
            self.part_headers.append(request.headers)
        try:
            time.sleep(0.01)
            data = request.read()
            if self._part is not None:
                answer = self._part(number, attempt)
                if answer is not None:
                    return answer
            assert int(request.headers["Content-Length"]) == len(data)
            with self.lock:
                self.stored[number] = data
            return httpx.Response(200, headers={"ETag": f'"etag-{number}"'})
        finally:
            with self.lock:
                self.in_flight -= 1


@pytest.fixture(autouse=True)
def small_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a 10-byte cap so tests use small bodies; waits are instant."""
    monkeypatch.setattr(client_module, "MAX_SINGLE_REQUEST_BYTES", 10)
    monkeypatch.setattr(large_upload, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(large_upload, "_wait", lambda event, _seconds: event.is_set())


def _client(host: Host) -> Client:
    return Client(
        api_key="rmb_test-key", base_url=API, transport=httpx.MockTransport(host)
    )


def _file(tmp_path: Path, data: bytes, name: str = "big.pdf") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_the_cap_is_remember_dev_request_limit() -> None:
    assert large_upload.MAX_SINGLE_REQUEST_BYTES == 100_000_000
    assert large_upload.PARTS_IN_FLIGHT == 4


def test_a_body_at_the_cap_takes_one_request(tmp_path: Path) -> None:
    host = Host()
    _client(host).ingest(_file(tmp_path, b"0123456789"))
    assert host.log == [("POST", "/ingest")]


def test_a_large_file_is_sent_in_parts_and_never_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = bytes(range(97, 97 + 26)) * 2  # 52 bytes, 13 parts of 4
    path = _file(tmp_path, data)
    monkeypatch.setattr(
        Path, "read_bytes", lambda _self: pytest.fail("the whole file was read")
    )
    host = Host()
    progress: list[tuple[int, int]] = []
    result = _client(host).ingest(
        path,
        title="Big",
        source_path="docs/",
        on_progress=lambda *a: progress.append(a),
    )
    assert str(result.version_id) == host.version["version_id"]
    assert b"".join(host.stored[n] for n in sorted(host.stored)) == data
    assert host.most_in_flight <= large_upload.PARTS_IN_FLIGHT
    assert host.complete_bodies == [
        {
            "parts": [{"part_number": n, "etag": f'"etag-{n}"'} for n in range(1, 14)],
            "filename": "big.pdf",
            "title": "Big",
            "source_path": "docs/",
        }
    ]
    assert host.aborts == 0
    assert progress[0] == (0, 52)
    assert progress[-1] == (52, 52)
    assert [sent for sent, _ in progress] == sorted(sent for sent, _ in progress)
    assert len(progress) == 14
    start = next(m for m, p in host.log if p == "/uploads")
    assert start == "POST"


def test_parts_carry_no_credential(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    host = Host()
    with caplog.at_level("INFO", logger="httpx"):
        _client(host).ingest(_file(tmp_path, b"x" * 20))
    assert "/uploads" in caplog.text
    assert SIGNATURE not in caplog.text
    assert host.part_headers
    for headers in host.part_headers:
        assert "authorization" not in headers
        assert "cookie" not in headers
        assert "content-type" not in headers
        assert "transfer-encoding" not in headers


def test_parallel_uploads_keep_signed_urls_out_of_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    overlap = threading.Barrier(2, timeout=5)

    def upload(index: int) -> None:
        def wait_for_peer(number: int, _attempt: int) -> None:
            if number == 1:
                overlap.wait()

        with _client(Host(part=wait_for_peer)) as client:
            client.ingest(content=b"x" * 12, filename=f"{index}.bin")

    with (
        caplog.at_level("INFO", logger="httpx"),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        list(pool.map(upload, range(2)))
    assert caplog.text.count("/complete") == 2
    assert SIGNATURE not in caplog.text


def test_start_sends_size_and_inferred_mime(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []

    def start(body: dict[str, Any]) -> httpx.Response:
        seen.append(body)
        return httpx.Response(404, json={"detail": "Not Found"})

    _client(Host(start=start)).ingest(_file(tmp_path, b"x" * 11))
    assert seen == [{"size": 11, "mime": "application/pdf"}]


def test_a_host_without_the_route_takes_one_request_with_every_option(
    tmp_path: Path,
) -> None:
    host = Host(start=lambda _body: httpx.Response(404, json={"detail": "Not Found"}))
    _client(host).ingest(
        _file(tmp_path, b"x" * 11),
        source_kind="contracts",
        source_ref="acme",
        tags=["project:x"],
    )
    assert host.log == [("POST", "/uploads"), ("POST", "/ingest")]
    assert ("source_ref", "acme") in host.ingest_params[0]
    assert ("tags", "project:x") in host.ingest_params[0]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, text="<html>moved</html>"),
        httpx.Response(404, json={"detail": "deployment_not_found"}),
        httpx.Response(404, json={"detail": "Not Found", "extra": 1}),
    ],
)
def test_any_other_404_on_start_is_raised(
    tmp_path: Path, answer: httpx.Response
) -> None:
    host = Host(start=lambda _body: answer)
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 11))
    assert raised.value.status_code == 404
    assert ("POST", "/ingest") not in host.log


def test_upload_not_found_on_complete_keeps_its_code(tmp_path: Path) -> None:
    host = Host(
        complete=lambda _attempt: httpx.Response(
            404, json={"detail": "upload_not_found"}
        )
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code == "upload_not_found"
    assert len(host.complete_bodies) == 1


def test_upload_too_large_keeps_its_code(tmp_path: Path) -> None:
    host = Host(
        start=lambda _body: httpx.Response(
            413,
            json={"detail": {"code": "upload_too_large", "message": "at most 5 GiB"}},
        )
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 11))
    assert (raised.value.status_code, raised.value.code) == (413, "upload_too_large")
    assert host.aborts == 0


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("tags", ["project:x"]),
        ("version_key", "v1"),
        ("versioning_mode", "living"),
        ("source_modified_at", datetime(2026, 1, 1, tzinfo=UTC)),
        ("source_ref", "acme"),
    ],
)
def test_options_the_upload_cannot_carry_abort_and_refuse(
    tmp_path: Path, option: str, value: object
) -> None:
    kwargs: dict[str, Any] = {option: value}
    if option != "tags":
        kwargs = {"source_kind": "contracts", "source_ref": "acme"} | kwargs
    host = Host()
    with pytest.raises(ValueError, match=option) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 11), **kwargs)
    assert host.aborts == 1
    assert not host.stored
    assert ("documents tag" in str(raised.value)) == (option == "tags")


def test_a_part_is_retried_after_a_temporary_failure(tmp_path: Path) -> None:
    def part(number: int, attempt: int) -> httpx.Response | None:
        if number == 2 and attempt < 3:
            return httpx.Response(503, headers={"Retry-After": "1"})
        return None

    host = Host(part=part)
    progress: list[tuple[int, int]] = []
    _client(host).ingest(
        _file(tmp_path, b"x" * 12), on_progress=lambda *a: progress.append(a)
    )
    assert host.part_attempts[2] == 3
    assert progress[-1] == (12, 12)
    assert len(progress) == 4
    assert host.aborts == 0


@pytest.mark.parametrize("status", [403, 404])
def test_a_refused_part_aborts_without_a_retry(tmp_path: Path, status: int) -> None:
    host = Host(
        part=lambda number, _attempt: httpx.Response(status) if number == 1 else None
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code == "upload_part_failed"
    assert raised.value.status_code == status
    assert host.part_attempts[1] == 1
    assert host.aborts == 1
    assert not host.complete_bodies
    assert "presigned-secret" not in str(raised.value)
    assert STORAGE in str(raised.value)


def test_a_part_failing_five_times_aborts(tmp_path: Path) -> None:
    host = Host(
        part=lambda number, _attempt: httpx.Response(500) if number == 1 else None
    )
    with pytest.raises(MemoryApiError, match="Part 1 of 3"):
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert host.part_attempts[1] == 5
    assert host.aborts == 1
    # The abort is the last request: every part request had stopped.
    assert host.log[-1] == ("DELETE", "/uploads/descriptor.mac")


def test_a_part_without_an_etag_fails(tmp_path: Path) -> None:
    host = Host(
        part=lambda number, _attempt: httpx.Response(200) if number == 3 else None
    )
    with pytest.raises(MemoryApiError, match="no ETag"):
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert host.aborts == 1


def test_a_connection_error_on_a_part_is_retried(tmp_path: Path) -> None:
    def part(number: int, attempt: int) -> httpx.Response | None:
        if number == 1 and attempt == 1:
            raise httpx.ConnectError("reset")
        return None

    host = Host(part=part)
    _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert host.part_attempts[1] == 2


def test_parts_follow_the_answered_part_size(tmp_path: Path) -> None:
    host = Host(part_size=5)
    _client(host).ingest(_file(tmp_path, b"abcdefghijklm"))
    assert host.stored == {1: b"abcde", 2: b"fghij", 3: b"klm"}


def test_a_start_answer_that_does_not_cover_the_file_aborts(tmp_path: Path) -> None:
    def start(_body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "upload_id": "descriptor.mac",
                "part_size": 4,
                "parts": [
                    {"part_number": 1, "url": f"https://{STORAGE}/p?partNumber=1"}
                ],
                "expires_at": "2026-12-14T18:00:00Z",
            },
        )

    host = Host(start=start)
    with pytest.raises(MemoryApiError, match="invalid answer"):
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert host.aborts == 1
    assert not host.stored


def _answer(**fields: object) -> Callable[[dict[str, Any]], httpx.Response]:
    good: dict[str, object] = {
        "upload_id": "descriptor.mac",
        "part_size": 12,
        "parts": [{"part_number": 1, "url": f"https://{STORAGE}/p?partNumber=1"}],
        "expires_at": "2026-12-14T18:00:00Z",
    }
    return lambda _body: httpx.Response(200, json=good | fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"part_size": True},
        {"part_size": 12.0},
        {"part_size": 0},
        {"parts": [{"part_number": "1", "url": f"https://{STORAGE}/p"}]},
        {"parts": [{"part_number": 1, "url": f"http://{STORAGE}/p?{SIGNATURE}"}]},
        {"parts": [{"part_number": 1, "url": f"https://u:p@{STORAGE}/p"}]},
        {"parts": [{"part_number": 1, "url": "/relative"}]},
    ],
)
def test_a_malformed_start_answer_aborts_and_never_quotes_a_url(
    tmp_path: Path, fields: dict[str, object]
) -> None:
    host = Host(start=_answer(**fields))
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.detail == "POST /uploads returned an invalid answer"
    assert raised.value.__cause__ is None
    assert host.aborts == 1
    assert not host.stored


@pytest.mark.parametrize("upload_id", ["", "..", "a/b", "a?b", 7])
def test_an_invalid_upload_id_raises_without_an_abort(
    tmp_path: Path, upload_id: object
) -> None:
    host = Host(start=_answer(upload_id=upload_id))
    with pytest.raises(MemoryApiError, match="invalid answer"):
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert [method for method, _path in host.log] == ["POST"]


def test_loopback_http_part_urls_are_accepted(tmp_path: Path) -> None:
    host = Host(
        start=_answer(
            parts=[{"part_number": 1, "url": "http://127.0.0.1:9/p?partNumber=1"}]
        )
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "127.0.0.1":
            calls.append(request.method)
            return httpx.Response(200, headers={"ETag": '"e"'})
        return host(request)

    Client(
        api_key="rmb_test-key", base_url=API, transport=httpx.MockTransport(handler)
    ).ingest(_file(tmp_path, b"x" * 12))
    assert calls == ["PUT"]
    assert host.complete_bodies[0]["parts"] == [{"part_number": 1, "etag": '"e"'}]


def test_a_file_that_shrinks_during_the_upload_aborts(tmp_path: Path) -> None:
    path = _file(tmp_path, b"x" * 12)

    def part(number: int, _attempt: int) -> httpx.Response | None:
        if number == 1:
            path.write_bytes(b"x" * 5)
        return None

    host = Host(part=part)
    with pytest.raises(OSError, match="changed while it was being uploaded"):
        _client(host).ingest(path)
    assert host.aborts == 1
    assert not host.complete_bodies


def test_invalid_completion_never_falls_back_to_ingest(tmp_path: Path) -> None:
    host = Host(complete=lambda _: httpx.Response(200, content=b"null"))
    with pytest.raises(MemoryApiError, match="invalid response body"):
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert len(host.complete_bodies) == 1
    assert host.aborts == 1
    assert not host.ingest_params


def test_complete_waits_out_concurrency_limits(tmp_path: Path) -> None:
    def complete(attempt: int) -> httpx.Response | None:
        if attempt < 3:
            return httpx.Response(
                429,
                headers={"Retry-After": "5"},
                json={"detail": {"code": "concurrency_limited", "message": "busy"}},
            )
        return None

    host = Host(complete=complete)
    _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert len(host.complete_bodies) == 3
    assert host.aborts == 0


@pytest.mark.parametrize("status", [502, 503, 504, 524])
def test_complete_is_repeated_after_an_unknown_outcome(
    tmp_path: Path, status: int
) -> None:
    host = Host(
        complete=lambda attempt: httpx.Response(status) if attempt == 1 else None
    )
    _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert len(host.complete_bodies) == 2


def test_complete_gives_up_with_an_unknown_outcome(tmp_path: Path) -> None:
    host = Host(complete=lambda _attempt: httpx.Response(524))
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code == "upload_outcome_unknown"
    assert "remember documents list" in str(raised.value)
    assert len(host.complete_bodies) == 5
    assert host.aborts == 1


def test_complete_gives_up_on_a_busy_deployment_after_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    monkeypatch.setattr(large_upload, "_clock", lambda: now[0])
    monkeypatch.setattr(
        large_upload, "_sleep", lambda s: now.__setitem__(0, now[0] + s)
    )
    host = Host(
        complete=lambda _attempt: httpx.Response(
            429,
            headers={"Retry-After": "600"},
            json={"detail": {"code": "concurrency_limited", "message": "busy"}},
        )
    )
    with pytest.raises(RateLimited):
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    # Retry-After is capped at 60 s: attempts at 0, 60, ..., 1800 s.
    assert len(host.complete_bodies) == 31
    assert host.aborts == 1


def test_a_busy_deployment_after_an_unknown_outcome_is_still_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    monkeypatch.setattr(large_upload, "_clock", lambda: now[0])
    monkeypatch.setattr(
        large_upload, "_sleep", lambda s: now.__setitem__(0, now[0] + s)
    )

    def complete(attempt: int) -> httpx.Response:
        if attempt == 1:
            return httpx.Response(524, text="timeout")
        return httpx.Response(
            429, json={"detail": {"code": "concurrency_limited", "message": "busy"}}
        )

    host = Host(complete=complete)
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code == "upload_outcome_unknown"
    assert raised.value.status_code == 524


@pytest.mark.parametrize("header", ["-5", "soon", "nan"])
def test_an_unusable_retry_after_counts_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str
) -> None:
    waits: list[float] = []
    monkeypatch.setattr(large_upload, "_sleep", waits.append)
    host = Host(
        complete=lambda attempt: (
            httpx.Response(
                429,
                headers={"Retry-After": header},
                json={"detail": {"code": "concurrency_limited", "message": "busy"}},
            )
            if attempt == 1
            else None
        )
    )
    _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert waits == [5.0]


def test_a_storage_outage_the_host_says_not_to_repeat_is_raised(tmp_path: Path) -> None:
    detail = {
        "code": "object_store_unavailable",
        "message": "storage is down",
        "retryable": False,
    }
    host = Host(complete=lambda _attempt: httpx.Response(503, json={"detail": detail}))
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code == "object_store_unavailable"
    assert len(host.complete_bodies) == 1


def test_a_refused_complete_is_not_repeated(tmp_path: Path) -> None:
    host = Host(
        complete=lambda _attempt: httpx.Response(422, json={"detail": "upload_refused"})
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.status_code == 422
    assert len(host.complete_bodies) == 1
    assert host.aborts == 1


def test_abort_has_an_independent_timeout(tmp_path: Path) -> None:
    host = Host(part=lambda *_: httpx.Response(403))
    timeouts: dict[str, float] = {}

    def record_timeout(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            timeouts.update(request.extensions["timeout"])
        return host(request)

    with MemoryClient(
        base_url=API, timeout=0.1, transport=httpx.MockTransport(record_timeout)
    ) as client:
        with pytest.raises(MemoryApiError):
            client.ingest(_file(tmp_path, b"x" * 12))
    assert set(timeouts.values()) == {30.0}


def test_a_failed_abort_keeps_the_original_error(tmp_path: Path) -> None:
    host = Host(
        part=lambda number, _attempt: httpx.Response(403) if number == 1 else None
    )
    original = host.__call__

    def failing_abort(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(500)
        return original(request)

    client = Client(
        api_key="rmb_test-key",
        base_url=API,
        transport=httpx.MockTransport(failing_abort),
    )
    with pytest.raises(MemoryApiError) as raised:
        client.ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code == "upload_part_failed"
    assert any("7 days" in note for note in raised.value.__notes__)


def test_an_interrupt_stops_the_parts_aborts_and_is_raised_again(
    tmp_path: Path,
) -> None:
    host = Host()

    def interrupt(sent: int, _total: int) -> None:
        if sent > 0:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _client(host).ingest(_file(tmp_path, b"x" * 40), on_progress=interrupt)
    assert host.aborts == 1
    assert not host.complete_bodies
    assert host.log[-1] == ("DELETE", "/uploads/descriptor.mac")
    assert len(host.stored) < 10


def test_bytes_content_takes_the_same_path() -> None:
    host = Host()
    MemoryClient(base_url=API, transport=httpx.MockTransport(host)).ingest(
        content=b"y" * 11, filename="blob.bin"
    )
    assert host.stored == {1: b"yyyy", 2: b"yyyy", 3: b"yyy"}
    assert host.complete_bodies[0]["filename"] == "blob.bin"


def test_parts_never_use_an_injected_client(tmp_path: Path) -> None:
    host = Host()
    seen: list[str] = []

    def api_only(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return host(request)

    injected = httpx.Client(
        base_url=API,
        transport=httpx.MockTransport(api_only),
        headers={"Authorization": "Bearer caller-secret"},
    )
    storage_calls: list[httpx.Request] = []

    class StorageOnly(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            storage_calls.append(request)
            return host(request)

    original = httpx.Client.__init__

    def storage_client(self: httpx.Client, **kwargs: Any) -> None:
        if kwargs.get("transport") is None and "base_url" not in kwargs:
            kwargs["transport"] = StorageOnly()
        original(self, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(httpx.Client, "__init__", storage_client)
        MemoryClient(client=injected).ingest(content=b"z" * 11, filename="z.bin")
    assert STORAGE not in seen
    assert storage_calls
    assert all("authorization" not in call.headers for call in storage_calls)


def _cli(
    host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[list[str]], int]:
    from remember.cli import main as cli_main

    monkeypatch.setenv("REMEMBER_CONFIG_DIR", str(tmp_path / "cli-config"))
    monkeypatch.setattr("remember.cli._cli_memory_client", lambda _args: _client(host))
    return cli_main


def test_cli_reports_progress_on_stderr_in_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    host = Host(part_size=10_000_000)
    monkeypatch.setattr(client_module, "MAX_SINGLE_REQUEST_BYTES", 100_000_000)
    path = tmp_path / "big.bin"
    with path.open("wb") as file:
        file.truncate(100_000_001)
    assert _cli(host, monkeypatch, tmp_path)(["ingest", str(path)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["version_id"] == host.version["version_id"]
    lines = captured.err.splitlines()
    assert lines[0] == "Uploading big.bin (100,000,001 bytes) in parts."
    assert lines[-1] == (
        "Registering big.bin with the deployment; this can take a few minutes"
        " for a large file."
    )
    steps = lines[1:-1]
    assert 1 <= len(steps) <= 10
    assert steps[-1] == "Uploaded 100 of 100 MB (100%)"


def test_cli_prints_no_progress_with_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    host = Host()
    path = _file(tmp_path, b"x" * 12)
    assert _cli(host, monkeypatch, tmp_path)(["--json", "ingest", str(path)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out)["created"] is True


def test_cli_refuses_tags_on_a_large_file_as_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    host = Host()
    path = _file(tmp_path, b"x" * 12)
    code = _cli(host, monkeypatch, tmp_path)(
        ["--json", "ingest", str(path), "--tag", "project:x"]
    )
    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert "documents tag" in error["detail"]
    assert host.aborts == 1


def test_storage_cookies_are_never_sent_back(tmp_path: Path) -> None:
    def part(number: int, _attempt: int) -> httpx.Response:
        return httpx.Response(
            200, headers={"ETag": f'"etag-{number}"', "Set-Cookie": "track=1; Path=/"}
        )

    host = Host(part=part)
    _client(host).ingest(_file(tmp_path, b"x" * 40))
    assert len(host.part_headers) == 10
    assert all("cookie" not in headers for headers in host.part_headers)


def test_the_upload_never_closes_a_callers_transport(tmp_path: Path) -> None:
    host = Host()
    closed: list[bool] = []

    class Tracked(httpx.MockTransport):
        def close(self) -> None:
            closed.append(True)

    client = Client(api_key="rmb_test-key", base_url=API, transport=Tracked(host))
    client.ingest(_file(tmp_path, b"x" * 12))
    client.ingest(_file(tmp_path, b"y" * 12, name="second.pdf"))
    assert not closed
    assert host.aborts == 0


@pytest.mark.parametrize(
    ("code", "status", "retryable", "action"),
    [
        ("upload_outcome_unknown", 0, False, "documents list"),
        ("upload_outcome_unknown", 524, False, "documents list"),
        ("upload_part_failed", 403, True, "run the same ingest again"),
        ("upload_part_failed", 429, True, "run the same ingest again"),
        ("upload_outcome_unknown", 429, False, "documents list"),
        ("upload_too_large", 413, False, "5 GiB"),
        ("upload_parts_refused", 422, True, "run the same ingest again"),
    ],
)
def test_the_shared_error_mapping_keeps_upload_codes(
    code: str, status: int, retryable: bool, action: str
) -> None:
    from remember.mcp_tools import map_error

    mapped = map_error(MemoryApiError(status_code=status, detail="d", code=code))
    assert mapped.code == code
    assert mapped.retryable is retryable
    assert action in mapped.agent_action


def test_other_upload_refusals_are_not_codes(tmp_path: Path) -> None:
    host = Host(
        complete=lambda _attempt: httpx.Response(
            422, json={"detail": {"code": "made_up", "message": "no"}}
        )
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code is None
    host = Host(
        complete=lambda _attempt: httpx.Response(403, json={"detail": "Forbidden"})
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12))
    assert raised.value.code is None


def test_megabytes_round_half_up() -> None:
    from remember.cli import _megabytes

    assert [_megabytes(n) for n in (499_999, 500_000, 1_500_000, 2_500_000)] == [
        0,
        1,
        2,
        3,
    ]


@pytest.mark.parametrize("level", ["files_only", "sources", "full"])
def test_explicit_processing_direct_and_multipart(level: str, tmp_path: Path) -> None:
    """Explicit processing preflights GET /ingest/processing-levels and confirms response."""
    levels_reply = {"levels": ["files_only", "sources", "full"], "default": "full"}
    # Direct path (<= cap): /ingest/with-processing?processing=...
    direct_host = Host(processing_levels=levels_reply)
    small = _file(tmp_path, b"hello", name="small.txt")
    res = _client(direct_host).ingest(small, processing=level)  # type: ignore[arg-type]
    assert res.processing == level
    assert direct_host.log == [
        ("GET", "/ingest/processing-levels"),
        ("POST", "/ingest/with-processing"),
    ]
    assert ("processing", level) in direct_host.ingest_params[0]

    # Multipart path (> cap): POST /uploads with processing on start ONLY, echo confirmed.
    multi_host = Host(processing_levels=levels_reply)
    big = _file(tmp_path, b"x" * 12, name="big.pdf")
    res2 = _client(multi_host).ingest(big, processing=level)  # type: ignore[arg-type]
    assert res2.processing == level
    assert multi_host.start_bodies == [
        {"size": 12, "mime": "application/pdf", "processing": level}
    ]
    assert "processing" not in multi_host.complete_bodies[0]
    assert multi_host.aborts == 0


def test_explicit_processing_fails_closed_on_legacy_server_without_sending_bytes(
    tmp_path: Path,
) -> None:
    """404 on GET /ingest/processing-levels refuses before /uploads or /ingest."""
    host = Host(processing_levels=None)
    for path in (_file(tmp_path, b"hi", name="s.txt"), _file(tmp_path, b"x" * 12)):
        with pytest.raises(MemoryApiError) as raised:
            _client(host).ingest(path, processing="files_only")
        assert raised.value.status_code == 404
        assert raised.value.code == "processing_levels_unsupported"
    assert host.log == [
        ("GET", "/ingest/processing-levels"),
        ("GET", "/ingest/processing-levels"),
    ]


def test_explicit_processing_fails_closed_when_level_not_supported(
    tmp_path: Path,
) -> None:
    host = Host(processing_levels={"levels": ["sources"], "default": "sources"})
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(
            _file(tmp_path, b"hi", name="s.txt"), processing="files_only"
        )
    assert raised.value.status_code == 409
    assert raised.value.code == "storage_only_not_supported"

    with pytest.raises(MemoryApiError) as raised2:
        _client(host).ingest(_file(tmp_path, b"hi", name="s.txt"), processing="full")
    assert raised2.value.status_code == 409
    assert raised2.value.code == "processing_level_unavailable"
    assert host.log == [
        ("GET", "/ingest/processing-levels"),
        ("GET", "/ingest/processing-levels"),
    ]


def test_multipart_explicit_processing_aborts_if_start_does_not_confirm(
    tmp_path: Path,
) -> None:
    """If POST /uploads omits or mismatches echoed processing, abort before any part."""
    host = Host(
        processing_levels={
            "levels": ["files_only", "sources", "full"],
            "default": "full",
        },
        start=lambda body: httpx.Response(
            200,
            json={
                "upload_id": "descriptor.mac",
                "part_size": 4,
                "parts": [
                    {
                        "part_number": n,
                        "url": f"https://{STORAGE}/raw/k?partNumber={n}&{SIGNATURE}",
                    }
                    for n in range(1, 4)
                ],
            },
        ),
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12), processing="files_only")
    assert raised.value.code == "processing_level_unconfirmed"
    assert host.aborts == 1
    assert not host.stored
    assert not host.complete_bodies


def test_multipart_explicit_processing_422_from_old_runtime_never_falls_back(
    tmp_path: Path,
) -> None:
    """An old runtime forbidding extra fields on POST /uploads fails closed."""
    host = Host(
        processing_levels={
            "levels": ["files_only", "sources", "full"],
            "default": "full",
        },
        start=lambda _body: httpx.Response(
            422, json={"detail": "extra inputs not permitted"}
        ),
    )
    with pytest.raises(MemoryApiError) as raised:
        _client(host).ingest(_file(tmp_path, b"x" * 12), processing="files_only")
    assert raised.value.status_code == 422
    assert host.log == [("GET", "/ingest/processing-levels"), ("POST", "/uploads")]
    assert not host.ingest_params


def test_multipart_explicit_processing_selfhost_404_falls_back_to_with_processing(
    tmp_path: Path,
) -> None:
    """Self-hosted engines without /uploads fall back to POST /ingest/with-processing."""
    host = Host(
        processing_levels={
            "levels": ["files_only", "sources", "full"],
            "default": "full",
        },
        start=lambda _body: httpx.Response(404, json={"detail": "Not Found"}),
    )
    res = _client(host).ingest(_file(tmp_path, b"x" * 12), processing="files_only")
    assert res.processing == "files_only"
    assert host.log == [
        ("GET", "/ingest/processing-levels"),
        ("POST", "/uploads"),
        ("POST", "/ingest/with-processing"),
    ]
    assert ("processing", "files_only") in host.ingest_params[0]


def test_cli_ingest_and_list_documents_processing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    host = Host(
        processing_levels={
            "levels": ["files_only", "sources", "full"],
            "default": "full",
        }
    )
    path = _file(tmp_path, b"x" * 12)
    assert (
        _cli(host, monkeypatch, tmp_path)(
            ["--json", "ingest", str(path), "--processing", "files_only"]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["processing"] == "files_only"
    assert host.start_bodies == [
        {"size": 12, "mime": "application/pdf", "processing": "files_only"}
    ]


def test_invalid_processing_rejected_locally_without_network(tmp_path: Path) -> None:
    host = Host(
        processing_levels={
            "levels": ["files_only", "sources", "full"],
            "default": "full",
        }
    )
    with pytest.raises(ValueError, match="processing"):
        _client(host).ingest(_file(tmp_path, b"hi", name="s.txt"), processing="bogus")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="processing"):
        _client(host).list_documents(processing="bogus")  # type: ignore[arg-type]
    assert not host.log


def test_list_documents_requests_processing_and_rejects_unconfirmed_filter() -> None:
    queries: list[dict[str, str]] = []
    doc = {
        "doc_id": "00000000-0000-0000-0000-000000000002",
        "title": "Note",
        "source_kind": "upload",
        "first_seen_at": "2026-12-16T00:00:00Z",
        "latest": {
            "version_id": "00000000-0000-0000-0000-000000000003",
            "version_no": 1,
            "status": "ready",
            "ingested_at": "2026-12-16T00:00:00Z",
        },
        "serving": True,
    }
    mode = {"include_level": True}

    def handler(request: httpx.Request) -> httpx.Response:
        queries.append(dict(request.url.params))
        latest = dict(doc["latest"])
        if mode["include_level"]:
            latest["processing"] = "files_only"
        return httpx.Response(200, json={"documents": [{**doc, "latest": latest}]})

    client = Client(
        base_url="https://memory.example",
        api_key="rk_live_test",
        transport=httpx.MockTransport(handler),
    )
    page = client.list_documents(processing="files_only")
    assert queries[-1]["include_processing"] == "true"
    assert queries[-1]["processing"] == "files_only"
    assert page.documents[0].latest.processing == "files_only"

    # Legacy deployment omits processing (ignores unknown filter) -> fail closed.
    mode["include_level"] = False
    with pytest.raises(MemoryApiError) as exc:
        client.list_documents(processing="files_only")
    assert exc.value.code == "processing_level_unconfirmed"
    # Unfiltered list_documents still works against legacy deployments.
    unfiltered = client.list_documents()
    assert unfiltered.documents[0].latest.processing is None
