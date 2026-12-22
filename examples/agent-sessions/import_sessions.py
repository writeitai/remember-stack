"""Import local coding-agent transcripts into RememberStack.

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
from datetime import timedelta
from datetime import timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import unquote
from urllib.parse import urlparse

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

_TOOL_LABELS: dict[str, str] = {
    "claude": "Claude Code",
    "codex": "Codex",
    "cursor": "Cursor",
    "antigravity": "Antigravity",
    "grok": "Grok",
}
_CURSOR_CATALOG_TAGS = (
    "available_subagent_types",
    "available_subagent_models",
    "dynamic_tools",
    "dynamic_tool_namespaces",
)
_CURSOR_TIMESTAMP_BLOCK = re.compile(r"<timestamp>\s*.*?\s*</timestamp>", re.S)
_GROK_DROPPED_REASONS = frozenset(
    {"system_reminder", "compaction_meta", "task_completed"}
)
_ANTIGRAVITY_ASSISTANT_TYPES = frozenset({"PLANNER_RESPONSE", "GENERIC"})
_CHILD_DIR_CACHE: dict[str, tuple[Path, ...]] = {}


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


def _tag_bodies(text: str, tag: str) -> str:
    """Return the text inside every matching XML tag, joined by newlines."""
    pattern = re.compile(
        rf"<{re.escape(tag)}(?:\s[^>]*)?>\s*(.*?)\s*</{re.escape(tag)}>", re.S
    )
    bodies = [match.strip() for match in pattern.findall(text) if match.strip()]
    return "\n".join(bodies)


def _plain_blocks(content: object, *, block_type: str) -> str:
    """Join text blocks of one type from a string or block list."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict) or item.get("type") != block_type:
            continue
        raw_text = item.get("text")
        if isinstance(raw_text, str) and raw_text.strip():
            parts.append(raw_text)
    return "\n".join(parts)


def _parse_cursor_timestamp(raw: str, *, fallback: datetime) -> datetime:
    """Parse a Cursor `<timestamp>` value such as `Wednesday, Sep 23, 2026, 10:44 AM (UTC+2)`."""
    match = re.fullmatch(
        r"(.+?)\s*\(UTC(?:([+-])(\d{1,2})(?::(\d{2}))?)?\)\s*", raw.strip()
    )
    if match is None:
        return fallback
    try:
        naive = datetime.strptime(match.group(1).strip(), "%A, %b %d, %Y, %I:%M %p")
    except ValueError:
        return fallback
    sign, hours, minutes = match.group(2), match.group(3), match.group(4)
    if sign is None or hours is None:
        return naive.replace(tzinfo=UTC)
    offset_minutes = int(hours) * 60 + int(minutes or "0")
    if sign == "-":
        offset_minutes = -offset_minutes
    zoned = naive.replace(tzinfo=timezone(timedelta(minutes=offset_minutes)))
    return zoned.astimezone(UTC)


def _cursor_user_text(raw: str) -> str:
    """Keep the human query and drop Cursor's timestamp and tool-catalog wrappers."""
    query = _tag_bodies(raw, "user_query")
    if query:
        return _strip_harness_boilerplate(query, is_user=True)
    if any(f"<{tag}" in raw for tag in _CURSOR_CATALOG_TAGS):
        return ""
    cleaned = _CURSOR_TIMESTAMP_BLOCK.sub(" ", raw)
    return _strip_harness_boilerplate(cleaned, is_user=True)


def _cursor_slug_piece(name: str) -> str:
    """Encode one path component the way Cursor encodes a project folder name."""
    return name.replace("_", "-").replace(".", "-").replace(" ", "-")


