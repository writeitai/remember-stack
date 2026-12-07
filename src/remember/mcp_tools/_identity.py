"""The D166 identity tools: argument parsing and dispatch.

``list_identity_merges`` reads the merge list; ``unmerge_identity`` and
``decide_identity_pair`` correct it. Every host parses the arguments here and
hands them to its own backend. A refusal keeps its stable code; the detail of
``already_merged`` names the merges to unmerge first.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel
from pydantic import ValidationError

from remember.mcp_tools._definitions import DECIDE_IDENTITY_PAIR_TOOL_NAME
from remember.mcp_tools._definitions import IDENTITY_TOOL_NAMES
from remember.mcp_tools._definitions import LIST_IDENTITY_MERGES_TOOL_NAME
from remember.mcp_tools._definitions import tool
from remember.mcp_tools._errors import error_result
from remember.mcp_tools._errors import invalid_arguments
from remember.mcp_tools._errors import map_error
from remember.mcp_tools._errors import ToolArgumentError
from remember.mcp_tools._errors import ToolError
from remember.mcp_tools._memory import reject_unknown_keys
from remember.models import IDENTITY_MERGES_DEFAULT_LIMIT
from remember.models import IDENTITY_MERGES_MAX_LIMIT
from remember.models import IdentityMergePage
from remember.models import IdentityPairDecision
from remember.models import IdentityPairDecisionRequest
from remember.models import IdentityUnmerge

logger = logging.getLogger(__name__)


class IdentityBackend(Protocol):
    """Authority that answers the identity tools for one MCP composition."""

    def list_identity_merges(
        self, *, limit: int, cursor: str | None
    ) -> IdentityMergePage:
        """One page of merges, newest first."""
        ...

    def unmerge_identity(self, *, merge_id: UUID) -> IdentityUnmerge:
        """Undo one merge."""
        ...

    def decide_identity_pair(
        self, *, request: IdentityPairDecisionRequest
    ) -> IdentityPairDecision:
        """Record one explicit pair decision."""
        ...


def handle_identity_tool(
    *, name: str, arguments: Mapping[str, object], backend: IdentityBackend | None
) -> dict[str, object]:
    """Dispatch one identity tool to a success or structured error result."""
    if name not in IDENTITY_TOOL_NAMES:
        raise ValueError(f"not an identity tool: {name!r}")
    if backend is None:
        return error_result(
            ToolError(
                code="tool_not_composed",
                detail=f"MCP tool {name!r} is not composed on this server.",
                status_code=None,
                retryable=False,
                agent_action="Tell the user identity tools are not available here.",
            )
        )
    try:
        result = _run(name=name, arguments=arguments, backend=backend)
    except ToolArgumentError as error:
        return error_result(error.error)
    except Exception as error:  # noqa: BLE001 — mapped at the MCP wire boundary
        mapped = map_error(error)
        if mapped.code in {"internal_error", "local_backend_error"}:
            logger.exception("MCP tool %s failed with %s", name, mapped.code)
        return error_result(mapped)
    return {
        "content": [{"type": "text", "text": result.model_dump_json()}],
        "isError": False,
    }


def parse_identity_tool_arguments(
    *, name: str, arguments: Mapping[str, object]
) -> dict[str, object]:
    """Validate one identity tool's arguments and return them parsed."""
    properties = tool(name).input_schema["properties"]
    assert isinstance(properties, dict)
    reject_unknown_keys(arguments=arguments, allowed=set(properties))
    if name == LIST_IDENTITY_MERGES_TOOL_NAME:
        limit = arguments.get("limit", IDENTITY_MERGES_DEFAULT_LIMIT)
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= IDENTITY_MERGES_MAX_LIMIT
        ):
            raise _invalid(
                name=name,
                detail=f"limit must be an integer from 1 to {IDENTITY_MERGES_MAX_LIMIT}.",
            )
        cursor = arguments.get("cursor")
        if cursor is not None and not isinstance(cursor, str):
            raise _invalid(name=name, detail="cursor must be a string.")
        return {"limit": limit, "cursor": cursor}
    if name == DECIDE_IDENTITY_PAIR_TOOL_NAME:
        try:
            request = IdentityPairDecisionRequest.model_validate(dict(arguments))
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in item['loc']) or 'arguments'}:"
                f" {item['msg']}"
                for item in error.errors()
            )
            raise _invalid(name=name, detail=problems) from error
        return {"request": request}
    raw = arguments.get("merge_id")
    try:
        merge_id = UUID(raw) if isinstance(raw, str) else None
    except ValueError:
        merge_id = None
    if merge_id is None:
        raise _invalid(name=name, detail="merge_id must be a merge UUID.")
    return {"merge_id": merge_id}


def _run(
    *, name: str, arguments: Mapping[str, object], backend: IdentityBackend
) -> BaseModel:
    parsed = parse_identity_tool_arguments(name=name, arguments=arguments)
    if name == LIST_IDENTITY_MERGES_TOOL_NAME:
        limit, cursor = parsed["limit"], parsed["cursor"]
        assert isinstance(limit, int) and (cursor is None or isinstance(cursor, str))
        return backend.list_identity_merges(limit=limit, cursor=cursor)
    if name == DECIDE_IDENTITY_PAIR_TOOL_NAME:
        request = parsed["request"]
        assert isinstance(request, IdentityPairDecisionRequest)
        return backend.decide_identity_pair(request=request)
    merge_id = parsed["merge_id"]
    assert isinstance(merge_id, UUID)
    return backend.unmerge_identity(merge_id=merge_id)


def _invalid(*, name: str, detail: str) -> ToolArgumentError:
    return ToolArgumentError(
        error=invalid_arguments(detail=f"Invalid {name} arguments: {detail}")
    )
