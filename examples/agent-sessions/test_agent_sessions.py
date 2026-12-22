"""Offline tests for the coding-agent session importer example."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
from typing import TypedDict
import uuid

import httpx
import import_sessions
import pytest

from remember import Client


class _IngestCall(TypedDict):
    params: dict[str, str]
    body: str
    created: bool


FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
CLAUDE_FIXTURES = FIXTURES_DIR / "claude" / "projects"
CODEX_FIXTURES = FIXTURES_DIR / "codex" / "sessions"
CURSOR_FIXTURES = FIXTURES_DIR / "cursor" / "projects"
ANTIGRAVITY_FIXTURES = FIXTURES_DIR / "antigravity" / "brain"
GROK_FIXTURES = FIXTURES_DIR / "grok" / "sessions"


def _copy_fixtures(tmp_path: Path) -> tuple[Path, Path]:
    """Copy synthetic fixtures to a temporary directory for mutation tests."""
    claude_dir = tmp_path / "claude" / "projects"
    codex_dir = tmp_path / "codex" / "sessions"
    shutil.copytree(CLAUDE_FIXTURES, claude_dir)
    shutil.copytree(CODEX_FIXTURES, codex_dir)
    return claude_dir, codex_dir


def test_parse_claude_keeps_only_user_and_assistant_text() -> None:
    """Drop meta, sidechain, thinking, tool_use, and tool_result blocks."""
    session = import_sessions.parse_claude_session(
        CLAUDE_FIXTURES / "-Users-dev-billing-app" / "cc-billing-001.jsonl"
    )
    assert session is not None
    assert session.tool == "claude"
    assert session.session_id == "cc-billing-001"
    assert session.cwd == "/Users/dev/billing-app"
    assert len(session.turns) == 3
    assert [turn.speaker for turn in session.turns] == [
        "User",
        "Claude Code",
        "Claude Code",
    ]

    rendered = import_sessions.render_session_markdown(session)
    assert "[t1 | 2026-09-17T09:30:05Z] User:" in rendered
    assert "[t2 | 2026-09-17T09:30:20Z] Claude Code:" in rendered
    assert "[t3 | 2026-09-17T09:31:00Z] Claude Code:" in rendered
    assert "Internal wrapper text" not in rendered
    assert "Ignore this system note" not in rendered
    assert "Private chain of thought" not in rendered
    assert "12 passed in 0.4s" not in rendered
    assert "Sidechain subagent note" not in rendered
    assert "sk-proj-example" not in rendered
    assert "[REDACTED_TOKEN]" in rendered


def test_parse_codex_keeps_only_user_and_assistant_text() -> None:
    """Drop developer prompts, boilerplate, reasoning, and tool calls/outputs."""
    codex_file = (
        CODEX_FIXTURES
        / "2026"
        / "09"
        / "18"
        / "rollout-2026-09-18T14-00-00-cx-billing-001.jsonl"
    )
    session = import_sessions.parse_codex_session(codex_file)
    assert session is not None
    assert session.tool == "codex"
    assert session.session_id == "cx-billing-001"
    assert session.cwd == "/Users/dev/billing-app"
    assert len(session.turns) == 2
    assert [turn.speaker for turn in session.turns] == ["User", "Codex"]

    rendered = import_sessions.render_session_markdown(session)
    assert "[t1 | 2026-09-18T14:00:10Z] User:" in rendered
    assert "[t2 | 2026-09-18T14:00:25Z] Codex:" in rendered
    assert "Developer system prompt" not in rendered
    assert "AGENTS.md instructions" not in rendered
    assert "<environment_context>" not in rendered
    assert "Reasoning trace" not in rendered
    assert "cat notes.md" not in rendered
    assert "ghp_1234567890" not in rendered
    assert "[REDACTED_TOKEN]" in rendered


def test_claude_skips_noise_and_keeps_queued_and_command_args() -> None:
    """Drop compact/error/task-notification/bash-stdout; keep queued prompts & args."""
    session = import_sessions.parse_claude_session(
        CLAUDE_FIXTURES / "-Users-dev-edge-cases" / "cc-edge-002.jsonl"
    )
    assert session is not None
    assert session.session_id == "cc-edge-002"
    assert [turn.speaker for turn in session.turns] == [
        "User",
        "User",
        "User",
        "Claude Code",
    ]
    rendered = import_sessions.render_session_markdown(session)
    assert "Run the migration check for October" in rendered
    assert "Pasted spec snippet." in rendered
    assert "<pasted_content" not in rendered
    assert "</pasted_content>" not in rendered
    assert "Keep the October cutoff." in rendered
    assert "Also notify finance after the check." in rendered
    assert "Compaction summary" not in rendered
    assert "API error message" not in rendered
    assert "Teammate agent output" not in rendered
    assert "Request interrupted" not in rendered
    assert "Subagent finished" not in rendered
    assert "Background task output" not in rendered
    assert "Peer agent message" not in rendered
    assert "<bash-input>" not in rendered
    assert "echo hi" not in rendered
    assert "<bash-stdout>" not in rendered
    assert "<bash-stderr>" not in rendered
    assert "warn" not in rendered


def test_codex_keeps_first_session_meta_and_skips_subagents() -> None:
    """Keep first session_meta ID, strip codex_internal_context, skip subagents."""
    fork_file = (
        CODEX_FIXTURES
        / "2026"
        / "09"
        / "19"
        / "rollout-2026-09-19T10-00-00-cx-fork-002.jsonl"
    )
    fork_session = import_sessions.parse_codex_session(fork_file)
    assert fork_session is not None
    assert fork_session.session_id == "cx-fork-002"
    assert fork_session.cwd == "/Users/dev/edge-cases"
    rendered = import_sessions.render_session_markdown(fork_session)
    assert "Internal goal wrapper" not in rendered
    assert "Check the October release checklist." in rendered

    subagent_file = (
        CODEX_FIXTURES
        / "2026"
        / "09"
        / "19"
        / "rollout-2026-09-19T10-05-00-cx-subagent-003.jsonl"
    )
    assert import_sessions.parse_codex_session(subagent_file) is None


def test_best_effort_secret_redaction_patterns() -> None:
    """Redact common API keys, Bearer headers, URL credentials, JWTs, and PEM blocks."""
    sample = (
        "API_KEY=secret_value_123456 "
        "AWS_SECRET_ACCESS_KEY=aws_secret_example_12345 "
        "SECRET_KEY=django_secret_example_12345 "
        "DB_PASSWORD=Sup3r!Secretvalue99 "
        "export API_KEY=abcd$efghijklmnop "
        'PASSWORD="correcthorse$battery#staple" '
        '{"password": "db_password_9876", "api_key": "json_api_key_5678"} '
        "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef "
        "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.sig123456 "
        "sk_live_example1234567890 rmb_example_key_1234 "
        "postgresql://alice:pgsecret@db.example.com/app "
        "redis://:redissecret@cache.example.com:6379/0 "
        "https://alice:supersecret@git.example.com/repo.git "
        "-----BEGIN RSA PRIVATE KEY-----\nABC\n-----END RSA PRIVATE KEY-----"
    )
    redacted = import_sessions.redact_secrets(sample)
    for leaked in (
        "secret_value_123456",
        "aws_secret_example_12345",
        "django_secret_example_12345",
        "Sup3r!Secretvalue99",
        "abcd$efghijklmnop",
        "correcthorse$battery#staple",
        "db_password_9876",
        "json_api_key_5678",
        "eyJhbGciOiJIUzI1NiJ9.abcdef",
        "eyJzdWIiOiIxMjM0In0.sig123456",
        "sk_live_example1234567890",
        "rmb_example_key_1234",
        "pgsecret",
        "redissecret",
        "supersecret",
        "BEGIN RSA PRIVATE KEY",
    ):
        assert leaked not in redacted
    assert "[REDACTED]" in redacted
    assert "[REDACTED_TOKEN]" in redacted
    assert "[REDACTED_CREDENTIALS]" in redacted
    assert "[REDACTED_PRIVATE_KEY]" in redacted


def test_opt_in_required_and_dry_run_makes_no_requests(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Require an explicit filter/--all and never call the client in dry-run mode."""
    with pytest.raises(SystemExit) as exc:
        import_sessions.main(
            ["--claude-dir", str(CLAUDE_FIXTURES), "--codex-dir", str(CODEX_FIXTURES)]
        )
    assert exc.value.code == 2

    called = False

    def fail_factory() -> Client:
        nonlocal called
        called = True
        raise AssertionError("client_factory must not run in dry-run mode")

    code = import_sessions.main(
        [
            "--project",
            "/Users/dev/billing-app",
            "--claude-dir",
            str(CLAUDE_FIXTURES),
            "--codex-dir",
            str(CODEX_FIXTURES),
            "--cursor-dir",
            str(CURSOR_FIXTURES),
            "--antigravity-dir",
            str(ANTIGRAVITY_FIXTURES),
            "--grok-dir",
            str(GROK_FIXTURES),
        ],
        client_factory=fail_factory,
    )
    assert code == 0
    assert not called
    out = capsys.readouterr().out
    assert "Dry run — 5 matching session(s) (nothing sent):" in out
    assert "claude/cc-billing-001" in out
    assert "cursor/cu-billing-001" in out
    assert "antigravity/ag-billing-001" in out
    assert "codex/cx-billing-001" in out
    assert "grok/gx-billing-001" in out