def _cached_child_dirs(directory: Path) -> tuple[Path, ...]:
    """List child directories once per process, skipping symlinks."""
    key = str(directory)
    cached = _CHILD_DIR_CACHE.get(key)
    if cached is not None:
        return cached
    children: list[Path] = []
    try:
        for child in directory.iterdir():
            if child.is_symlink() or not child.is_dir():
                continue
            children.append(child)
    except OSError:
        children = []
    found = tuple(children)
    _CHILD_DIR_CACHE[key] = found
    return found


def _cursor_slug_anchors(slug: str) -> list[tuple[Path, str]]:
    """Map a Cursor project-folder slug to the filesystem roots that can contain it."""
    if slug.startswith("Users-"):
        return [(Path("/Users"), slug[len("Users-") :])]
    if slug.startswith("private-tmp-"):
        rest = slug[len("private-tmp-") :]
        return [(Path("/private/tmp"), rest), (Path("/tmp"), rest)]
    if slug.startswith("private-"):
        return [(Path("/private"), slug[len("private-") :])]
    if slug.startswith("tmp-"):
        return [(Path("/tmp"), slug[len("tmp-") :])]
    return []


def resolve_cursor_project_dir(
    slug: str, *, anchors: Sequence[tuple[Path, str]] | None = None
) -> str | None:
    """Return the workspace directory for a Cursor project folder, when it is unique.

    Cursor stores agent transcripts under a folder named by taking the absolute
    workspace path, dropping the leading slash, and replacing `/`, `_`, `.` and
    spaces with `-`. When more than one directory still matches, return None.
    """
    if anchors is None:
        anchors = _cursor_slug_anchors(slug)
    matches: list[str] = []

    def walk(directory: Path, remaining: str) -> None:
        if len(matches) > 1:
            return
        for child in _cached_child_dirs(directory):
            token = _cursor_slug_piece(child.name)
            if not token:
                continue
            if remaining == token:
                matches.append(str(child.resolve()))
                if len(matches) > 1:
                    return
                continue
            prefix = token + "-"
            if remaining.startswith(prefix):
                walk(child, remaining[len(prefix) :])

    for root, remaining in anchors:
        if not root.exists():
            continue
        if not remaining:
            matches.append(str(root.resolve()))
        else:
            walk(root, remaining)
        if len(set(matches)) > 1:
            return None
    unique = list(dict.fromkeys(matches))
    if len(unique) != 1:
        return None
    return unique[0]


def parse_cursor_session(path: Path, *, cwd: str | None = None) -> AgentSession | None:
    """Parse one Cursor agent transcript into an AgentSession.

    Keeps user and assistant text. Drops tool calls and the tool-catalog
    message Cursor prepends to some transcripts. Per-turn times come from the
    `<timestamp>` tag when Cursor wrote one.
    """
    records = _iter_jsonl(path)
    if not records:
        return None
    fallback_time = _file_mtime_utc(path)
    resolved_cwd = cwd
    for record in records:
        rec_cwd = record.get("cwd")
        if isinstance(rec_cwd, str) and rec_cwd.strip():
            resolved_cwd = rec_cwd.strip()
            break
    turns: list[Turn] = []
    last_time = fallback_time
    for record in records:
        role = record.get("role")
        if role not in ("user", "assistant"):
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        is_user = role == "user"
        raw = _plain_blocks(message.get("content"), block_type="text")
        if is_user:
            timestamp_match = re.search(
                r"<timestamp>\s*(.*?)\s*</timestamp>", raw, re.S
            )
            if timestamp_match is not None:
                last_time = _parse_cursor_timestamp(
                    timestamp_match.group(1), fallback=last_time
                )
            text = _cursor_user_text(raw)
        else:
            text = _strip_harness_boilerplate(raw, is_user=False)
        if not text:
            continue
        turns.append(
            Turn(
                at=last_time,
                speaker="User" if is_user else _TOOL_LABELS["cursor"],
                text=text,
            )
        )
    if not turns:
        return None
    return AgentSession(
        tool="cursor",
        session_id=path.stem,
        cwd=resolved_cwd,
        source_file=path,
        turns=tuple(turns),
    )


