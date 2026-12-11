"""Thin foreground wrapper around mountable and remember.dev sessions (D155)."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import replace
import json
import os
from pathlib import Path
from queue import Empty
from queue import Queue
import re
import shutil
import signal
import subprocess
import sys
from threading import Thread
from threading import Timer
import time
from types import FrameType
from typing import TextIO
from urllib.parse import quote
from uuid import UUID
from uuid import uuid4

import httpx
from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import SecretStr
from pydantic import ValidationError

from remember.cli_output import CommandFailure
from remember.cli_output import failure
from remember.connection import Connection
from remember.connection import resolve_project
from remember.errors import MemoryApiError
from remember.issuer import fetch_issuer_metadata
from remember.issuer import same_origin
from remember.mcp_tools import map_error

_SESSION_HINTS = {
    401: "API key refused; run `remember login`",
    403: "the key needs memory:read on this project",
    404: "organisation or project not found, or mounts are unavailable",
}
# The control plane's D41 error codes, such as ``project.offboarding``.
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_.]{0,63}")
_SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_INVALID_SESSION = "remember.dev returned an invalid mount session"
# How long Ctrl-C waits for mountable's own unmount before terminating it.
_INTERRUPT_GRACE_SECONDS = 10.0
# The whole session request and the whole close, however slowly the server answers.
_REQUEST_SECONDS = 30.0
_CLOSE_SECONDS = 10.0
# How long mountable's remaining output is read after it exits; a descendant
# that outlived it, such as the binary behind a killed npm launcher, can hold
# the pipes open.
_DRAIN_SECONDS = 2.0


class _NewSession(BaseModel):
    """A created session's ticket; an idempotent replay (200) carries none."""

    model_config = ConfigDict(hide_input_in_errors=True)

    ticket: SecretStr = Field(min_length=1)
    expires_at: AwareDatetime


_WINDOWS = os.name == "nt"
# npm and uv do not carry mountable's Windows beta yet.
_WINDOWS_SETUP = (
    "set it up as https://github.com/writeitai/mountable#windows-beta describes"
)


def _mountable() -> str:
    executable = shutil.which("mountable")
    if executable is None:
        raise ValueError(
            f"mountable was not found on PATH; on Windows, {_WINDOWS_SETUP}"
            if _WINDOWS
            else "mountable was not found on PATH; install it with "
            "`npm install --global --ignore-scripts mountable-cli` "
            "or `uv tool install mountable`"
        )
    if Path(executable).suffix.lower() in {".bat", ".cmd"}:
        # Windows runs batch files through cmd.exe, which would reparse DIR.
        raise ValueError(
            f"mountable on PATH is the batch file {executable}, which Windows "
            "runs through cmd.exe; put mountable.exe ahead of it on PATH, or "
            f"{_WINDOWS_SETUP}"
        )
    return executable


def _session_error(response: httpx.Response) -> CommandFailure:
    """Keep the control plane's error code; never echo other response text.

    The code is a validated slug, for example ``project.offboarding`` or
    ``mount_session.key_expiring``. Retryability and the next action follow
    the HTTP status alone, as for every other remember error, so a 503 stays
    retryable; the envelope's own ``retryable`` flag is not read.
    """
    try:
        envelope = response.json().get("detail")
    except (ValueError, AttributeError):
        envelope = None
    code = envelope.get("code") if isinstance(envelope, dict) else None
    hint = _SESSION_HINTS.get(response.status_code, "could not create a mount session")
    error = map_error(
        MemoryApiError(
            status_code=response.status_code,
            detail=f"remember.dev mount session failed: {hint}",
        )
    )
    if isinstance(code, str) and _ERROR_CODE.fullmatch(code):
        error = replace(error, code=code)
    return CommandFailure(error=error)


def _within[T](seconds: float, work: Callable[[], T]) -> T:
    """Run work on a daemon thread, so that no slow answer holds the CLI longer."""
    outcome: list[T] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            outcome.append(work())
        except BaseException as error:  # Raised again on the calling thread.
            errors.append(error)

    worker = Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if errors:
        raise errors[0]
    if not outcome:
        raise httpx.TimeoutException(
            f"remember.dev did not answer within {seconds:g} seconds"
        )
    return outcome[0]


