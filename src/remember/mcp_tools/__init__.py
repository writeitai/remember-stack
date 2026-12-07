"""The memory tool catalogue every MCP host renders (D136).

``remember.mcp_tools`` defines each memory tool once — name, description,
input schema, permission, version and engine route — together with argument
validation and the structured error envelopes, so the engine's in-process MCP
server, ``remember mcp`` and any other Python MCP host describe and check the
same tools identically. A host may add tools of its own; it never redefines a
memory tool.

It has no engine imports and performs no I/O at import time, so it works with
the base ``remember`` install.
"""

from __future__ import annotations

from remember.mcp_tools._definitions import ADJACENT_CHUNKS_TOOL_NAME
from remember.mcp_tools._definitions import ARCHIVE_DOCUMENT_TOOL_NAME
from remember.mcp_tools._definitions import ARCHIVE_TOOL_NAMES
from remember.mcp_tools._definitions import DECIDE_IDENTITY_PAIR_TOOL_NAME
from remember.mcp_tools._definitions import DOCUMENT_REFERENCES_TOOL_NAME
from remember.mcp_tools._definitions import FORGET_DOCUMENT_TOOL_NAME
from remember.mcp_tools._definitions import IDENTITY_TOOL_NAMES
from remember.mcp_tools._definitions import INGEST_TOOL_NAME
from remember.mcp_tools._definitions import LIST_IDENTITY_MERGES_TOOL_NAME
from remember.mcp_tools._definitions import memory_tools
from remember.mcp_tools._definitions import MEMORY_WRITE_TOOL_NAMES
from remember.mcp_tools._definitions import OPEN_QUERY_TOOL_NAMES
from remember.mcp_tools._definitions import OPERATION_TOOL_NAMES
from remember.mcp_tools._definitions import Permission
from remember.mcp_tools._definitions import PIPELINE_READINESS_TOOL_NAME
from remember.mcp_tools._definitions import PROJECT_ARGUMENT
from remember.mcp_tools._definitions import render_tools_list
from remember.mcp_tools._definitions import SEARCH_DOCUMENTS_TOOL_NAME
from remember.mcp_tools._definitions import SECTION_HISTORY_TOOL_NAME
from remember.mcp_tools._definitions import TAG_READ_TOOL_NAMES
from remember.mcp_tools._definitions import TAG_TOOL_NAMES
from remember.mcp_tools._definitions import TAG_WRITE_TOOL_NAMES
from remember.mcp_tools._definitions import tool
from remember.mcp_tools._definitions import ToolDefinition
from remember.mcp_tools._definitions import UNARCHIVE_DOCUMENT_TOOL_NAME
from remember.mcp_tools._definitions import UNMERGE_IDENTITY_TOOL_NAME
from remember.mcp_tools._documents import DocumentSearchBackend
from remember.mcp_tools._documents import handle_search_documents_tool
from remember.mcp_tools._errors import error_result
from remember.mcp_tools._errors import invalid_arguments
from remember.mcp_tools._errors import layer_unavailable
from remember.mcp_tools._errors import map_error
from remember.mcp_tools._errors import ToolArgumentError
from remember.mcp_tools._errors import ToolError
from remember.mcp_tools._identity import handle_identity_tool
from remember.mcp_tools._identity import IdentityBackend
from remember.mcp_tools._memory import DocumentArchiveBackend
from remember.mcp_tools._memory import DocumentForgetBackend
from remember.mcp_tools._memory import handle_archive_tool
from remember.mcp_tools._memory import handle_forget_document_tool
from remember.mcp_tools._memory import handle_memory_write_tool
from remember.mcp_tools._memory import McpMemorySettings
from remember.mcp_tools._memory import MemoryWriteBackend
from remember.mcp_tools._query import validate_saved_query_identifier
from remember.mcp_tools._references import DocumentReferencesBackend
from remember.mcp_tools._references import handle_document_references_tool
from remember.mcp_tools._sections import handle_section_history_tool
from remember.mcp_tools._sections import SectionHistoryBackend
from remember.mcp_tools._tags import handle_tag_tool
from remember.mcp_tools._tags import TagBackend
from remember.mcp_tools._validate import validate_arguments

__all__ = (
    "ADJACENT_CHUNKS_TOOL_NAME",
    "ARCHIVE_DOCUMENT_TOOL_NAME",
    "ARCHIVE_TOOL_NAMES",
    "UNARCHIVE_DOCUMENT_TOOL_NAME",
    "DOCUMENT_REFERENCES_TOOL_NAME",
    "FORGET_DOCUMENT_TOOL_NAME",
    "DECIDE_IDENTITY_PAIR_TOOL_NAME",
    "IDENTITY_TOOL_NAMES",
    "IdentityBackend",
    "LIST_IDENTITY_MERGES_TOOL_NAME",
    "UNMERGE_IDENTITY_TOOL_NAME",
    "handle_identity_tool",
    "DocumentReferencesBackend",
    "INGEST_TOOL_NAME",
    "MEMORY_WRITE_TOOL_NAMES",
    "OPEN_QUERY_TOOL_NAMES",
    "OPERATION_TOOL_NAMES",
    "PIPELINE_READINESS_TOOL_NAME",
    "PROJECT_ARGUMENT",
    "SEARCH_DOCUMENTS_TOOL_NAME",
    "SECTION_HISTORY_TOOL_NAME",
    "SectionHistoryBackend",
    "TAG_READ_TOOL_NAMES",
    "TAG_TOOL_NAMES",
    "TAG_WRITE_TOOL_NAMES",
    "TagBackend",
    "DocumentForgetBackend",
    "DocumentSearchBackend",
    "McpMemorySettings",
    "MemoryWriteBackend",
    "Permission",
    "ToolArgumentError",
    "ToolDefinition",
    "ToolError",
    "error_result",
    "DocumentArchiveBackend",
    "handle_archive_tool",
    "handle_forget_document_tool",
    "handle_document_references_tool",
    "invalid_arguments",
    "layer_unavailable",
    "handle_memory_write_tool",
    "handle_search_documents_tool",
    "handle_section_history_tool",
    "handle_tag_tool",
    "map_error",
    "memory_tools",
    "render_tools_list",
    "tool",
    "validate_arguments",
    "validate_saved_query_identifier",
)