def _file_uri_to_path(value: str) -> str | None:
    """Convert a `file://` URI or absolute path into a filesystem path."""
    if value.startswith("/"):
        return value
    if not value.startswith("file:"):
        return None
    parsed = urlparse(value)
    path = unquote(parsed.path)
    if not path.startswith("/"):
        return None
    return path


def _load_antigravity_workspaces(path: Path) -> dict[str, str]:
    """Read conversation id to workspace path from Antigravity's metadata cache."""
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    conversations = parsed.get("conversations") if isinstance(parsed, dict) else None
    if not isinstance(conversations, dict):
        return {}
    workspaces: dict[str, str] = {}
    for conversation_id, item in conversations.items():
        if not isinstance(item, dict):
            continue
        summary = item.get("summary")
        if not isinstance(summary, dict):
            continue
        uris = summary.get("WorkspaceURIs")
        if not isinstance(uris, list):
            continue
        paths = [
            converted
            for uri in uris
            if isinstance(uri, str)
            for converted in [_file_uri_to_path(uri)]
            if converted is not None
        ]
        if len(paths) == 1:
            workspaces[str(conversation_id)] = paths[0]
    return workspaces


def _cwd_from_antigravity_db(path: Path) -> str | None:
    """Read the workspace directory from an Antigravity conversation database.

    The metadata blob is a protobuf that embeds one `file://` workspace URI.
    Use it only when exactly one embedded URI is an existing directory.
    """
    if not path.is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = connection.execute(
                "SELECT data FROM trajectory_metadata_blob"
            ).fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    if row is None or not isinstance(row[0], (bytes, bytearray)):
        return None
    found: list[str] = []
    for match in re.findall(rb"file://[A-Za-z0-9_./~%-]+", bytes(row[0])):
        converted = _file_uri_to_path(match.decode("ascii", errors="ignore"))
        if converted is None:
            continue
        try:
            if Path(converted).is_dir():
                found.append(str(Path(converted).resolve()))
        except OSError:
            continue
    unique = list(dict.fromkeys(found))
    if len(unique) == 1:
        return unique[0]
    if len(unique) > 1:
        unique.sort(key=len)
        shortest = Path(unique[0])
        if all(
            Path(item) == shortest or shortest in Path(item).parents for item in unique
        ):
            return str(shortest)
    return None


def parse_antigravity_session(
    path: Path, *, cwd: str | None = None, session_id: str | None = None
) -> AgentSession | None:
    """Parse one Antigravity brain transcript into an AgentSession.

    Keeps `USER_INPUT` requests and model replies (`PLANNER_RESPONSE` and
    `GENERIC`). Drops tool steps, thinking, and system messages.
    """
    records = _iter_jsonl(path)
    if not records:
        return None
    fallback_time = _file_mtime_utc(path)
    turns: list[Turn] = []
    last_time = fallback_time
    for record in records:
        step_type = record.get("type")
        source = record.get("source")
        created_at = record.get("created_at")
        at = _parse_timestamp(created_at, fallback=last_time)
        if step_type == "USER_INPUT" and source == "USER_EXPLICIT":
            content = record.get("content")
            if not isinstance(content, str):
                continue
            text = _tag_bodies(content, "USER_REQUEST") or _strip_harness_boilerplate(
                content, is_user=True
            )
            speaker = "User"
        elif step_type in _ANTIGRAVITY_ASSISTANT_TYPES and source == "MODEL":
            if record.get("tool_calls"):
                continue
            content = record.get("content")
            if not isinstance(content, str):
                continue
            text = _strip_harness_boilerplate(content, is_user=False)
            speaker = _TOOL_LABELS["antigravity"]
        else:
            continue
        if not text:
            continue
        last_time = at
        turns.append(Turn(at=at, speaker=speaker, text=text))
    if not turns:
        return None
    brain_id = session_id
    if brain_id is None and path.name == "transcript.jsonl":
        brain_id = path.parents[2].name
    return AgentSession(
        tool="antigravity",
        session_id=brain_id or path.stem,
        cwd=cwd,
        source_file=path,
        turns=tuple(turns),
    )


