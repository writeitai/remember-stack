"""Import local Claude Code and Codex transcripts into RememberStack.

Reads local JSONL session transcripts, keeps only user and assistant text turns,
applies best-effort regex redaction for common secret patterns, renders one
Markdown document per session in the turn format of
/docs/guides/ingest-conversations, and ingests with a stable source identity
per session so re-runs skip unchanged sessions and update grown ones.

Default mode is a dry run that lists matching sessions and rendered byte sizes
without making any network requests.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from datetime import time as dt_time
from datetime import timezone
import json
import os
from pathlib import Path
import re

from remember import Client

UTC = timezone.utc
SOURCE_KIND = "agent-session"

_XML_TAG_NAMES = (
    "system-reminder",
    "local-command-caveat",
    "command-name",
    "command-message",
    "local-command-stdout",
    "bash-input",
    "bash-stdout",
    "bash-stderr",
    "task-notification",
    "teammate-message",
    "environment_context",
    "permissions instructions",
    "user_instructions",
    "INSTRUCTIONS",
    "collaboration_mode",
    "skills_instructions",
    "turn_aborted",
    "codex_internal_context",
)
_XML_BLOCK_PATTERNS = tuple(
    re.compile(rf"<{re.escape(tag)}(?:\s+[^>]*)?>\s*.*?\s*</{re.escape(tag)}>", re.S)
    for tag in _XML_TAG_NAMES
)
_UNWRAP_TAG_PATTERN = re.compile(r"</?(?:command-args|pasted_content)(?:\s+[^>]*)?>")
_AGENTS_MD_PREFIX = "# AGENTS.md instructions for "

_SECRET_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.S,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(
            r"\b(?:"
            r"sk-[A-Za-z0-9_-]{16,}"
            r"|sk_(?:live|test)_[A-Za-z0-9]{12,}"
            r"|rk_(?:live|test)_[A-Za-z0-9]{12,}"
            r"|rmb_[A-Za-z0-9_-]{8,}"
            r"|gh[pousr]_[A-Za-z0-9_]{16,}"
            r"|github_pat_[A-Za-z0-9_]{16,}"
            r"|glpat-[A-Za-z0-9_-]{16,}"
            r"|xox[baprs]-[A-Za-z0-9-]{10,}"
            r"|AIza[0-9A-Za-z_-]{20,}"
            r"|A[KS]IA[0-9A-Z]{16}"
            r"|hf_[A-Za-z0-9]{16,}"
            r"|eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}"
            r")\b"
        ),
        "[REDACTED_TOKEN]",
    ),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{16,}"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^\s/:@]*:[^\s/@]+@"),
        r"\1[REDACTED_CREDENTIALS]@",
    ),
    (
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIALS?)[A-Z0-9_]*)"
            r"([\"']?\s*[=:]\s*[\"']?)(?!\[REDACTED)([^\s\"',;]{8,})([\"']?)"
        ),
        r"\1\2[REDACTED]\4",
    ),
)

_TOOL_LABELS: dict[str, str] = {"claude": "Claude Code", "codex": "Codex"}


@dataclass(frozen=True)
class Turn:
    """One rendered user or assistant utterance."""

    at: datetime
    speaker: str
    text: str


@dataclass(frozen=True)
class AgentSession:
    """Parsed conversation session ready to filter and render."""

    tool: str
    session_id: str
    cwd: str | None
    source_file: Path
    turns: tuple[Turn, ...]

    @property
    def tool_label(self) -> str:
        """Human-readable tool name."""
        return _TOOL_LABELS[self.tool]

    @property
    def project_name(self) -> str:
        """Short folder name for the session's working directory."""
        if not self.cwd:
            return "unknown"
        name = Path(self.cwd).name
        return name or self.cwd

    @property
    def latest_turn_at(self) -> datetime:
        """UTC timestamp of the newest turn in the session."""
        return max(turn.at for turn in self.turns)

    @property
    def source_ref(self) -> str:
        """Stable lineage identifier within RememberStack."""
        return f"{self.tool}/{self.session_id}"


def redact_secrets(text: str) -> str:
    """Apply best-effort regex redaction for common secret patterns."""
    cleaned = text
    for pattern, replacement in _SECRET_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _strip_harness_boilerplate(text: str, *, is_user: bool) -> str:
    """Remove tool-injected XML/instruction wrappers from user messages."""
    if not is_user:
        return text.strip()
    stripped = text.lstrip()
    if stripped.startswith(
        (
            _AGENTS_MD_PREFIX,
            "Another Claude session sent a message:",
            "<teammate-message",
            "[Request interrupted",
        )
    ):
        return ""
    cleaned = text
    for pattern in _XML_BLOCK_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    cleaned = _UNWRAP_TAG_PATTERN.sub(" ", cleaned)
    if cleaned.lstrip().startswith("[Request interrupted"):
        return ""
    return cleaned.strip()