def _create_session(
    *, connection: Connection, http: httpx.Client, cancelled: Callable[[], bool]
) -> tuple[str, str, object]:
    """Return the new session's ID, the URL that closes it, and its body."""
    claims = connection.claims
    if claims is None or not claims.org or connection.key is None:
        raise ValueError(
            "remember mount needs a remember.dev signed key with an organisation; "
            "run `remember login` (self-host: use any read-only S3 FUSE tool)"
        )
    key = connection.key.get_secret_value()
    metadata = fetch_issuer_metadata(claims.iss, http=http)
    base = metadata.endpoint("remember_account_endpoint").rstrip("/")
    if not same_origin(claims.iss, base):  # The key goes only to its issuer.
        raise ValueError("remember.dev advertised an invalid mount endpoint")
    project = connection.project
    try:
        project_id = UUID(project) if project else None
    except ValueError:
        project_id = None
    if project_id is None:
        resolved = resolve_project(key=key, claims=claims, project=project, http=http)
        project_id = UUID(resolved.project)
    sessions = f"{base}/v1/orgs/{quote(claims.org, safe='')}/mount-sessions"
    if cancelled():
        raise KeyboardInterrupt  # Interrupted before any session exists.
    response = _within(
        _REQUEST_SECONDS,
        lambda: http.post(
            sessions,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            json={"project_id": str(project_id), "idempotency_key": str(uuid4())},
            follow_redirects=False,
        ),
    )
    if response.status_code not in (200, 201):
        raise _session_error(response)
    try:
        body: object = response.json()
    except ValueError:
        body = None
    session_id = body.get("session_id") if isinstance(body, dict) else None
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        raise ValueError(_INVALID_SESSION)
    return session_id, f"{sessions}/{session_id}", body


def _ticket(body: object) -> str:
    """The single-line one-time ticket of a newly created session."""
    try:
        ticket = _NewSession.model_validate(body).ticket.get_secret_value()
    except ValidationError as error:
        raise ValueError(_INVALID_SESSION) from error
    if ticket != ticket.strip() or "\n" in ticket or "\r" in ticket:
        raise ValueError(_INVALID_SESSION)
    return ticket


def _close_session(*, url: str, session_id: str, key: str, http: httpx.Client) -> None:
    """End the remote session with its mount; it still expires if this fails."""

    def close() -> bool:
        with http.stream(
            "DELETE",
            url,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            follow_redirects=False,
            timeout=_CLOSE_SECONDS,
        ) as response:
            return response.is_success

    with suppress(Exception):
        if _within(_CLOSE_SECONDS, close):
            return
    _to_stderr(
        f"remember: could not close mount session {session_id}; "
        f"run `remember mount-sessions close {session_id}`"
    )


def _safe_line(line: str, ticket: str) -> str:
    """Redact even a ticket escaped inside a JSON diagnostic."""
    try:
        line = json.dumps(json.loads(line), ensure_ascii=False)
    except ValueError:
        return line.replace(ticket, "[redacted]").rstrip("\r\n")
    encoded_ticket = json.dumps(ticket, ensure_ascii=False)[1:-1]
    return line.replace(encoded_ticket, "[redacted]")


def _to_stderr(line: str) -> None:
    """Print one diagnostic line at best effort.

    With stderr's reader gone, the unwritten line stays buffered and would fail
    again when the interpreter flushes at exit, changing the exit status. As
    Python's documentation advises for a broken pipe, stderr then goes to the
    null device.
    """
    with suppress(OSError, ValueError):
        try:
            print(line, file=sys.stderr, flush=True)
        except BrokenPipeError:
            null = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(null, sys.stderr.fileno())
            finally:
                os.close(null)


def _stderr(stream: TextIO, ticket: str) -> None:
    with stream:
        for line in stream:
            # A closed diagnostics reader loses diagnostics, not the mount:
            # keep draining so that mountable never blocks on a full pipe.
            _to_stderr(_safe_line(line, ticket))


def _pump(stream: TextIO, lines: Queue[str | None]) -> None:
    """Hand each stdout line to the main thread; ``None`` marks the end."""
    with stream:
        for line in stream:
            lines.put(line)
    lines.put(None)


def _lines(process: subprocess.Popen[str], lines: Queue[str | None]) -> Iterator[str]:
    """mountable's stdout lines, read for at most the drain period after it exits."""
    exited_at: float | None = None
    while True:
        # Checked before every read, so output that keeps arriving cannot
        # extend the drain.
        if exited_at is None and process.poll() is not None:
            exited_at = time.monotonic()
        if exited_at is not None and time.monotonic() - exited_at > _DRAIN_SECONDS:
            return
        try:
            line = lines.get(timeout=0.1)
        except Empty:
            continue
        if line is None:
            return
        yield line


def _exit_code(code: int) -> int:
    return code if code >= 0 else 128 - code


def _child_environment() -> dict[str, str]:
    """mountable needs no remember.dev key: the ticket on stdin is enough.

    This passes the environment through rather than reading configuration.
    """
    environment = os.environ  # noqa: TID251
    return {
        name: value
        for name, value in environment.items()
        if name.upper() != "REMEMBER_API_KEY"
    }