def _grok_text(content: object) -> str:
    """Read Grok message text from a string or a list of text blocks."""
    if isinstance(content, str):
        return content
    return _plain_blocks(content, block_type="text")


def _grok_user_text(text: str, *, synthetic_reason: object) -> str:
    """Keep a human Grok query and drop harness reminders and system prompts."""
    if isinstance(synthetic_reason, str) and synthetic_reason in _GROK_DROPPED_REASONS:
        return ""
    if isinstance(synthetic_reason, str) and synthetic_reason.strip():
        return ""
    query = _tag_bodies(text, "user_query")
    if query:
        return _strip_harness_boilerplate(query, is_user=True)
    stripped = text.lstrip()
    if (
        stripped.startswith("You are ")
        or "<user_info>" in text
        or "<system-reminder>" in text
    ):
        return ""
    return _strip_harness_boilerplate(text, is_user=True)


def parse_grok_session(path: Path) -> AgentSession | None:
    """Parse one Grok CLI `chat_history.jsonl` into an AgentSession.

    Reads `summary.json` beside the transcript for the session id, working
    directory, and update time. Skips subagent sessions. Drops system prompts,
    reasoning, tool calls, and tool results. Grok does not store a time on each
    message, so every kept turn uses the session's last active time.
    """
    summary_path = path.parent / "summary.json"
    summary: dict[str, object] = {}
    if summary_path.is_file():
        try:
            parsed = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            parsed = None
        if isinstance(parsed, dict):
            summary = parsed
    if summary.get("session_kind") == "subagent":
        return None
    records = _iter_jsonl(path)
    if not records:
        return None
    info = summary.get("info")
    info_dict = info if isinstance(info, dict) else {}
    session_id = info_dict.get("id")
    if not isinstance(session_id, str) or not session_id.strip():
        session_id = path.parent.name
    cwd = info_dict.get("cwd")
    resolved_cwd = cwd.strip() if isinstance(cwd, str) and cwd.strip() else None
    fallback_time = _file_mtime_utc(path)
    stamp = (
        summary.get("last_active_at")
        or summary.get("updated_at")
        or summary.get("created_at")
    )
    at = _parse_timestamp(stamp, fallback=fallback_time)
    turns: list[Turn] = []
    for record in records:
        rec_type = record.get("type")
        if rec_type == "user":
            text = _grok_user_text(
                _grok_text(record.get("content")),
                synthetic_reason=record.get("synthetic_reason"),
            )
            speaker = "User"
        elif rec_type == "assistant":
            text = _strip_harness_boilerplate(
                _grok_text(record.get("content")), is_user=False
            )
            speaker = _TOOL_LABELS["grok"]
        else:
            continue
        if not text:
            continue
        turns.append(Turn(at=at, speaker=speaker, text=text))
    if not turns:
        return None
    return AgentSession(
        tool="grok",
        session_id=session_id.strip(),
        cwd=resolved_cwd,
        source_file=path,
        turns=tuple(turns),
    )


def _discover_cursor(cursor_dir: Path) -> list[AgentSession]:
    """Parse Cursor agent transcripts under a projects directory."""
    sessions: list[AgentSession] = []
    if not cursor_dir.is_dir():
        return sessions
    for project in sorted(path for path in cursor_dir.iterdir() if path.is_dir()):
        cwd = resolve_cursor_project_dir(project.name)
        for path in sorted(project.glob("agent-transcripts/*/*.jsonl")):
            session = parse_cursor_session(path, cwd=cwd)
            if session is not None:
                sessions.append(session)
    return sessions