def _parse_timestamp(raw: object, *, fallback: datetime) -> datetime:
    """Parse an ISO-8601 timestamp into UTC, falling back cleanly."""
    if not isinstance(raw, str) or not raw.strip():
        return fallback
    candidate = raw.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return fallback
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _file_mtime_utc(path: Path) -> datetime:
    """Return a file's modification time as a timezone-aware UTC datetime."""
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def _iter_jsonl(path: Path) -> list[dict[str, object]]:
    """Read JSON object lines from a transcript file, skipping malformed lines."""
    records: list[dict[str, object]] = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                records.append(parsed)
    return records


def _extract_text_parts(
    content: object, *, allowed_block_types: frozenset[str], is_user: bool
) -> str:
    """Extract plain text from string or block-list message content."""
    parts: list[str] = []
    if isinstance(content, str):
        cleaned = _strip_harness_boilerplate(content, is_user=is_user)
        if cleaned:
            parts.append(cleaned)
    elif isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") not in allowed_block_types:
                continue
            raw_text = item.get("text")
            if isinstance(raw_text, str):
                cleaned = _strip_harness_boilerplate(raw_text, is_user=is_user)
                if cleaned:
                    parts.append(cleaned)
    return " ".join(parts).strip()


def parse_claude_session(path: Path) -> AgentSession | None:
    """Parse one Claude Code JSONL transcript into an AgentSession."""
    records = _iter_jsonl(path)
    if not records:
        return None
    fallback_time = _file_mtime_utc(path)
    session_id = path.stem
    cwd: str | None = None
    turns: list[Turn] = []
    last_time = fallback_time

    for record in records:
        rec_session_id = record.get("sessionId")
        if isinstance(rec_session_id, str) and rec_session_id.strip():
            session_id = rec_session_id.strip()
        rec_cwd = record.get("cwd")
        if cwd is None and isinstance(rec_cwd, str) and rec_cwd.strip():
            cwd = rec_cwd.strip()

        if (
            record.get("isSidechain")
            or record.get("isMeta")
            or record.get("isCompactSummary")
            or record.get("isApiErrorMessage")
        ):
            continue

        rec_type = record.get("type")
        if rec_type == "attachment":
            att = record.get("attachment")
            if not isinstance(att, dict):
                continue
            if (
                att.get("type") != "queued_command"
                or att.get("commandMode") != "prompt"
            ):
                continue
            origin = att.get("origin") or record.get("origin")
            if not isinstance(origin, dict) or origin.get("kind") != "human":
                continue
            text = _extract_text_parts(
                att.get("prompt"), allowed_block_types=frozenset({"text"}), is_user=True
            )
            if not text:
                continue
            at = _parse_timestamp(
                record.get("timestamp") or att.get("timestamp"), fallback=last_time
            )
            last_time = at
            turns.append(Turn(at=at, speaker="User", text=text))
            continue

        if rec_type not in ("user", "assistant"):
            continue
        is_user = rec_type == "user"
        if is_user:
            origin = record.get("origin")
            if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
                continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        text = _extract_text_parts(
            message.get("content"),
            allowed_block_types=frozenset({"text"}),
            is_user=is_user,
        )
        if not text:
            continue
        at = _parse_timestamp(record.get("timestamp"), fallback=last_time)
        last_time = at
        speaker = "User" if is_user else _TOOL_LABELS["claude"]
        turns.append(Turn(at=at, speaker=speaker, text=text))

    if not turns:
        return None
    return AgentSession(
        tool="claude",
        session_id=session_id,
        cwd=cwd,
        source_file=path,
        turns=tuple(turns),
    )