def test_project_and_date_filters() -> None:
    """Filter sessions by project folder and UTC date bounds."""
    sessions = import_sessions.discover_sessions(
        tool="all", claude_dir=CLAUDE_FIXTURES, codex_dir=CODEX_FIXTURES
    )
    assert len(sessions) == 4

    assert (
        len(
            import_sessions.filter_sessions(
                sessions, projects=["/Users/dev/other-repo"], since=None, until=None
            )
        )
        == 0
    )

    only_day_18 = import_sessions.filter_sessions(
        sessions,
        projects=["/Users/dev/billing-app"],
        since=import_sessions.parse_bound("2026-09-18", end_of_day=False),
        until=import_sessions.parse_bound("2026-09-18", end_of_day=True),
    )
    assert [item.source_ref for item in only_day_18] == ["codex/cx-billing-001"]


def test_send_deduplicates_unchanged_and_updates_grown_sessions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Re-runs skip unchanged sessions and send grown ones as new versions."""
    claude_dir, codex_dir = _copy_fixtures(tmp_path)
    deployment_id = str(uuid.uuid4())
    seen_hashes: dict[tuple[str, str], str] = {}
    doc_ids: dict[tuple[str, str], str] = {}
    ingest_calls: list[_IngestCall] = []
    readiness_calls: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ingest":
            params = dict(request.url.params)
            source_key = (params["source_kind"], params["source_ref"])
            content_hash = hashlib.sha256(request.content).hexdigest()
            doc_id = doc_ids.setdefault(source_key, str(uuid.uuid4()))
            created = seen_hashes.get(source_key) != content_hash
            seen_hashes[source_key] = content_hash
            version_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}:{content_hash}"))
            ingest_calls.append(
                {
                    "params": params,
                    "body": request.content.decode("utf-8"),
                    "created": created,
                }
            )
            return httpx.Response(
                200,
                json={
                    "deployment_id": deployment_id,
                    "doc_id": doc_id,
                    "version_id": version_id,
                    "content_hash": content_hash,
                    "created": created,
                    "mime": "text/markdown",
                    "title": params.get("title"),
                    "versioning_mode": params.get("versioning_mode"),
                },
            )
        if request.url.path == "/readiness":
            payload = json.loads(request.content.decode("utf-8"))
            readiness_calls.append(payload["version_ids"])
            return httpx.Response(
                200,
                json={
                    "ready": True,
                    "versions": [
                        {"version_id": vid, "ready": True, "stages": []}
                        for vid in payload["version_ids"]
                    ],
                    "capabilities": {
                        "pipeline": {
                            "required": True,
                            "ready": True,
                            "checked_at": "2026-09-17T09:35:00Z",
                            "reason": "ready",
                        },
                        "p1": {
                            "required": True,
                            "ready": True,
                            "checked_at": "2026-09-17T09:35:00Z",
                            "reason": "ready",
                        },
                        "live_graph": {
                            "required": True,
                            "ready": True,
                            "checked_at": "2026-09-17T09:35:00Z",
                            "reason": "ready",
                        },
                        "p3": {
                            "required": False,
                            "ready": False,
                            "checked_at": "2026-09-17T09:35:00Z",
                            "reason": "not_required",
                        },
                    },
                },
            )
        raise AssertionError(f"unexpected path: {request.url.path}")

    transport = httpx.MockTransport(handler)

    def make_client() -> Client:
        return Client(
            base_url="http://remember.test", api_key="rmb_test", transport=transport
        )

    base_args = [
        "--project",
        "/Users/dev/billing-app",
        "--claude-dir",
        str(claude_dir),
        "--codex-dir",
        str(codex_dir),
        "--cursor-dir",
        str(tmp_path / "no-cursor"),
        "--antigravity-dir",
        str(tmp_path / "no-antigravity"),
        "--grok-dir",
        str(tmp_path / "no-grok"),
        "--send",
        "--wait",
    ]

    # 1) Initial send creates two versions and waits for both.
    assert import_sessions.main(base_args, client_factory=make_client) == 0
    assert len(ingest_calls) == 2
    assert all(call["created"] is True for call in ingest_calls)
    assert all(
        call["params"]["source_kind"] == "agent-session"
        and call["params"]["versioning_mode"] == "living"
        for call in ingest_calls
    )
    assert len(readiness_calls) == 1
    assert len(readiness_calls[0]) == 2
    first_claude_body = str(ingest_calls[0]["body"])
    capsys.readouterr()

    # 2) Immediate re-run returns created=False for both and skips readiness wait.
    assert import_sessions.main(base_args, client_factory=make_client) == 0
    assert len(ingest_calls) == 4
    assert all(call["created"] is False for call in ingest_calls[2:])
    assert len(readiness_calls) == 1
    out_unchanged = capsys.readouterr().out
    assert out_unchanged.count("unchanged, skipped") == 2

    # 3) Growing the Claude Code session keeps its prefix byte-identical and creates a new version.
    claude_file = claude_dir / "-Users-dev-billing-app" / "cc-billing-001.jsonl"
    with claude_file.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "type": "user",
                    "sessionId": "cc-billing-001",
                    "cwd": "/Users/dev/billing-app",
                    "timestamp": "2026-09-17T09:32:00Z",
                    "message": {
                        "role": "user",
                        "content": "Also add a note that Dana owns the finance sign-off.",
                    },
                }
            )
            + "\n"
        )

    assert import_sessions.main(base_args, client_factory=make_client) == 0
    assert len(ingest_calls) == 6
    grown_call = ingest_calls[4]
    unchanged_call = ingest_calls[5]
    assert grown_call["params"]["source_ref"] == "claude/cc-billing-001"
    assert grown_call["created"] is True
    assert str(grown_call["body"]).startswith(first_claude_body)
    assert "[t4 | 2026-09-17T09:32:00Z] User: Also add a note" in str(
        grown_call["body"]
    )
    assert unchanged_call["params"]["source_ref"] == "codex/cx-billing-001"
    assert unchanged_call["created"] is False
    assert len(readiness_calls) == 2
    assert len(readiness_calls[1]) == 1


def test_parse_cursor_keeps_user_query_and_drops_tool_calls() -> None:
    """Drop Cursor tool calls, the tool catalog, and timestamps. Keep the query."""
    session = import_sessions.parse_cursor_session(
        CURSOR_FIXTURES
        / "Users-dev-billing-app"
        / "agent-transcripts"
        / "cu-billing-001"
        / "cu-billing-001.jsonl"
    )
    assert session is not None
    assert session.tool == "cursor"
    assert session.session_id == "cu-billing-001"
    assert session.cwd == "/Users/dev/billing-app"
    assert [turn.speaker for turn in session.turns] == ["User", "Cursor", "User"]
    rendered = import_sessions.render_session_markdown(session)
    assert "[t1 | 2026-09-17T09:30:00Z] User:" in rendered
    assert "[t2 | 2026-09-17T09:30:00Z] Cursor:" in rendered
    assert "invoice exporter moves to October" in rendered
    assert "pytest -q" not in rendered
    assert "tool output that must be dropped" not in rendered
    assert "<user_query>" not in rendered
    assert "sk-proj-example" not in rendered
    assert "[REDACTED_TOKEN]" in rendered

    edge = import_sessions.parse_cursor_session(
        CURSOR_FIXTURES
        / "Users-dev-edge-cases"
        / "agent-transcripts"
        / "cu-edge-002"
        / "cu-edge-002.jsonl"
    )
    assert edge is not None
    assert [turn.speaker for turn in edge.turns] == ["User", "Cursor"]
    edge_rendered = import_sessions.render_session_markdown(edge)
    assert "Keep the October cutoff." in edge_rendered
    assert "available_subagent_types" not in edge_rendered
    assert "explore" not in edge_rendered


def test_parse_antigravity_keeps_requests_and_model_replies() -> None:
    """Keep Antigravity requests and planner text. Drop tool output."""
    session = import_sessions.parse_antigravity_session(
        ANTIGRAVITY_FIXTURES
        / "ag-billing-001"
        / ".system_generated"
        / "logs"
        / "transcript.jsonl",
        cwd="/Users/dev/billing-app",
        session_id="ag-billing-001",
    )
    assert session is not None
    assert session.tool == "antigravity"
    assert [turn.speaker for turn in session.turns] == ["User", "Antigravity"]
    rendered = import_sessions.render_session_markdown(session)
    assert "Should the invoice exporter move to October?" in rendered
    assert "Finance approved the October billing migration date." in rendered
    assert "Created file" not in rendered
    assert "tool output that must be dropped" not in rendered
    assert "Private chain of thought" not in rendered
    assert "view_file" not in rendered
    assert "System note that must be dropped" not in rendered
    assert "<USER_REQUEST>" not in rendered


def test_parse_grok_drops_harness_and_skips_subagents() -> None:
    """Keep Grok user queries and assistant text. Skip subagent sessions."""
    session = import_sessions.parse_grok_session(
        GROK_FIXTURES / "billing-app" / "gx-billing-001" / "chat_history.jsonl"
    )
    assert session is not None
    assert session.tool == "grok"
    assert session.session_id == "gx-billing-001"
    assert session.cwd == "/Users/dev/billing-app"
    assert [turn.speaker for turn in session.turns] == ["User", "Grok"]
    rendered = import_sessions.render_session_markdown(session)
    assert "[t1 | 2026-09-19T08:05:00Z] User:" in rendered
    assert "Finance approved the October billing migration date." in rendered
    assert "You are a coding agent" not in rendered
    assert "<user_info>" not in rendered
    assert "tool output that must be dropped" not in rendered
    assert "Reminder that must be dropped" not in rendered
    assert "sk-proj-example" not in rendered
    assert "[REDACTED_TOKEN]" in rendered
    assert (
        import_sessions.parse_grok_session(
            GROK_FIXTURES / "edge-cases" / "gx-subagent-002" / "chat_history.jsonl"
        )
        is None
    )


def test_cursor_slug_resolves_one_directory_and_rejects_two(tmp_path: Path) -> None:
    """Resolve a Cursor project slug only when one workspace directory matches."""
    root = tmp_path / "Users"
    (root / "dev" / "billing-app").mkdir(parents=True)
    found = import_sessions.resolve_cursor_project_dir(
        "Users-dev-billing-app", anchors=[(root, "dev-billing-app")]
    )
    assert found == str((root / "dev" / "billing-app").resolve())

    ambiguous = tmp_path / "ambiguous"
    (ambiguous / "core_6").mkdir(parents=True)
    (ambiguous / "core-6").mkdir()
    assert (
        import_sessions.resolve_cursor_project_dir(
            "Users-core-6", anchors=[(ambiguous, "core-6")]
        )
        is None
    )


def test_discover_reads_new_tools_and_project_metadata() -> None:
    """Discover Cursor, Antigravity, and Grok fixtures with their workspace paths."""
    sessions = import_sessions.discover_sessions(
        tool="all",
        claude_dir=CLAUDE_FIXTURES,
        codex_dir=CODEX_FIXTURES,
        cursor_dir=CURSOR_FIXTURES,
        antigravity_dirs=[ANTIGRAVITY_FIXTURES],
        grok_dir=GROK_FIXTURES,
    )
    by_ref = {session.source_ref: session for session in sessions}
    assert by_ref["cursor/cu-billing-001"].cwd == "/Users/dev/billing-app"
    assert by_ref["antigravity/ag-billing-001"].cwd == "/Users/dev/billing-app"
    assert by_ref["grok/gx-billing-001"].cwd == "/Users/dev/billing-app"
    assert "grok/gx-subagent-002" not in by_ref
    billing = import_sessions.filter_sessions(
        sessions, projects=["/Users/dev/billing-app"], since=None, until=None
    )
    assert [item.source_ref for item in billing] == [
        "claude/cc-billing-001",
        "cursor/cu-billing-001",
        "antigravity/ag-billing-001",
        "codex/cx-billing-001",
        "grok/gx-billing-001",
    ]