def _discover_antigravity(antigravity_dirs: Sequence[Path]) -> list[AgentSession]:
    """Parse Antigravity brain transcripts under one or more brain directories."""
    sessions: list[AgentSession] = []
    seen: set[str] = set()
    for brain_root in antigravity_dirs:
        if not brain_root.is_dir():
            continue
        workspaces = _load_antigravity_workspaces(
            brain_root.parent / "cache" / "conversation_metadata.json"
        )
        for path in sorted(
            brain_root.glob("*/.system_generated/logs/transcript.jsonl")
        ):
            if "chunks" in path.parts:
                continue
            brain_id = path.parents[2].name
            if brain_id in seen:
                continue
            cwd = workspaces.get(brain_id)
            if cwd is None:
                cwd = _cwd_from_antigravity_db(
                    brain_root.parent / "conversations" / f"{brain_id}.db"
                )
            session = parse_antigravity_session(path, cwd=cwd, session_id=brain_id)
            if session is None:
                continue
            seen.add(brain_id)
            sessions.append(session)
    return sessions


def _discover_grok(grok_dir: Path) -> list[AgentSession]:
    """Parse Grok CLI transcripts under a sessions directory."""
    sessions: list[AgentSession] = []
    if not grok_dir.is_dir():
        return sessions
    for path in sorted(grok_dir.glob("*/*/chat_history.jsonl")):
        session = parse_grok_session(path)
        if session is not None:
            sessions.append(session)
    return sessions


def discover_sessions(
    *,
    tool: str,
    claude_dir: Path,
    codex_dir: Path,
    cursor_dir: Path | None = None,
    antigravity_dirs: Sequence[Path] = (),
    grok_dir: Path | None = None,
) -> list[AgentSession]:
    """Find and parse local coding-agent session transcripts."""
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
    if tool in ("all", "cursor") and cursor_dir is not None:
        sessions.extend(_discover_cursor(cursor_dir))
    if tool in ("all", "antigravity"):
        sessions.extend(_discover_antigravity(antigravity_dirs))
    if tool in ("all", "grok") and grok_dir is not None:
        sessions.extend(_discover_grok(grok_dir))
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
            "Import local Claude Code, Codex, Cursor, Antigravity, and Grok "
            "session transcripts into RememberStack. Dry run is the default; "
            "pass --send to ingest."
        )
    )
    parser.add_argument(
        "--tool",
        choices=("all", "claude", "codex", "cursor", "antigravity", "grok"),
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
    parser.add_argument(
        "--cursor-dir",
        type=Path,
        default=Path.home() / ".cursor" / "projects",
        help="Cursor projects directory (default: ~/.cursor/projects).",
    )
    parser.add_argument(
        "--antigravity-dir",
        type=Path,
        action="append",
        default=None,
        help=(
            "Antigravity brain directory. Repeat to scan more than one. "
            "Default: ~/.gemini/antigravity-cli/brain and ~/.gemini/antigravity/brain."
        ),
    )
    parser.add_argument(
        "--grok-dir",
        type=Path,
        default=Path.home() / ".grok" / "sessions",
        help="Grok CLI sessions directory (default: ~/.grok/sessions).",
    )
    return parser


def default_antigravity_dirs() -> list[Path]:
    """Return the Antigravity brain directories scanned when none were passed."""
    home = Path.home()
    return [
        home / ".gemini" / "antigravity-cli" / "brain",
        home / ".gemini" / "antigravity" / "brain",
    ]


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

    antigravity_dirs = (
        [path.expanduser() for path in args.antigravity_dir]
        if args.antigravity_dir is not None
        else default_antigravity_dirs()
    )
    sessions = discover_sessions(
        tool=args.tool,
        claude_dir=args.claude_dir.expanduser(),
        codex_dir=args.codex_dir.expanduser(),
        cursor_dir=args.cursor_dir.expanduser(),
        antigravity_dirs=antigravity_dirs,
        grok_dir=args.grok_dir.expanduser(),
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
