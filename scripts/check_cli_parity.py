"""Run the Python and TypeScript executables against the same CLI HTTP contracts."""

from __future__ import annotations

import argparse
import base64
from collections.abc import Iterator
from contextlib import contextmanager
from contextlib import suppress
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import select
import shlex
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from threading import Thread
import time
from typing import Any
from urllib.parse import parse_qs

from check_client_api import CLI_COMMANDS
from check_client_api import WireProbe
from export_typescript_parity import ID
from export_typescript_parity import OTHER_ID
from export_typescript_parity import TARGET
import httpx

ROOT = Path(__file__).resolve().parents[1]
NODE_CLI = ROOT / "packages/typescript-client/dist/cli.js"
CREDENTIAL = "example-test-only-cli-key"


@contextmanager
def serve(probe: WireProbe) -> Iterator[str]:
    """Expose the shared recorder to real HTTP clients in both runtimes."""

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            size = int(self.headers.get("Content-Length", "0"))
            request = httpx.Request(
                self.command,  # type: ignore[arg-type]
                "http://127.0.0.1" + self.path,
                headers=dict(self.headers.items()),
                content=self.rfile.read(size),
            )
            try:
                response = probe.answer(request)
            except httpx.RemoteProtocolError:
                self.close_connection = True
                return
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response.content)))
            if location := response.headers.get("location"):
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = answer

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def environment(directory: Path) -> dict[str, str]:
    """Keep actual user credentials and proxy configuration out of the smoke run."""
    return {
        **{
            key: value
            for key, value in os.environ.items()  # noqa: TID251 — isolate a subprocess environment
            if not key.upper().startswith(("REMEMBER_", "REMEMBERSTACK_"))
        },
        "REMEMBER_CONFIG_DIR": str(directory),
        "NO_PROXY": "127.0.0.1,localhost",
        "PYTHONUTF8": "1",
    }