def _stop(process: subprocess.Popen[str]) -> None:
    """Terminate mountable, and kill it if it is still running after the grace."""
    process.terminate()
    try:
        process.wait(timeout=_INTERRUPT_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()


class _Interrupts:
    """Record Ctrl-C and SIGTERM from the session request until its close.

    A terminal's Ctrl-C, or a supervisor's SIGTERM to the process group,
    reaches mountable too, which then unmounts on its own and aborts on a
    different second signal, so the wrapper sends none. It keeps forwarding
    mountable's events, stops a mountable still running after the grace
    period, and closes the session. Leaving the block then reports the first
    signal, ahead of any other failure: ``KeyboardInterrupt`` (exit 130) for
    Ctrl-C, ``terminated`` (exit 143) for SIGTERM.
    """

    def __init__(self) -> None:
        self.signal: int | None = None
        self._process: subprocess.Popen[str] | None = None
        self._timer: Timer | None = None
        self._restore: list[Callable[[], object]] = []

    @property
    def received(self) -> bool:
        return self.signal is not None

    def __enter__(self) -> _Interrupts:
        with suppress(ValueError):  # Only the main thread receives signals.
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(signum, self._interrupt)
                self._restore.append(
                    lambda signum=signum, previous=previous: signal.signal(
                        signum, signal.SIG_DFL if previous is None else previous
                    )
                )
        return self

    def __exit__(self, *_: object) -> None:
        if self._timer is not None:
            self._timer.cancel()
        for restore in self._restore:
            restore()
        if self.signal == signal.SIGTERM:
            raise failure(
                code="terminated",
                detail="Command terminated.",
                action="Check the operation's outcome before rerunning it.",
                exit_code=143,
            )
        if self.received:
            raise KeyboardInterrupt

    def watch(self, process: subprocess.Popen[str]) -> None:
        self._process = process
        if self.received:
            self._arm()

    def _interrupt(self, signum: int, _frame: FrameType | None) -> None:
        if self.signal is None:
            self.signal = signum
        self._arm()

    def _arm(self) -> None:
        if self._process is not None and self._timer is None:
            self._timer = Timer(_INTERRUPT_GRACE_SECONDS, _stop, args=(self._process,))
            self._timer.daemon = True
            self._timer.start()


def mount(directory: str, *, connection: Connection, http: httpx.Client) -> int:
    """Report the matching mounted event immediately, then wait for unmount.

    Mountable owns the foreground mount's signals, renewals, cache and teardown.
    Keeping its pipes open until exit avoids detaching an unmonitored process.
    The remote session ends with the mount, so a failed mount leaves none open.
    """
    executable = _mountable()  # Do not mint a ticket without an installed client.
    directory = str(Path(directory).resolve())
    with _Interrupts() as interrupts:
        session_id, url, body = _create_session(
            connection=connection, http=http, cancelled=lambda: interrupts.received
        )
        assert connection.key is not None  # _create_session requires the key.
        key = connection.key.get_secret_value()
        try:
            if interrupts.received:
                raise KeyboardInterrupt  # Interrupted while requesting: no mount.
            code, mounted = _run(
                executable=executable,
                directory=directory,
                session_id=session_id,
                ticket=_ticket(body),
                interrupts=interrupts,
            )
        finally:
            _close_session(url=url, session_id=session_id, key=key, http=http)
    if code:
        return code
    if not mounted:
        raise failure(
            code="mount_failed",
            detail=f"mountable exited without a mounted event for {directory}.",
            action="Check the local mountpoint and mount diagnostics before retrying.",
        )
    return 0


def _run(
    *,
    executable: str,
    directory: str,
    session_id: str,
    ticket: str,
    interrupts: _Interrupts,
) -> tuple[int, bool]:
    """Run mountable until it exits; return its exit code and whether it mounted."""
    mounted = False
    process = subprocess.Popen(
        [executable, "mount", "--ticket-stdin", "--json", directory],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_environment(),
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert process.stdin is not None
    assert process.stdout is not None
    assert process.stderr is not None
    interrupts.watch(process)
    # The reader threads own and close the output pipes. Closing one here
    # would wait for a read that a descendant holding the pipe can block.
    diagnostics = Thread(target=_stderr, args=(process.stderr, ticket), daemon=True)
    diagnostics.start()
    lines: Queue[str | None] = Queue()
    Thread(target=_pump, args=(process.stdout, lines), daemon=True).start()
    try:
        try:
            process.stdin.write(ticket + "\n")
        except BrokenPipeError:
            pass  # Read the child's own failure below.
        finally:
            with suppress(BrokenPipeError):
                process.stdin.close()
        for line in _lines(process, lines):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError as error:
                raise failure(
                    code="mount_failed",
                    detail="mountable returned invalid JSON.",
                    action="Check the installed mountable version and local mountpoint.",
                ) from error
            if not isinstance(event, dict):
                raise failure(
                    code="mount_failed",
                    detail="mountable returned a non-object JSON event.",
                    action="Check the installed mountable version and local mountpoint.",
                )
            if event.get("event") == "mounted":
                # mountable reports DIR canonically (links, case, Windows
                # drive roots), so its path is not compared with ours.
                mounted = True
                event["session_id"] = session_id
            print(_safe_line(json.dumps(event), ticket), flush=True)
        code = _exit_code(process.wait())
    finally:
        if process.poll() is None:
            _stop(process)
            process.wait()
        diagnostics.join(_DRAIN_SECONDS)
    return code, mounted


def unmount(directory: str, *, machine: bool = False) -> int:
    """Delegate local unmount without credentials or a ticket."""
    result = subprocess.run(
        [_mountable(), "unmount", str(Path(directory).resolve())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if machine else None,
        env=_child_environment(),
        check=False,
    )
    return _exit_code(result.returncode)
