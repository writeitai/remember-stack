"""Claude Agent SDK agent connected to self-hosted RememberStack over MCP."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any
from uuid import UUID

from claude_agent_sdk import AssistantMessage
from claude_agent_sdk import ClaudeAgentOptions
from claude_agent_sdk import query
from claude_agent_sdk import ResultMessage
from claude_agent_sdk import ToolResultBlock
from claude_agent_sdk import ToolUseBlock
from claude_agent_sdk import UserMessage
import remember

DEFAULT_API_URL = "http://127.0.0.1:8000"
STORE_ALLOWED_TOOLS: tuple[str, ...] = ("mcp__remember__ingest",)
READ_ALLOWED_TOOLS: tuple[str, ...] = (
    "mcp__remember__resolve_entity",
    "mcp__remember__facts_context",
    "mcp__remember__claims_and_sources_context",
    "mcp__remember__combined_context",
    "mcp__remember__search_documents",
)

SYSTEM_PROMPT = """\
You are a project memory assistant with access only to RememberStack MCP tools.

- When asked to store a decision, call `ingest` with the requested metadata and text.
- When asked a question, call `resolve_entity` if a person or system is named, then query `facts_context` and `claims_and_sources_context` (or `combined_context`).
- Answer only from tool results. Cite the source document title, date when available, and the exact quoted passage. If the memory holds no evidence, say so.
"""


@dataclass(frozen=True)
class StoreResult:
    """Outcome of a memory-storing agent run."""

    doc_id: str
    version_id: str
    summary: str
    tool_calls: tuple[str, ...]
    cost_usd: float | None = None


@dataclass(frozen=True)
class AskResult:
    """Outcome of a fresh memory-recall agent run."""

    answer: str
    tool_calls: tuple[str, ...]
    cost_usd: float | None = None


def resolve_remember_command(remember_command: str | None = None) -> str:
    """Return the path to the `remember` executable alongside Python or on PATH."""
    if remember_command:
        return remember_command
    sibling = Path(sys.executable).with_name("remember")
    if sibling.exists():
        return str(sibling)
    return shutil.which("remember") or "remember"


def build_mcp_server_config(
    *,
    api_url: str | None = None,
    api_key: str | None = None,
    config_dir: str | None = None,
    remember_command: str | None = None,
    read_only: bool = False,
) -> dict[str, Any]:
    """Build the stdio MCP server configuration for `remember mcp`."""
    resolved_url = api_url or os.environ.get("REMEMBER_API_URL") or DEFAULT_API_URL
    resolved_key = api_key if api_key is not None else os.environ.get("REMEMBER_API_KEY")
    resolved_config_dir = (
        config_dir if config_dir is not None else os.environ.get("REMEMBER_CONFIG_DIR")
    )
    env: dict[str, str] = {"REMEMBER_API_URL": resolved_url}
    if resolved_key:
        env["REMEMBER_API_KEY"] = resolved_key
    if resolved_config_dir:
        env["REMEMBER_CONFIG_DIR"] = resolved_config_dir
    args = ["mcp", "--read-only"] if read_only else ["mcp"]
    return {
        "type": "stdio",
        "command": resolve_remember_command(remember_command),
        "args": args,
        "env": env,
    }


def build_options(
    *,
    api_url: str | None = None,
    api_key: str | None = None,
    config_dir: str | None = None,
    remember_command: str | None = None,
    read_only: bool = True,
    allowed_tools: tuple[str, ...] | None = None,
    model: str | None = None,
    max_turns: int = 8,
) -> ClaudeAgentOptions:
    """Create ClaudeAgentOptions with least-privilege RememberStack MCP tools."""
    resolved_model = model if model is not None else (os.environ.get("CLAUDE_MODEL") or None)
    tools_to_allow = (
        list(allowed_tools)
        if allowed_tools is not None
        else list(READ_ALLOWED_TOOLS if read_only else STORE_ALLOWED_TOOLS)
    )
    return ClaudeAgentOptions(
        model=resolved_model,
        system_prompt=SYSTEM_PROMPT,
        tools=[],
        mcp_servers={
            "remember": build_mcp_server_config(
                api_url=api_url,
                api_key=api_key,
                config_dir=config_dir,
                remember_command=remember_command,
                read_only=read_only,
            )
        },
        allowed_tools=tools_to_allow,
        strict_mcp_config=True,
        setting_sources=[],
        permission_mode="dontAsk",
        env={"ENABLE_TOOL_SEARCH": "false"},
        max_turns=max_turns,
    )


def _extract_tool_json(content: str | list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """Parse JSON payload from an MCP ToolResultBlock content field."""
    if content is None:
        return None
    if isinstance(content, str):
        raw = content
    else:
        raw = "".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    if not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def wait_for_version(
    *,
    version_id: str,
    api_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 600.0,
) -> None:
    """Poll RememberStack until an ingested document version is queryable."""
    resolved_url = api_url or os.environ.get("REMEMBER_API_URL") or DEFAULT_API_URL
    resolved_key = api_key if api_key is not None else os.environ.get("REMEMBER_API_KEY")
    with remember.Client(base_url=resolved_url, api_key=resolved_key) as client:
        client.wait_for_readiness([UUID(version_id)], timeout=timeout_s)


async def store_decision(
    *,
    text: str,
    title: str,
    source_ref: str,
    source_kind: str = "decision-log",
    filename: str = "decision.md",
    source_modified_at: str | None = None,
    api_url: str | None = None,
    api_key: str | None = None,
    config_dir: str | None = None,
    remember_command: str | None = None,
    model: str | None = None,
    wait: bool = True,
    readiness_timeout_s: float = 600.0,
) -> StoreResult:
    """Run one agent session that stores a decision through `remember mcp`."""
    options = build_options(
        api_url=api_url,
        api_key=api_key,
        config_dir=config_dir,
        remember_command=remember_command,
        read_only=False,
        allowed_tools=STORE_ALLOWED_TOOLS,
        model=model,
    )
    modified_line = (
        f"- source_modified_at: {source_modified_at}\n" if source_modified_at else ""
    )
    prompt = (
        "Store this decision in RememberStack by calling `ingest` once with:\n"
        f"- filename: {filename}\n"
        f"- title: {title}\n"
        f"- source_kind: {source_kind}\n"
        f"- source_ref: {source_ref}\n"
        "- versioning_mode: living\n"
        f"{modified_line}"
        f"- text:\n{text}\n\n"
        "After `ingest` succeeds, confirm the doc_id and version_id."
    )

    tool_calls: list[str] = []
    doc_id: str | None = None
    version_id: str | None = None
    summary = ""
    cost_usd: float | None = None

    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    tool_calls.append(block.name)
        elif isinstance(message, UserMessage) and isinstance(message.content, list):
            for block in message.content:
                if not isinstance(block, ToolResultBlock):
                    continue
                if block.is_error:
                    raise RuntimeError(f"MCP tool error during store: {block.content}")
                payload = _extract_tool_json(block.content)
                if payload and "version_id" in payload and "doc_id" in payload:
                    doc_id = str(payload["doc_id"])
                    version_id = str(payload["version_id"])
        elif isinstance(message, ResultMessage):
            cost_usd = message.total_cost_usd
            if message.is_error:
                raise RuntimeError(f"Agent store run failed: {message.result}")
            summary = message.result or ""

    if not doc_id or not version_id:
        raise RuntimeError("Agent run did not return a doc_id and version_id from ingest.")

    if wait:
        wait_for_version(
            version_id=version_id,
            api_url=api_url,
            api_key=api_key,
            timeout_s=readiness_timeout_s,
        )

    return StoreResult(
        doc_id=doc_id,
        version_id=version_id,
        summary=summary,
        tool_calls=tuple(tool_calls),
        cost_usd=cost_usd,
    )


async def ask_memory(
    *,
    question: str,
    api_url: str | None = None,
    api_key: str | None = None,
    config_dir: str | None = None,
    remember_command: str | None = None,
    model: str | None = None,
) -> AskResult:
    """Run a fresh read-only agent session that recalls an answer with its source."""
    options = build_options(
        api_url=api_url,
        api_key=api_key,
        config_dir=config_dir,
        remember_command=remember_command,
        read_only=True,
        allowed_tools=READ_ALLOWED_TOOLS,
        model=model,
    )
    prompt = (
        "Answer this question using only the RememberStack MCP tools. "
        "Include the source document title and exact quoted passage.\n\n"
        f"Question: {question}"
    )

    tool_calls: list[str] = []
    answer = ""
    cost_usd: float | None = None

    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    tool_calls.append(block.name)
        elif isinstance(message, ResultMessage):
            cost_usd = message.total_cost_usd
            if message.is_error:
                raise RuntimeError(f"Agent recall run failed: {message.result}")
            answer = message.result or ""

    return AskResult(answer=answer, tool_calls=tuple(tool_calls), cost_usd=cost_usd)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for `store` and `ask` subcommands."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    store_parser = subparsers.add_parser("store", help="Store a decision in memory.")
    store_parser.add_argument("text", help="Decision text to ingest.")
    store_parser.add_argument("--title", default="Architecture decision")
    store_parser.add_argument("--source-ref", default="architecture-decision")
    store_parser.add_argument("--filename", default="decision.md")
    store_parser.add_argument("--source-modified-at", default=None)
    store_parser.add_argument("--model", default=None)
    store_parser.add_argument("--no-wait", action="store_true")

    ask_parser = subparsers.add_parser("ask", help="Recall a decision in a fresh run.")
    ask_parser.add_argument("question", help="Question to answer from memory.")
    ask_parser.add_argument("--model", default=None)

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for storing and recalling decisions."""
    args = _parse_args(argv)
    if args.command == "store":
        result = asyncio.run(
            store_decision(
                text=args.text,
                title=args.title,
                source_ref=args.source_ref,
                filename=args.filename,
                source_modified_at=args.source_modified_at,
                model=args.model,
                wait=not args.no_wait,
            )
        )
        print(f"Tools: {', '.join(result.tool_calls)}")
        print(f"Stored doc_id={result.doc_id} version_id={result.version_id}")
        if not args.no_wait:
            print("Ready for recall.")
        return 0

    result = asyncio.run(ask_memory(question=args.question, model=args.model))
    print(f"Tools: {', '.join(result.tool_calls)}")
    print(result.answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
