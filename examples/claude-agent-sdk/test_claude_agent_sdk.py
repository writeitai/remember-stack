"""Offline pytest checks for the Claude Agent SDK RememberStack MCP example."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import agent
from claude_agent_sdk import AssistantMessage
from claude_agent_sdk import ClaudeAgentOptions
from claude_agent_sdk import ResultMessage
from claude_agent_sdk import SystemMessage
from claude_agent_sdk import ToolResultBlock
from claude_agent_sdk import ToolUseBlock
from claude_agent_sdk import UserMessage
import pytest


def test_build_options_allows_only_remember_mcp_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify built-in tools are disabled and only `remember mcp` is wired."""
    monkeypatch.setenv("REMEMBER_API_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("REMEMBER_API_KEY", "rmb_local_test")
    monkeypatch.setenv("REMEMBER_CONFIG_DIR", str(tmp_path))

    options = agent.build_options(remember_command="/usr/local/bin/remember")

    assert options.tools == []
    assert options.allowed_tools == ["mcp__remember__*"]
    assert options.strict_mcp_config is True
    assert options.setting_sources == []
    assert options.permission_mode == "dontAsk"
    assert options.env["ENABLE_TOOL_SEARCH"] == "false"
    assert options.mcp_servers == {
        "remember": {
            "type": "stdio",
            "command": "/usr/local/bin/remember",
            "args": ["mcp"],
            "env": {
                "REMEMBER_API_URL": "http://127.0.0.1:8000",
                "REMEMBER_API_KEY": "rmb_local_test",
                "REMEMBER_CONFIG_DIR": str(tmp_path),
            },
        }
    }


def test_store_decision_captures_mcp_ingest_and_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Run 1 calls `mcp__remember__ingest` and waits on the returned version."""
    seen_options: list[ClaudeAgentOptions] = []
    waited_versions: list[str] = []

    async def fake_query(*, prompt: str, options: ClaudeAgentOptions) -> Any:
        seen_options.append(options)
        yield SystemMessage(
            subtype="init",
            data={
                "tools": ["mcp__remember__ingest", "mcp__remember__facts_context"],
                "mcp_servers": [{"name": "remember", "status": "connected"}],
            },
        )
        yield AssistantMessage(
            content=[
                ToolUseBlock(
                    id="tool_1",
                    name="mcp__remember__ingest",
                    input={"filename": "decision.md", "source_ref": "billing-cutover"},
                )
            ],
            model="claude-sonnet-4-5",
        )
        yield UserMessage(
            content=[
                ToolResultBlock(
                    tool_use_id="tool_1",
                    content=[
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "doc_id": "4399074d-2747-5091-8e10-e9bb89c172c3",
                                    "version_id": "6aa6a582-3be3-4252-8c31-a80d213ab186",
                                    "created": True,
                                }
                            ),
                        }
                    ],
                    is_error=False,
                )
            ]
        )
        yield ResultMessage(
            subtype="success",
            duration_ms=100,
            duration_api_ms=80,
            is_error=False,
            num_turns=2,
            session_id="sess_store",
            total_cost_usd=0.01,
            result="Stored decision.",
        )

    def fake_wait(*, version_id: str, **kwargs: Any) -> None:
        waited_versions.append(version_id)

    monkeypatch.setattr(agent, "query", fake_query)
    monkeypatch.setattr(agent, "wait_for_version", fake_wait)

    result = asyncio.run(
        agent.store_decision(
            text="Dana Rivera moved the billing migration to October.",
            title="Billing migration cutover",
            source_ref="billing-cutover",
            api_url="http://127.0.0.1:8000",
        )
    )

    assert len(seen_options) == 1
    assert seen_options[0].tools == []
    assert seen_options[0].allowed_tools == ["mcp__remember__*"]
    assert result.doc_id == "4399074d-2747-5091-8e10-e9bb89c172c3"
    assert result.version_id == "6aa6a582-3be3-4252-8c31-a80d213ab186"
    assert result.tool_calls == ("mcp__remember__ingest",)
    assert waited_versions == ["6aa6a582-3be3-4252-8c31-a80d213ab186"]


def test_ask_memory_runs_fresh_session_with_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Run 2 starts a fresh non-resumed session and returns the recalled answer."""
    seen_options: list[ClaudeAgentOptions] = []

    async def fake_query(*, prompt: str, options: ClaudeAgentOptions) -> Any:
        seen_options.append(options)
        yield AssistantMessage(
            content=[
                ToolUseBlock(
                    id="tool_2",
                    name="mcp__remember__resolve_entity",
                    input={"name": "Dana Rivera"},
                ),
                ToolUseBlock(
                    id="tool_3",
                    name="mcp__remember__combined_context",
                    input={"query": "When does the billing migration go live?"},
                ),
            ],
            model="claude-sonnet-4-5",
        )
        yield ResultMessage(
            subtype="success",
            duration_ms=120,
            duration_api_ms=90,
            is_error=False,
            num_turns=2,
            session_id="sess_ask",
            total_cost_usd=0.01,
            result=(
                'October, decided by Dana Rivera (source: "Billing migration cutover").'
            ),
        )

    monkeypatch.setattr(agent, "query", fake_query)

    result = asyncio.run(
        agent.ask_memory(
            question="When does the billing migration go live, and who decided?",
            api_url="http://127.0.0.1:8000",
        )
    )

    assert len(seen_options) == 1
    assert seen_options[0].resume is None
    assert seen_options[0].continue_conversation is False
    assert result.tool_calls == (
        "mcp__remember__resolve_entity",
        "mcp__remember__combined_context",
    )
    assert "October" in result.answer
    assert "Billing migration cutover" in result.answer


def test_store_decision_raises_on_mcp_tool_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify an MCP tool failure surfaces as RuntimeError instead of hanging."""

    async def fake_query(*, prompt: str, options: ClaudeAgentOptions) -> Any:
        yield UserMessage(
            content=[
                ToolResultBlock(
                    tool_use_id="tool_err",
                    content="Connection refused",
                    is_error=True,
                )
            ]
        )

    monkeypatch.setattr(agent, "query", fake_query)

    with pytest.raises(RuntimeError, match="MCP tool error during store"):
        asyncio.run(
            agent.store_decision(
                text="Test decision",
                title="Test",
                source_ref="test-ref",
                wait=False,
            )
        )