def parse_codex_session(path: Path) -> AgentSession | None:
    """Parse one Codex JSONL transcript into an AgentSession."""
    records = _iter_jsonl(path)
    if not records:
        return None
    fallback_time = _file_mtime_utc(path)
    session_id = path.stem
    cwd: str | None = None
    turns: list[Turn] = []
    last_time = fallback_time
    saw_meta = False

    for record in records:
        rec_type = record.get("type")
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue

        if rec_type == "session_meta":
            if saw_meta:
                continue
            saw_meta = True
            if isinstance(payload.get("source"), dict):
                return None
            meta_id = payload.get("id") or payload.get("session_id")
            if isinstance(meta_id, str) and meta_id.strip():
                session_id = meta_id.strip()
            meta_cwd = payload.get("cwd")
            if cwd is None and isinstance(meta_cwd, str) and meta_cwd.strip():
                cwd = meta_cwd.strip()
            last_time = _parse_timestamp(
                payload.get("timestamp") or record.get("timestamp"), fallback=last_time
            )
            continue

        if rec_type == "turn_context":
            ctx_cwd = payload.get("cwd")
            if cwd is None and isinstance(ctx_cwd, str) and ctx_cwd.strip():
                cwd = ctx_cwd.strip()
            continue

        if rec_type != "response_item" or payload.get("type") != "message":
            continue
        role = payload.get("role")
        if role not in ("user", "assistant"):
            continue
        is_user = role == "user"
        text = _extract_text_parts(
            payload.get("content"),
            allowed_block_types=frozenset({"input_text", "output_text", "text"}),
            is_user=is_user,
        )
        if not text:
            continue
        at = _parse_timestamp(record.get("timestamp"), fallback=last_time)
        last_time = at
        speaker = "User" if is_user else _TOOL_LABELS["codex"]
        turns.append(Turn(at=at, speaker=speaker, text=text))

    if not turns:
        return None
    return AgentSession(
        tool="codex",
        session_id=session_id,
        cwd=cwd,
        source_file=path,
        turns=tuple(turns),
    )


def discover_sessions(
    *, tool: str, claude_dir: Path, codex_dir: Path
) -> list[AgentSession]:
    """Find and parse local Claude Code and Codex session transcripts."""
    sessions: list[AgentSession] = []
    if tool in ("all", "claude") and claude_dir.is_dir():
        for path in sorted(claude_dir.glob("*/*.jsonl")):
            session = parse_claude_session(path)
            if session is not None:
                sessions.append(session)
    if tool in ("all", "codex") and codex_dir.is_dir():
        for path in sorted(codex_dir.rglob("*.jsonl")):
            session = parse_codex_session(path)
            if session is not None:
                sessions.append(session)
    sessions.sort(key=lambda item: (item.latest_turn_at, item.tool, item.session_id))
    return sessions


def _normalize_path(raw: str) -> str:
    """Normalize a local filesystem path for reliable prefix comparison."""
    expanded = Path(raw).expanduser()
    if expanded.exists():
        return str(expanded.resolve())
    return os.path.normpath(str(expanded))


def _matches_project(cwd: str | None, project_filters: Sequence[str]) -> bool:
    """Return True if cwd matches or sits inside any selected project directory."""
    if not project_filters:
        return True
    if not cwd:
        return False
    norm_cwd = Path(_normalize_path(cwd))
    for project in project_filters:
        norm_project = Path(_normalize_path(project))
        if norm_cwd == norm_project or norm_cwd.is_relative_to(norm_project):
            return True
    return False


def parse_bound(raw: str, *, end_of_day: bool) -> datetime:
    """Parse a YYYY-MM-DD or ISO-8601 filter bound in UTC."""
    text = raw.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        day = datetime.strptime(text, "%Y-%m-%d").date()
        bound_time = dt_time(23, 59, 59, 999999) if end_of_day else dt_time(0, 0, 0)
        return datetime.combine(day, bound_time, tzinfo=UTC)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def filter_sessions(
    sessions: Sequence[AgentSession],
    *,
    projects: Sequence[str],
    since: datetime | None,
    until: datetime | None,
) -> list[AgentSession]:
    """Filter parsed sessions by project folder and UTC date range."""
    selected: list[AgentSession] = []
    for session in sessions:
        if not _matches_project(session.cwd, projects):
            continue
        latest = session.latest_turn_at
        if since is not None and latest < since:
            continue
        if until is not None and latest > until:
            continue
        selected.append(session)
    return selected


def render_session_markdown(session: AgentSession) -> str:
    """Render one session as Markdown in the ingest-conversations turn format."""
    title = (
        f"{session.tool_label} session — {session.project_name} ({session.session_id})"
    )
    lines = [
        f"# {title}",
        "",
        f"Participants: User, {session.tool_label}",
        f"Project: {session.cwd or 'unknown'}",
    ]
    turn_index = 0
    for turn in session.turns:
        redacted = redact_secrets(turn.text)
        single_line = " ".join(redacted.split())
        if not single_line:
            continue
        turn_index += 1
        stamp = turn.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines += ["", f"[t{turn_index} | {stamp}] {turn.speaker}: {single_line}"]
    return "\n".join(lines) + "\n"