def invoke(
    command: list[str], argv: list[str], env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Invoke an installed entry point without shell expansion."""
    return subprocess.run(
        [*command, *argv],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )


def observed(process: subprocess.CompletedProcess[str]) -> tuple[int, Any, Any]:
    """Compare machine values instead of JSON whitespace and cursor diagnostics."""
    stdout = json.loads(process.stdout) if process.stdout else None
    errors = [line for line in process.stderr.splitlines() if line.startswith("{")]
    stderr = json.loads(errors[-1]) if errors else None
    return process.returncode, stdout, stderr


def traffic(probe: WireProbe) -> list[dict[str, Any]]:
    """Compare method, path, repeated arguments, auth and body independently of header order."""
    return [
        {
            "method": wire["method"],
            "path": wire["path"],
            "query": sorted(wire["query"], key=lambda pair: pair[0]),
            "authorization": wire["headers"].get("authorization"),
            "contentType": wire["contentType"],
            "idempotencyKey": wire["headers"].get("idempotency-key"),
            "body": wire["body"]
            if wire["contentType"] == "application/json"
            else wire["contentBase64"],
        }
        for wire, _, _ in probe.calls
    ]


def compare(
    *,
    commands: tuple[list[str], list[str]],
    argv: list[str],
    env: dict[str, str],
    probe: WireProbe,
    code: int,
    expected_error: str | None = None,
    account_origin: str | None = None,
    key: str = CREDENTIAL,
) -> None:
    """Check result envelopes, exit status, primary request, and credential redaction."""
    results = []
    for command in commands:
        probe.calls.clear()
        if account_origin is None:
            with serve(probe) as origin:
                process = invoke(command, [*argv, "--api-url", origin], env)
        else:
            process = invoke(command, argv, env)
        assert process.returncode == code, (
            argv,
            command[0],
            process.stdout,
            process.stderr,
        )
        assert key not in process.stderr, argv
        output = observed(process)
        if expected_error is not None:
            assert output[1] is None and output[2]["error"]["code"] == expected_error, (
                argv,
                output,
            )
        request = traffic(probe)
        assert request, argv
        results.append((output, request))
    assert results[0] == results[1], (argv, results)


def memory_cases(
    commands: tuple[list[str], list[str]], directory: Path, responses: dict[str, Any]
) -> None:
    """Exercise all tagged CLI routes plus the free-text query shortcut."""
    upload = directory / "fixture.md"
    upload.write_text("fixture", encoding="utf-8")
    references = directory / "references.ndjson"
    references.write_text(
        '{"kind":"cites","target":{"source_kind":"file","source_ref":"fixture.md"}}\n',
        encoding="utf-8",
    )
    env = {**environment(directory), "REMEMBER_API_KEY": CREDENTIAL}
    cases = [
        *CLI_COMMANDS.values(),
        "query fixture",
        "query text --combined fixture",
        "connectors list",
        "connectors add webhook --name fixture --config name=value",
        "connectors pause {id}",
        "connectors status {id}",
    ]
    for command in cases:
        args = [
            arg.format(id=ID, other_id=OTHER_ID, file=upload, references=references)
            for arg in shlex.split(command)
        ]
        for refuses in (False, True):
            compare(
                commands=commands,
                argv=["--json", *args] if refuses else [*args, "--json"],
                env=env,
                probe=WireProbe(responses=responses, refuses=refuses),
                code=int(refuses),
                expected_error="unauthorized" if refuses else None,
            )
    print(f"Memory CLI parity passed for {len(cases)} commands (success and HTTP 401).")


def usage_cases(commands: tuple[list[str], list[str]], directory: Path) -> None:
    """Ensure parsing and preflight refusals match before touching an API."""
    env = environment(directory)
    cases = (
        ([], 2, "invalid_arguments"),
        (["unknown-subcommand"], 2, "invalid_arguments"),
        (["projects"], 2, "invalid_arguments"),
        (["projects", "create"], 2, "invalid_arguments"),
        (["deployment", "--timeout", "nan"], 1, "invalid_configuration"),
        (["readiness", ID, "--poll-interval", "inf"], 2, "invalid_arguments"),
        (
            ["ingest", "sample.md", "--source-modified-at", "2026-01-01"],
            2,
            "invalid_arguments",
        ),
        (["query", "sql", "SELECT 1", "--parameters", "{}"], 2, "invalid_arguments"),
        (["documents", "references"], 2, "invalid_arguments"),
        (["documents", "forget", ID], 1, "confirmation_required"),
        (["projects", "list"], 1, "missing_credentials"),
        (["whoami"], 1, "missing_credentials"),
        (["ops"], 1, "command_unavailable"),
    )
    for argv, status, code in cases:
        results = [
            observed(invoke(command, ["--json", *argv], env)) for command in commands
        ]
        for result in results:
            assert (
                result[0] == status
                and result[1] is None
                and result[2]["error"]["code"] == code
            ), (argv, results)
        assert results[0] == results[1], (argv, results)
    for command in commands:
        invalid_tag = observed(
            invoke(
                command,
                ["documents", "search", "--tag", "dup", "--tag", "dup", "--json"],
                env,
            )
        )
        assert invalid_tag[0] == 2 and invalid_tag[1] is None, invalid_tag
        assert invalid_tag[2]["error"]["code"] == "invalid_arguments"
    print(f"CLI usage and preflight parity passed for {len(cases) + 1} cases.")


def signed_fixture(issuer: str, key_id: str) -> str:
    """Make an offline routing fixture. The test server is its only consumer."""
    payload = {
        "iss": issuer,
        "org": "example-org",
        "jti": key_id,
        "projects": "org:*",
        "permissions": ["account:read", "memory:read", "memory:write"],
        "exp": 2_000_000_000,
    }
    encoded = (
        base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    )
    return f"eyJhbGciOiJFZERTQSJ9.{encoded}.fixture"


class IssuerProbe(WireProbe):
    """Serve the issuer's published routes with deterministic local responses."""

    origin: str
    revoked: list[str]
    fixtures = {
        "/account/v1/orgs/example-org/projects": {"projects": []},
        f"/account/v1/orgs/example-org/projects/{ID}": {"id": ID, "name": "fixture"},
        f"/account/v1/orgs/example-org/projects/{ID}/spend-cap": {
            "project_id": ID,
            "monthly_subcap_credits": "4",
        },
        "/account/v1/orgs/example-org/keys": {"keys": []},
        "/account/v1/keys/self": {"id": "test-key", "projects": "org:*"},
    }

    def __init__(self) -> None:
        super().__init__(responses={}, refuses=False)
        self.revoked = []
        self.token_key_id = "test-key"
        self.refuse_revocation = False
        self.drop_token_once = False
        self.rate_limit_identity = False
        self.redirect_device = False
        self.mount_reply: tuple[int, dict[str, Any]] | None = None
        # Hold "discovery" or "session" until the check releases it.
        self.mount_hold: str | None = None
        self.held = Event()
        self.release = Event()
        self.mount_posts = 0
        self.refuse_mount_close = False

    def hold(self, stage: str) -> None:
        """Pause this request until released, when the check holds its stage."""
        if self.mount_hold == stage:
            self.held.set()
            self.release.wait(10)

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/.well-known/oauth-authorization-server":
            self.hold("discovery")
            return httpx.Response(
                200,
                json={
                    "issuer": self.origin,
                    "device_authorization_endpoint": self.origin + "/device",
                    "token_endpoint": self.origin + "/token",
                    "revocation_endpoint": self.origin + "/revoke",
                    "remember_account_endpoint": self.origin + "/account",
                    "remember_project_endpoint": self.origin + "/project",
                },
            )
        if path == "/device":
            if self.redirect_device:
                return httpx.Response(
                    302,
                    headers={
                        "location": self.origin.replace("127.0.0.1", "localhost")
                        + "/device"
                    },
                )
            assert parse_qs(request.content.decode()) == {"client_id": ["remember-cli"]}
            return httpx.Response(
                200,
                json={
                    "device_code": "only-for-local-tests",
                    "user_code": "TEST-CODE",
                    "verification_uri": self.origin + "/approve",
                    "expires_in": 15,
                    "interval": 1,
                },
            )
        if path == "/token":
            if self.drop_token_once:
                self.drop_token_once = False
                raise httpx.RemoteProtocolError(
                    "fixture disconnected before sending headers"
                )
            assert parse_qs(request.content.decode()) == {
                "client_id": ["remember-cli"],
                "device_code": ["only-for-local-tests"],
                "grant_type": ["urn:ietf:params:oauth:grant-type:device_code"],
            }
            return httpx.Response(
                200,
                json={
                    "token_type": "Bearer",
                    "access_token": signed_fixture(self.origin, self.token_key_id),
                    "default_project": ID,
                },
            )
        if path == "/revoke":
            vals = parse_qs(request.content.decode())
            assert vals["client_id"] == ["remember-cli"]
            if self.refuse_revocation:
                return httpx.Response(503, json={})
            self.revoked.extend(vals["token"])
            return httpx.Response(200, json={})
        if path == "/project":
            return httpx.Response(
                200, json={"api_url": self.origin, "project": ID, "name": "fixture"}
            )
        if path == "/account/v1/orgs/example-org/mount-sessions":
            assert (
                request.headers.get("authorization")
                == f"Bearer {signed_fixture(self.origin, 'test-key')}"
            )
            body = json.loads(request.content)
            assert body["project_id"] == ID and body["idempotency_key"]
            self.mount_posts += 1
            self.hold("session")
            if self.mount_reply is not None:
                status, refusal = self.mount_reply
                return httpx.Response(status, json=refusal)
            return httpx.Response(
                201,
                json={
                    "session_id": MOUNT_SESSION,
                    "ticket": "fixture-private-ticket",
                    "expires_at": "2032-01-01T00:00:00Z",
                },
            )
        if path == "/account/v1/keys/self" and self.rate_limit_identity:
            key = signed_fixture(self.origin, "test-key")
            return httpx.Response(429, json={"detail": f"retry later: {key}"})
        if path.startswith("/account/"):
            assert (
                request.headers.get("authorization")
                == f"Bearer {signed_fixture(self.origin, 'test-key')}"
            )
            wire = {
                "method": request.method,
                "path": path,
                "headers": request.headers,
                "query": list(request.url.params.multi_items()),
                "contentType": request.headers.get("Content-Type"),
                "body": json.loads(request.content) if request.content else None,
                "contentBase64": base64.b64encode(request.content).decode(),
                "idempotencyKey": request.headers.get("Idempotency-Key"),
            }
            status = 200
            if self.refuses:
                status = 401
                response = {"detail": "contract credential refused"}
            elif request.method == "POST" and path.endswith("/projects"):
                assert wire["idempotencyKey"] == "fixture-order"
                response = {"project": {"id": ID, "name": "fixture", "slug": "fixture"}}
            elif request.method == "POST" and path.endswith("/provision"):
                assert wire["idempotencyKey"] == "fixture-order"
                status = 202
                response = {"deployment_id": ID, "request_id": ID}
            elif request.method == "POST" and path.endswith("/keys"):
                response = {"key": "new-key-returned-once", "id": ID}
            elif request.method == "DELETE":
                self.hold("close")
                if self.refuse_mount_close:
                    status = 401
                    response = {"detail": "fixture close refused"}
                else:
                    response = {"revoked": True}
            else:
                response = self.fixtures[path]
            self.calls.append((wire, response, status))
            return httpx.Response(status, json=response)
        return httpx.Response(404, json={"detail": "unknown fixture route"})


def account_cases(commands: tuple[list[str], list[str]], directory: Path) -> None:
    """Exercise project and key commands using a signed fixture, without storing it."""
    probe = IssuerProbe()
    with serve(probe) as origin:
        probe.origin = origin
        key = signed_fixture(origin, "test-key")
        env = {**environment(directory), "REMEMBER_API_KEY": key}
        cases = (
            "projects list",
            f"projects show {ID}",
            "projects create --name fixture --monthly-cap 4 --idempotency-key fixture-order",
            f"projects set-cap {ID} --monthly-cap 4",
            f"projects provision {ID} --idempotency-key fixture-order",
            "keys list",
            f"keys create --name fixture --project {ID} --permission memory:read --default-project {ID} --lifetime-days 30",
            f"keys revoke {ID}",
        )
        for case in cases:
            for refuses in (False, True):
                probe.refuses = refuses
                compare(
                    commands=commands,
                    argv=[*shlex.split(case), "--json"],
                    env=env,
                    probe=probe,
                    code=int(refuses),
                    expected_error="unauthorized" if refuses else None,
                    account_origin=origin,
                    key=key,
                )
        probe.refuses = False
        create = shlex.split(cases[2])
        for command in commands:
            human = invoke(command, create, env)
            assert human.returncode == 0, human.stderr
            assert human.stdout == f"Project: fixture ({ID})\n"
            assert not human.stderr, human.stderr
            machine = invoke(command, [*create, "--json"], env)
            assert machine.returncode == 0, machine.stderr
            assert json.loads(machine.stdout) == {
                "project": {"id": ID, "name": "fixture", "slug": "fixture"}
            }
            assert not machine.stderr, machine.stderr
    print(
        f"Account CLI parity passed for {len(cases)} commands (success and HTTP 401)."
    )


def device_cases(commands: tuple[list[str], list[str]], directory: Path) -> None:
    """Verify Node sign-in and Python credential interoperability on POSIX."""
    if sys.platform == "win32":
        print(
            "Device credential files require POSIX; API-key cases ran on this platform."
        )
        return
    probe = IssuerProbe()
    with serve(probe) as origin:
        probe.origin = origin
        key = signed_fixture(origin, "test-key")
        identity = []
        for index, command in enumerate(commands):
            store = directory / f"credentials-{index}"
            env = environment(store)
            probe.drop_token_once = True
            login = invoke(command, ["login", "--json", "--issuer", origin], env)
            assert not probe.drop_token_once
            receipt = observed(login)
            assert receipt[0] == 0 and receipt[1]["key_id"] == "test-key", receipt
            assert "Waiting for approval" in login.stderr and key not in (
                login.stdout + login.stderr
            )
            assert (store / "credentials.json").stat().st_mode & 0o777 == 0o600
            # Read and update the first client's credentials through the other CLI.
            other = commands[1 - index]
            switched = observed(invoke(other, ["switch", "--json", "fixture"], env))
            assert switched == (0, {"project": ID, "name": "fixture"}, None), switched
            who = observed(invoke(other, ["whoami", "--json"], env))
            assert who[0] == 0 and who[1]["default_project"] == ID, who
            if index == 0:
                probe.rate_limit_identity = True
                limited = invoke(other, ["whoami", "--json"], env)
                probe.rate_limit_identity = False
                assert limited.returncode == 0 and key not in limited.stderr
                assert "[redacted]" in limited.stderr
            removed = observed(invoke(other, ["logout", "--json"], env))
            assert removed == (0, {"removed": True}, None), removed
            assert not (store / "credentials.json").exists(), store
            identity.append((receipt, who))
        assert identity[0] == identity[1], identity
        assert probe.revoked == [key, key], probe.revoked
        probe.redirect_device = True
        for command in commands:
            env = environment(directory / "redirect")
            error = observed(
                invoke(command, ["login", "--issuer", origin, "--json"], env)
            )
            assert error[0] == 1 and error[1] is None, error
            assert error[2]["error"]["code"] == "issuer_error", error
            assert "cross-origin" in error[2]["error"]["detail"], error
            assert not (Path(env["REMEMBER_CONFIG_DIR"]) / "credentials.json").exists()
    print(
        "Device sign-in, project switching, identity and revocation match across credential files."
    )


def credential_recovery(commands: tuple[list[str], list[str]], directory: Path) -> None:
    """A cross-process recovery revokes the replaced key and keeps the new key live."""
    if sys.platform == "win32":
        return
    probe = IssuerProbe()
    with serve(probe) as origin:
        probe.origin = origin
        env = environment(directory / "rotation")
        python, node = commands
        argv = ["--json", "login", "--issuer", origin]
        assert invoke(python, argv, env).returncode == 0
        probe.token_key_id = "replacement-key"
        probe.refuse_revocation = True
        replacement = invoke(node, argv, env)
        assert observed(replacement)[1]["key_id"] == "replacement-key", (
            replacement.stderr
        )
        assert "could not be revoked yet" in replacement.stderr
        journal = Path(env["REMEMBER_CONFIG_DIR"]) / "pending-revocation.json"
        assert journal.is_file() and journal.stat().st_mode & 0o777 == 0o600
        probe.refuse_revocation = False
        # The next Python command should settle the journal written by Node.
        assert invoke(python, ["--help"], env).returncode == 0
        assert not journal.exists()
        assert probe.revoked == [signed_fixture(origin, "test-key")]
        assert observed(invoke(node, ["--json", "logout"], env)) == (
            0,
            {"removed": True},
            None,
        )
        assert probe.revoked == [
            signed_fixture(origin, key) for key in ["test-key", "replacement-key"]
        ]
    print("Python recovered a deferred revocation written by Node.")


MOUNT_SESSION = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


def mount_cases(commands: tuple[list[str], list[str]], directory: Path) -> None:
    """Check that the CLI hands mountable a one-time stdin ticket and redacts it."""
    if sys.platform == "win32":
        return
    executable = directory / "mountable"
    executable.write_text(
        """#!/bin/sh
if [ "$1" = unmount ]; then exit 0; fi
if [ "$1" != mount ] || [ "$2" != --ticket-stdin ] || [ "$3" != --json ]; then exit 90; fi
IFS= read -r ticket
if [ "$ticket" != fixture-private-ticket ]; then exit 91; fi
if [ -n "$REMEMBER_API_KEY" ]; then exit 92; fi
trap 'printf "fixture mount cleanup finished\\n" >&2; exit 0' INT TERM
printf '{"event":"mounted","path":"%s","echo":"%s"}\n' "${REMEMBER_TEST_MOUNT_PATH:-$4}" "$ticket"
printf '%s\\n' '{"diagnostic":"fixture-private-\\u0074icket"}' >&2
if [ "$REMEMBER_TEST_MOUNT_INTERRUPT" = yes ]; then
    while sleep 0.1; do :; done
fi
if [ "$REMEMBER_TEST_MOUNT_CHATTER" = yes ]; then
    while sleep 0.1; do printf '{"event":"tick"}\n'; done
fi
# Descendants that outlive the fixture and keep its pipes open.
if [ "$REMEMBER_TEST_MOUNT_ORPHAN" = yes ]; then
    sleep 30 &
    echo $! >> "$REMEMBER_TEST_ORPHANS"
fi
if [ "$REMEMBER_TEST_MOUNT_ORPHAN_INVALID" = yes ]; then
    (sleep 0.3; printf 'not JSON\n'; exec sleep 30) &
    echo $! >> "$REMEMBER_TEST_ORPHANS"
fi
if [ "$REMEMBER_TEST_MOUNT_NOISE" = yes ]; then
    while sleep 0.1; do printf 'fixture diagnostic\n' >&2; done
fi
""",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    probe = IssuerProbe()
    with serve(probe) as origin:
        probe.origin = origin
        env = environment(directory)
        env["PATH"] = str(directory) + os.pathsep + env["PATH"]
        env["REMEMBER_API_KEY"] = signed_fixture(origin, "test-key")
        env["REMEMBER_PROJECT"] = ID
        session_path = f"/account/v1/orgs/example-org/mount-sessions/{MOUNT_SESSION}"

        def closes() -> list[str]:
            return [
                wire["path"] for wire, _, _ in probe.calls if wire["method"] == "DELETE"
            ]

        for command in commands:
            before = len(closes())
            mounted = invoke(command, ["mount", "--json", str(directory)], env)
            assert observed(mounted) == (
                0,
                {
                    "event": "mounted",
                    "path": str(directory.resolve()),
                    "echo": "[redacted]",
                    "session_id": MOUNT_SESSION,
                },
                {"diagnostic": "[redacted]"},
            ), mounted.stderr
            # The mount closed its own session when mountable exited.
            assert closes()[before:] == [session_path], closes()
            assert observed(
                invoke(command, ["unmount", "--json", str(directory)], env)
            ) == (0, {"unmounted": True}, None)
        # A refusal keeps the control plane's code but never its text, and
        # retryability follows the HTTP status.
        for status, refusal_code, retryable in [
            (409, "project.offboarding", False),
            (403, "project_not_covered", False),
            (503, "mount_session.unavailable", True),
        ]:
            probe.mount_reply = (
                status,
                {
                    "detail": {
                        "code": refusal_code,
                        "message": "fixture-private-ticket",
                        "retryable": not retryable,
                    }
                },
            )
            for command in commands:
                refused = invoke(command, ["mount", "--json", str(directory)], env)
                code, stdout, error = observed(refused)
                assert (code, stdout) == (1, None), refused.stderr
                assert (
                    error["error"]["code"],
                    error["error"]["status_code"],
                    error["error"]["retryable"],
                ) == (refusal_code, status, retryable), refused.stderr
                assert "fixture-private-ticket" not in refused.stdout + refused.stderr
        # A valid session ID is closed even when another field is invalid.
        probe.mount_reply = (
            201,
            {
                "session_id": MOUNT_SESSION,
                "ticket": "fixture-private-ticket",
                "expires_at": 2**64,
            },
        )
        for command in commands:
            before = len(closes())
            invalid = invoke(command, ["mount", "--json", str(directory)], env)
            assert observed(invalid)[:2] == (1, None), invalid.stderr
            assert closes()[before:] == [session_path], closes()
        probe.mount_reply = None
        # Ctrl-C during discovery creates no session; during the session
        # request, the issued session is closed without mounting.
        for stage in ["discovery", "session"]:
            probe.mount_hold = stage
            for command in commands:
                posts, before = probe.mount_posts, len(closes())
                probe.held.clear()
                probe.release.clear()
                with subprocess.Popen(
                    [*command, "mount", "--json", str(directory)],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding="utf-8",
                    start_new_session=True,
                ) as process:
                    try:
                        assert probe.held.wait(10), f"no {stage} request"
                        os.killpg(process.pid, signal.SIGINT)
                        time.sleep(0.2)  # Let the CLI record the signal first.
                        probe.release.set()
                        stdout, stderr = process.communicate(timeout=20)
                        assert process.returncode == 130 and not stdout, stderr
                    finally:
                        probe.release.set()
                        with suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                issued = stage == "session"
                assert probe.mount_posts - posts == (1 if issued else 0), stage
                assert closes()[before:] == ([session_path] if issued else []), stage
        probe.mount_hold = None
        # A descendant holding mountable's pipes after it exits cannot hold
        # the close or the exit, even when it then prints invalid output.
        orphans = directory / "orphans"
        try:
            for command in commands:
                for mode, code in [("ORPHAN", 0), ("ORPHAN_INVALID", 1)]:
                    before, started = len(closes()), time.monotonic()
                    orphaned = invoke(
                        command,
                        ["mount", "--json", str(directory)],
                        {
                            **env,
                            f"REMEMBER_TEST_MOUNT_{mode}": "yes",
                            "REMEMBER_TEST_ORPHANS": str(orphans),
                        },
                    )
                    assert orphaned.returncode == code, (mode, orphaned.stderr)
                    assert time.monotonic() - started < 10, mode
                    assert closes()[before:] == [session_path], closes()
        finally:
            for pid in orphans.read_text().split() if orphans.exists() else []:
                with suppress(ProcessLookupError):
                    os.kill(int(pid), signal.SIGKILL)
        # A refused close with stderr's reader gone keeps a finished mount's
        # exit status. The close is held until the reader is gone, so the
        # recovery hint is the first write to the closed pipe.
        probe.refuse_mount_close = True
        probe.mount_hold = "close"
        try:
            for command in commands:
                probe.held.clear()
                probe.release.clear()
                before = len(closes())
                with subprocess.Popen(
                    [*command, "mount", "--json", str(directory)],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding="utf-8",
                    start_new_session=True,
                ) as process:
                    try:
                        assert process.stdout is not None
                        assert process.stderr is not None
                        assert select.select([process.stdout], [], [], 10)[0]
                        line = process.stdout.readline()
                        assert json.loads(line)["event"] == "mounted"
                        assert probe.held.wait(10), "no close request"
                        process.stderr.close()
                        probe.release.set()
                        assert process.wait(timeout=20) == 0
                    finally:
                        probe.release.set()
                        with suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                assert closes()[before:] == [session_path], closes()
        finally:
            probe.mount_hold = None
            probe.refuse_mount_close = False
        # mountable's own spelling of the mountpoint, such as a Windows drive
        # root, is the mount: the wrappers do not compare it with theirs.
        for command in commands:
            respelled = invoke(
                command,
                ["mount", "--json", str(directory)],
                {**env, "REMEMBER_TEST_MOUNT_PATH": "X:\\\\"},  # JSON-escaped
            )
            assert respelled.returncode == 0, respelled.stderr
            event = json.loads(respelled.stdout.splitlines()[0])
            assert event["path"] == "X:\\" and event["session_id"] == MOUNT_SESSION
        # Closed output readers: stdout ends the mount; stderr loses only
        # diagnostics. Either way the session is closed.
        for command in commands:
            for stream in ["stdout", "stderr"]:
                before = len(closes())
                noise = "CHATTER" if stream == "stdout" else "NOISE"
                with subprocess.Popen(
                    [*command, "mount", "--json", str(directory)],
                    env={**env, f"REMEMBER_TEST_MOUNT_{noise}": "yes"},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding="utf-8",
                    start_new_session=True,
                ) as process:
                    try:
                        assert process.stdout is not None
                        assert process.stderr is not None
                        assert select.select([process.stdout], [], [], 10)[0]
                        line = process.stdout.readline()
                        assert json.loads(line)["event"] == "mounted"
                        getattr(process, stream).close()
                        if stream == "stderr":
                            time.sleep(0.5)  # Several diagnostics hit the closed pipe.
                            os.killpg(process.pid, signal.SIGINT)
                        assert process.wait(timeout=20) != 0, stream
                    finally:
                        with suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                assert closes()[before:] == [session_path], (stream, closes())
        # A terminal's Ctrl-C reaches the whole process group; Node also
        # forwards a Ctrl-C that reached only itself.
        env["REMEMBER_TEST_MOUNT_INTERRUPT"] = "yes"
        cases = [
            (commands[0], True, signal.SIGINT),
            (commands[1], True, signal.SIGINT),
            (commands[1], False, signal.SIGINT),
            # A supervisor's SIGTERM to the group also ends with a close.
            (commands[0], True, signal.SIGTERM),
            (commands[1], True, signal.SIGTERM),
        ]
        for command, group, signum in cases:
            before = len(closes())
            interrupt_case(command, directory, env, group=group, signum=signum)
            assert closes()[before:] == [session_path], closes()
    print(
        "Mount and unmount parity passed with ticket redaction and foreground interrupt cleanup."
    )


def interrupt_case(
    command: list[str],
    directory: Path,
    env: dict[str, str],
    *,
    group: bool,
    signum: signal.Signals,
) -> None:
    """Interrupt a foreground mount; the fixture mountable cleans up on SIGINT."""
    with subprocess.Popen(
        [*command, "mount", "--json", str(directory)],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        start_new_session=True,
    ) as process:
        try:
            assert process.stdout is not None
            assert select.select([process.stdout], [], [], 10)[0], "no mounted event"
            assert json.loads(process.stdout.readline())["event"] == "mounted"
            if group:
                os.killpg(process.pid, signum)
            else:
                process.send_signal(signum)
            stdout, stderr = process.communicate(timeout=10)
            code, status = (
                ("interrupted", 130) if signum == signal.SIGINT else ("terminated", 143)
            )
            assert process.returncode == status and not stdout, stderr
            assert "fixture mount cleanup finished" in stderr
            assert json.loads(stderr.splitlines()[-1])["error"]["code"] == code
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


UPLOAD_PART_SIZE = 20_000_000
UPLOAD_VERSION = {
    "deployment_id": ID,
    "doc_id": OTHER_ID,
    "version_id": ID,
    "content_hash": "a" * 64,
    "created": True,
    "mime": "application/pdf",
    "title": "big",
    "versioning_mode": "snapshot",
}


@contextmanager
def upload_host(calls: list[dict[str, Any]], *, refused_part: int) -> Iterator[str]:
    """A loopback fake of the hosted large-file upload and its storage (D183)."""

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            path, _, query = self.path.partition("?")
            remaining = int(self.headers.get("Content-Length", "0"))
            body = b""
            while remaining:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                remaining -= len(chunk)
                if not path.startswith("/storage"):
                    body += chunk
            call: dict[str, Any] = {
                "method": self.command,
                "path": path,
                "authorization": self.headers.get("Authorization"),
            }
            status, answer, headers = 404, {"detail": "Not Found"}, {}
            if path == "/uploads" and self.command == "POST":
                call["body"] = json.loads(body)
                size = call["body"]["size"]
                origin = f"http://127.0.0.1:{self.server.server_port}"
                status, answer = (
                    200,
                    {
                        "upload_id": "descriptor.mac",
                        "part_size": UPLOAD_PART_SIZE,
                        "expires_at": "2026-12-14T18:00:00Z",
                        "parts": [
                            {
                                "part_number": number,
                                "url": f"{origin}/storage/raw?partNumber={number}"
                                "&X-Amz-Signature=fixture",
                            }
                            for number in range(1, -(-size // UPLOAD_PART_SIZE) + 1)
                        ],
                    },
                )
            elif path == "/storage/raw" and self.command == "PUT":
                number = int(parse_qs(query)["partNumber"][0])
                call["part"] = number
                if number == refused_part:
                    status, answer = 403, {"detail": "signature expired"}
                else:
                    status, answer = 200, {}
                    headers = {"ETag": f'"etag-{number}"'}
            elif path == "/uploads/descriptor.mac/complete":
                call["body"] = json.loads(body)
                status, answer = 200, UPLOAD_VERSION
            elif path == "/uploads/descriptor.mac" and self.command == "DELETE":
                status, answer = 204, None
            calls.append(call)
            content = b"" if answer is None else json.dumps(answer).encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_POST = do_PUT = do_DELETE = answer

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def large_upload_cases(commands: tuple[list[str], list[str]], directory: Path) -> None:
    """A sparse file one byte over the cap goes through the large-file upload (D183)."""
    big = directory / "big.pdf"
    with big.open("wb") as file:
        file.truncate(100_000_001)
    env = {**environment(directory), "REMEMBER_API_KEY": CREDENTIAL}
    for json_mode, refused_part, code in ((False, 0, 0), (True, 3, 1)):
        results = []
        for command in commands:
            calls: list[dict[str, Any]] = []
            with upload_host(calls, refused_part=refused_part) as origin:
                argv = ["ingest", str(big), "--api-url", origin]
                process = invoke(command, ["--json", *argv] if json_mode else argv, env)
            assert process.returncode == code, (command[0], process.stderr)
            assert CREDENTIAL not in process.stderr
            parts = sorted(call["part"] for call in calls if "part" in call)
            assert all(
                call["authorization"] is None for call in calls if "part" in call
            ), calls
            api = [
                {key: value for key, value in call.items() if key != "authorization"}
                | {"authorized": call["authorization"] == f"Bearer {CREDENTIAL}"}
                for call in calls
                if "part" not in call
            ]
            if json_mode:
                stderr: Any = observed(process)[2]
            else:
                # Parts finish in any order, so the steps between may differ.
                lines = process.stderr.splitlines()
                steps = lines[1:-1]
                assert 1 <= len(steps) <= 10, lines
                assert all(
                    re.fullmatch(r"Uploaded \d+ of 100 MB \(\d+%\)", step)
                    for step in steps
                ), lines
                stderr = [lines[0], steps[-1], lines[-1]]
            if refused_part:
                # Which other parts started before the refusal depends on timing.
                assert parts.count(refused_part) == 1, parts
                parts = [refused_part]
            results.append((observed(process)[1], stderr, api, parts))
        assert results[0] == results[1], results
        if json_mode:
            assert results[0][1]["error"]["code"] == "upload_part_failed", results[0]
            assert results[0][2][-1]["method"] == "DELETE", results[0]
        else:
            assert results[0][1][0] == "Uploading big.pdf (100,000,001 bytes) in parts."
            assert results[0][3] == [1, 2, 3, 4, 5, 6], results[0]
    print("Large-file upload CLI parity passed (progress, parts, abort).")


def windows_mount_shim(node: list[str], directory: Path) -> None:
    """Exercise npm's Windows mountable layout without evaluating its command shim."""
    if sys.platform != "win32":
        return
    (directory / "mountable.cmd").write_text("@exit 97\n", encoding="utf-8")
    package = directory / "node_modules/mountable-cli"
    bin_path = package / "launcher/cli.cjs"
    bin_path.parent.mkdir(parents=True)
    (package / "package.json").write_text(
        '{"name":"mountable-cli","bin":{"mountable":"launcher/cli.cjs"}}',
        encoding="utf-8",
    )
    bin_path.write_text(
        """const [command, useTicket, machine, path] = process.argv.slice(2);
if (command !== "unmount") {
  let ticket = "";
  process.stdin.on("data", bytes => { ticket += bytes; });
  process.stdin.on("end", () => {
    if (useTicket !== "--ticket-stdin" || machine !== "--json" || ticket.trim() !== "fixture-private-ticket") {
      process.exitCode = 91;
      return;
    }
    console.log(JSON.stringify({event: "mounted", path}));
  });
}
""",
        encoding="utf-8",
    )
    probe = IssuerProbe()
    with serve(probe) as origin:
        probe.origin = origin
        env = environment(directory)
        env["PATH"] = str(directory) + os.pathsep + env["PATH"]
        env["REMEMBER_API_KEY"] = signed_fixture(origin, "test-key")
        env["REMEMBER_PROJECT"] = ID
        result = observed(invoke(node, ["mount", "--json", str(directory)], env))
        assert result == (
            0,
            {
                "event": "mounted",
                "path": str(directory.resolve()),
                "session_id": MOUNT_SESSION,
            },
            None,
        ), result
        assert observed(invoke(node, ["unmount", "--json", str(directory)], env)) == (
            0,
            {"unmounted": True},
            None,
        )
    print("The Windows npm mountable launcher accepted the one-time stdin ticket.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node-cli", type=Path, default=NODE_CLI)
    args = parser.parse_args()
    commands = ([sys.executable, "-m", "remember"], ["node", str(args.node_cli)])
    with TemporaryDirectory(prefix="remember-cli-parity-") as temp:
        directory = Path(temp)
        responses = json.loads(TARGET.read_text(encoding="utf-8"))["responses"]
        usage_cases(commands, directory)
        memory_cases(commands, directory, responses)
        large_upload_cases(commands, directory)
        account_cases(commands, directory)
        device_cases(commands, directory)
        credential_recovery(commands, directory)
        mount_cases(commands, directory)
        windows_mount_shim(commands[1], directory)


if __name__ == "__main__":
    main()
