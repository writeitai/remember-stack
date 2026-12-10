"""Thin foreground wrapper around mountable and remember.dev sessions (D155)."""

from __future__ import annotations

from contextlib import suppress
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Thread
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

from remember.cli_output import failure
from remember.connection import Connection
from remember.connection import resolve_project
from remember.errors import MemoryApiError
from remember.issuer import fetch_issuer_metadata

_SESSION_HINTS = {
    401: "API key refused; run `remember login`",
    403: "the key needs memory:read on this project",
    404: "organisation or project not found, or mounts are unavailable",
}
# The control plane's D41 error codes, such as ``project.offboarding``.
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_.]{0,63}")
# How long Ctrl-C waits for mountable's own unmount before terminating it.
_INTERRUPT_GRACE_SECONDS = 10.0


class _MountSession(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    session_id: str = Field(min_length=1)
    ticket: SecretStr = Field(min_length=1)
    expires_at: AwareDatetime


def _mountable() -> str:
    executable = shutil.which("mountable")
    if executable is None:
        raise ValueError(
            "mountable was not found on PATH; install it with "
            "`npm install --global --ignore-scripts mountable-cli` "
            "or `uv tool install mountable`"
        )
    return executable


def _session_error(response: httpx.Response) -> MemoryApiError:
    """Keep the control plane's error code; never echo other response text.

    The code is a validated slug, for example ``project.offboarding`` or
    ``mount_session.key_expiring``. The status decides retryability, so a 503
    stays retryable.
    """
    try:
        envelope = response.json().get("detail")
    except (ValueError, AttributeError):
        envelope = None
    code = envelope.get("code") if isinstance(envelope, dict) else None
    hint = _SESSION_HINTS.get(response.status_code, "could not create a mount session")
    return MemoryApiError(
        status_code=response.status_code,
        detail=f"remember.dev mount session failed: {hint}",
        code=code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else None,
    )


def _create_session(
    *, connection: Connection, http: httpx.Client
) -> tuple[_MountSession, str]:
    """Return the new session and the sessions URL that can close it."""
    claims = connection.claims
    if claims is None or not claims.org or connection.key is None:
        raise ValueError(
            "remember mount needs a remember.dev signed key with an organisation; "
            "run `remember login` (self-host: use any read-only S3 FUSE tool)"
        )
    key = connection.key.get_secret_value()
    metadata = fetch_issuer_metadata(claims.iss, http=http)
    project = connection.project
    try:
        project_id = UUID(project) if project else None
    except ValueError:
        project_id = None
    if project_id is None:
        resolved = resolve_project(key=key, claims=claims, project=project, http=http)
        project_id = UUID(resolved.project)
    base = metadata.endpoint("remember_account_endpoint").rstrip("/")
    sessions = f"{base}/v1/orgs/{quote(claims.org, safe='')}/mount-sessions"
    response = http.post(
        sessions,
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        json={"project_id": str(project_id), "idempotency_key": str(uuid4())},
        follow_redirects=False,
    )
    if response.status_code not in (200, 201):
        raise _session_error(response)
    try:
        session = _MountSession.model_validate(response.json())
        ticket = session.ticket.get_secret_value()
        if ticket != ticket.strip() or "\n" in ticket or "\r" in ticket:
            raise ValueError("mountable needs a single-line ticket")
        return session, sessions
    except (ValueError, ValidationError) as error:
        raise ValueError("remember.dev returned an invalid mount session") from error


def _close_session(
    *, sessions: str, session_id: str, key: str, http: httpx.Client
) -> None:
    """End the remote session with its mount; it still expires if this fails."""
    try:
        response = http.delete(
            f"{sessions}/{quote(session_id, safe='')}",
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            follow_redirects=False,
            timeout=10.0,
        )
        if response.is_success:
            return
    except httpx.HTTPError:
        pass
    print(
        f"remember: could not close mount session {session_id}; "
        f"run `remember mount-sessions close {session_id}`",
        file=sys.stderr,
        flush=True,
    )


def _safe_line(line: str, ticket: str) -> str:
    """Redact even a ticket escaped inside a JSON diagnostic."""
    try:
        line = json.dumps(json.loads(line), ensure_ascii=False)
    except ValueError:
        return line.replace(ticket, "[redacted]").rstrip("\r\n")
    encoded_ticket = json.dumps(ticket, ensure_ascii=False)[1:-1]
    return line.replace(encoded_ticket, "[redacted]")


def _stderr(stream: TextIO, ticket: str) -> None:
    for line in stream:
        print(_safe_line(line, ticket), file=sys.stderr, flush=True)


def _exit_code(code: int) -> int:
    return code if code >= 0 else 128 - code


def mount(directory: str, *, connection: Connection, http: httpx.Client) -> int:
    """Report the matching mounted event immediately, then wait for unmount.

    Mountable owns the foreground mount's signals, renewals, cache and teardown.
    Keeping its pipes open until exit avoids detaching an unmonitored process.
    The remote session ends with the mount, so a failed mount leaves none open.
    """
    executable = _mountable()  # Do not mint a ticket without an installed client.
    directory = str(Path(directory).resolve())
    session, sessions = _create_session(connection=connection, http=http)
    assert connection.key is not None  # _create_session requires the key.
    try:
        code, mounted = _run(
            executable=executable, directory=directory, session=session
        )
    finally:
        _close_session(
            sessions=sessions,
            session_id=session.session_id,
            key=connection.key.get_secret_value(),
            http=http,
        )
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
    *, executable: str, directory: str, session: _MountSession
) -> tuple[int, bool]:
    """Run mountable until it exits; return its exit code and whether it mounted."""
    ticket = session.ticket.get_secret_value()
    mounted = False
    with subprocess.Popen(
        [executable, "mount", "--ticket-stdin", "--json", directory],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    ) as process:
        assert process.stdin is not None
        assert process.stdout is not None
        assert process.stderr is not None
        diagnostics = Thread(target=_stderr, args=(process.stderr, ticket), daemon=True)
        diagnostics.start()
        try:
            try:
                process.stdin.write(ticket + "\n")
                process.stdin.close()
            except BrokenPipeError:
                pass  # Read the child's own failure below.
            for line in process.stdout:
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
                    if event.get("path") != directory:
                        continue
                    mounted = True
                    event["session_id"] = session.session_id
                print(_safe_line(json.dumps(event), ticket), flush=True)
            code = _exit_code(process.wait())
        except KeyboardInterrupt:
            # A terminal Ctrl-C reached mountable too, and mountable aborts on a
            # second signal during its shutdown: let it unmount on its own first.
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=_INTERRUPT_GRACE_SECONDS)
            if process.poll() is not None:
                for line in process.stdout:
                    if line.strip():
                        print(_safe_line(line, ticket), flush=True)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            diagnostics.join()
    return code, mounted


def unmount(directory: str, *, machine: bool = False) -> int:
    """Delegate local unmount without credentials or a ticket."""
    result = subprocess.run(
        [_mountable(), "unmount", str(Path(directory).resolve())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if machine else None,
        check=False,
    )
    return _exit_code(result.returncode)