def ingest_sessions(
    sessions: Sequence[AgentSession], *, client: Client, wait: bool
) -> list[tuple[AgentSession, str, bool]]:
    """Send rendered sessions to RememberStack and optionally wait for readiness."""
    outcomes: list[tuple[AgentSession, str, bool]] = []
    pending_version_ids: list[str] = []

    for session in sessions:
        markdown = render_session_markdown(session)
        title = f"{session.tool_label} session — {session.project_name} ({session.session_id})"
        version = client.ingest(
            content=markdown.encode("utf-8"),
            filename=f"{session.tool}-{session.session_id}.md",
            mime="text/markdown",
            title=title,
            source_kind=SOURCE_KIND,
            source_ref=session.source_ref,
            source_modified_at=session.latest_turn_at,
            versioning_mode="living",
        )
        version_id = str(version.version_id)
        outcomes.append((session, version_id, version.created))
        status = (
            f"new version (doc={version.doc_id}, version={version_id})"
            if version.created
            else f"unchanged, skipped (doc={version.doc_id}, version={version_id})"
        )
        print(f"{session.source_ref}: {status}")
        if version.created:
            pending_version_ids.append(version_id)

    if wait and pending_version_ids:
        print(
            f"Waiting for {len(pending_version_ids)} version(s) to become queryable..."
        )
        for start in range(0, len(pending_version_ids), 1000):
            client.wait_for_readiness(
                pending_version_ids[start : start + 1000], timeout=1800.0
            )
        print("Ready.")
    elif wait:
        print("No new versions to wait for.")

    return outcomes


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Import local Claude Code and Codex session transcripts into RememberStack. "
            "Dry run is the default; pass --send to ingest."
        )
    )
    parser.add_argument(
        "--tool",
        choices=("all", "claude", "codex"),
        default="all",
        help="Which agent transcripts to read (default: all).",
    )
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="Include sessions whose working directory is this folder or inside it. Repeatable.",
    )
    parser.add_argument(
        "--since",
        help="Include sessions whose latest turn is on or after YYYY-MM-DD or ISO-8601 time (UTC).",
    )
    parser.add_argument(
        "--until",
        help="Include sessions whose latest turn is on or before YYYY-MM-DD or ISO-8601 time (UTC).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="include_all",
        help="Include all local sessions without a --project or date filter.",
    )
    parser.add_argument(
        "--send",
        action="store_true",
        help="Ingest matching sessions into RememberStack (default is dry run).",
    )
    parser.add_argument(
        "--wait",
        action="store_true",
        help="With --send, wait until new versions finish processing.",
    )
    parser.add_argument(
        "--claude-dir",
        type=Path,
        default=Path.home() / ".claude" / "projects",
        help="Claude Code projects directory (default: ~/.claude/projects).",
    )
    parser.add_argument(
        "--codex-dir",
        type=Path,
        default=Path.home() / ".codex" / "sessions",
        help="Codex sessions directory (default: ~/.codex/sessions).",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[], Client] = Client.from_env,
) -> int:
    """Run the session importer CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not (args.project or args.since or args.until or args.include_all):
        parser.error(
            "Selection is opt-in: pass --project PATH, --since YYYY-MM-DD, "
            "--until YYYY-MM-DD, or --all (dry run is the default)."
        )

    since = parse_bound(args.since, end_of_day=False) if args.since else None
    until = parse_bound(args.until, end_of_day=True) if args.until else None

    sessions = discover_sessions(
        tool=args.tool,
        claude_dir=args.claude_dir.expanduser(),
        codex_dir=args.codex_dir.expanduser(),
    )
    matched = filter_sessions(sessions, projects=args.project, since=since, until=until)

    if not matched:
        print("No matching sessions found.")
        return 0

    if not args.send:
        total_bytes = 0
        print(f"Dry run — {len(matched)} matching session(s) (nothing sent):")
        for session in matched:
            rendered = render_session_markdown(session).encode("utf-8")
            size = len(rendered)
            total_bytes += size
            stamp = session.latest_turn_at.strftime("%Y-%m-%dT%H:%M:%SZ")
            print(
                f"  {session.source_ref} | {stamp} | {len(session.turns)} turns | "
                f"{size} bytes | {session.cwd or 'unknown'}"
            )
        print(f"Total: {len(matched)} session(s), {total_bytes} bytes.")
        print("Re-run with --send to ingest (secret redaction is best effort).")
        return 0

    with client_factory() as client:
        ingest_sessions(matched, client=client, wait=args.wait)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
