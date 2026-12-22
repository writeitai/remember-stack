"""The shared memory tool catalogue, `remember.mcp_tools` (D136).

One definition per memory tool, rendered identically by every MCP host, and
the source of the assured-operation registry's agent-facing fields.
"""

from __future__ import annotations

from datetime import datetime
from datetime import UTC
import re
import subprocess
import sys
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from remember.mcp_tools import ADJACENT_CHUNKS_TOOL_NAME
from remember.mcp_tools import memory_tools
from remember.mcp_tools import OPEN_QUERY_TOOL_NAMES
from remember.mcp_tools import OPERATION_TOOL_NAMES
from remember.mcp_tools import PROJECT_ARGUMENT
from remember.mcp_tools import render_tools_list
from remember.mcp_tools import tool
from remember.mcp_tools import ToolArgumentError
from remember.mcp_tools import validate_arguments
from remember.models import DocumentSearchPage
from remember.models import DocumentSearchRequest
from remember.models import SectionHistoryPage
from remember.models import SectionHistoryRequest
from rememberstack.model import DeploymentBuildInfo
from rememberstack.model.auth import PerimeterScope
from rememberstack.model.documents import DocumentNotFoundError
from rememberstack.spine.assured_operations import CANONICAL_OPERATIONS
from rememberstack.surfaces.http_api import build_api
from rememberstack.surfaces.mcp import OperationMcpServer
from rememberstack.surfaces.operation_surface import operation_descriptors
from rememberstack.surfaces.route_scope import operation_scope
from rememberstack.surfaces.route_scope import required_scope

_DEPLOYMENT = UUID("57000000-0000-0000-0000-000000000009")


def _render(
    *, project: bool = False, path_ingest: bool = False, read_only: bool = False
) -> dict[str, dict[str, object]]:
    """Render the whole catalogue, keyed by tool name."""
    return {
        str(entry["name"]): entry
        for entry in render_tools_list(
            memory_tools(),
            project=project,
            path_ingest=path_ingest,
            read_only=read_only,
        )
    }


def _properties(entry: dict[str, object]) -> dict[str, object]:
    schema = entry["inputSchema"]
    assert isinstance(schema, dict)
    properties = schema["properties"]
    assert isinstance(properties, dict)
    return properties


def test_catalogue_lists_exactly_the_memory_tools() -> None:
    """Write tools, the four operations and the seven query tools — no examples."""
    names = [definition.name for definition in memory_tools()]
    assert names == [
        "ingest",
        "pipeline_readiness",
        "archive_document",
        "unarchive_document",
        "forget_document",
        "search_documents",
        "section_history",
        "document_references",
        "list_tags",
        "create_tag",
        "update_tag",
        "delete_tag",
        "update_document_tags",
        "list_identity_merges",
        "unmerge_identity",
        "decide_identity_pair",
        *OPERATION_TOOL_NAMES,
        ADJACENT_CHUNKS_TOOL_NAME,
        *OPEN_QUERY_TOOL_NAMES,
    ]
    assert len(set(names)) == len(names)
    assert not any(name.startswith("examples.") for name in names)
    for definition in memory_tools():
        assert definition.input_schema["additionalProperties"] is False
        assert definition.tool_version >= 1


def test_path_ingest_controls_the_local_path_body() -> None:
    """Only a host on the caller's machine offers `path`; the schema stays closed."""
    jsonschema = pytest.importorskip("jsonschema")
    with_path = _render(path_ingest=True)["ingest"]
    without_path = _render(path_ingest=False)["ingest"]
    assert "path" in _properties(with_path)
    assert "path" not in _properties(without_path)

    validator = jsonschema.Draft202012Validator(without_path["inputSchema"])
    assert not list(validator.iter_errors({"text": "hi", "filename": "a.md"}))
    assert not list(
        validator.iter_errors({"content_base64": "YQ==", "filename": "a.bin"})
    )
    assert list(validator.iter_errors({"path": "/tmp/x"}))
    assert list(
        validator.iter_errors(
            {"text": "hi", "content_base64": "YQ==", "filename": "a.md"}
        )
    )


def test_read_only_omits_every_write_tool() -> None:
    """`read_only` drops exactly the memory:write tools."""
    rendered = _render(read_only=True)
    assert "ingest" not in rendered
    assert "archive_document" not in rendered
    assert "unarchive_document" not in rendered
    assert set(rendered) == {
        definition.name
        for definition in memory_tools()
        if definition.permission == "memory:read"
    }


def test_project_adds_the_routing_argument_with_the_catalogue_text() -> None:
    """A multi-deployment host adds `project`, optional, on every tool."""
    for name, entry in _render(project=True).items():
        assert _properties(entry)["project"] == PROJECT_ARGUMENT, name
        schema = entry["inputSchema"]
        assert isinstance(schema, dict)
        assert "project" not in schema.get("required", [])
    for entry in _render(project=False).values():
        assert "project" not in _properties(entry)


def test_rendering_never_shares_the_catalogue_schema() -> None:
    """A host editing its rendered copy cannot change another host's tools."""
    first = _render(project=True)
    _properties(first["facts_context"])["injected"] = {"type": "string"}
    assert "injected" not in _properties(_render()["facts_context"])
    assert "project" not in tool("facts_context").input_schema["properties"]  # type: ignore[operator]


_DESTRUCTIVE_TOOLS = {
    "forget_document",
    "delete_tag",
    "archive_document",
    "update_tag",
    "update_document_tags",
    "unmerge_identity",
    "decide_identity_pair",
}


def test_annotations_follow_permission() -> None:
    """Read tools are read-only; writes that change existing memory are destructive."""
    for name, entry in _render().items():
        definition = tool(name)
        assert entry["annotations"] == {
            "readOnlyHint": definition.permission == "memory:read",
            "destructiveHint": name in _DESTRUCTIVE_TOOLS,
            "openWorldHint": False,
        }


#: Phrasing that tells the model what to do. A description states what a tool
#: does, returns and limits (D186); guidance lives in the skill, the docs and the
#: error results. Directory reviews reject instructing descriptions.
_INSTRUCTION_PATTERN = re.compile(
    r"\b(you|must|should|never|always|stop|prefer|ensure|don't|do not)\b"
    r"|\bbefore (calling|filtering|tagging|creating)\b"
    r"|\b(confirm with|ask|tell|inform) the user\b"
    r"|\bcall list_tags\b"
    r"|\bonly (after|when) the user\b",
    re.IGNORECASE,
)


def _descriptions(*, node: object, path: str) -> list[tuple[str, str]]:
    """Every ``description`` string under ``node``, with where it was found."""
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "description" and isinstance(value, str):
                found.append((path, value))
            else:
                found.extend(_descriptions(node=value, path=f"{path}.{key}"))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_descriptions(node=value, path=f"{path}[{index}]"))
    return found


def test_descriptions_state_facts_and_never_instruct_the_model() -> None:
    """Tool and parameter descriptions carry no behavioural instruction (D186)."""
    entries = _render(project=True, path_ingest=True)
    assert len(entries) == 28
    offenders: list[str] = []
    for name, entry in entries.items():
        found = _descriptions(node=entry["inputSchema"], path=f"{name}.inputSchema")
        found.append((name, str(entry["description"])))
        offenders.extend(
            f"{path}: {match.group(0)!r}"
            for path, text in found
            if (match := _INSTRUCTION_PATTERN.search(text))
        )
    assert not offenders


def test_every_tool_has_a_title_and_directory_hints() -> None:
    """A listed tool without a title or a hint fails this test.

    OpenAI's directory rule (plugin guidelines §6.3) wants an explicit boolean
    on every hint. ``destructiveHint`` is true when a write can delete,
    overwrite or change existing memory, even if a later call can undo it.
    Additive writes stay false: ``ingest``, ``create_tag`` and
    ``unarchive_document``. ``openWorldHint`` is false because each tool stays
    inside the caller's own deployment.
    """
    rendered = _render()
    assert len(rendered) == len(memory_tools())
    for definition in memory_tools():
        assert isinstance(definition.title, str) and definition.title.strip()
        entry = rendered[definition.name]
        assert entry["title"] == definition.title
        annotations = entry["annotations"]
        assert isinstance(annotations, dict)
        assert set(annotations) == {"readOnlyHint", "destructiveHint", "openWorldHint"}
        assert all(isinstance(value, bool) for value in annotations.values())


def test_permission_matches_the_scope_the_engine_requires() -> None:
    """A tool's declared permission is what the perimeter demands of its route."""
    for definition in memory_tools():
        method, path = definition.http_route.split(" ", 1)
        concrete = (
            path.replace("{doc_id}", str(uuid4()))
            .replace("{chunk_id}", str(uuid4()))
            .replace("{namespace}", "examples")
            .replace("{name}", "top_entities")
        )
        scope = required_scope(method=method, path=concrete)
        if scope is None:
            scope = operation_scope(mutates=definition.mutates)
        if definition.permission == "memory:read":
            assert scope is PerimeterScope.READ, definition.name
        else:
            assert scope is not PerimeterScope.READ, definition.name


def test_operations_registry_fields_are_generated_from_the_catalogue() -> None:
    """`GET /operations` name/description/schema/mutates/version equal the catalogue."""
    descriptors = operation_descriptors(operations=CANONICAL_OPERATIONS)
    assert {descriptor.name for descriptor in descriptors} == set(OPERATION_TOOL_NAMES)
    for descriptor in descriptors:
        definition = tool(descriptor.name)
        assert descriptor.description == definition.description
        assert descriptor.input_schema == definition.input_schema
        assert descriptor.mutates is definition.mutates
        assert descriptor.version == definition.tool_version
    for operation in CANONICAL_OPERATIONS:
        definition = tool(operation.name.value)
        assert operation.description == definition.description
        assert operation.version == definition.tool_version


def test_validate_arguments_parses_every_family() -> None:
    """One entry point validates write, archive, query, adjacent chunks, and operation calls."""
    doc_id = uuid4()
    for name in ("archive_document", "unarchive_document"):
        assert validate_arguments(name, {"doc_id": str(doc_id)}) == {"doc_id": doc_id}
    chunk_id = uuid4()
    assert validate_arguments(
        ADJACENT_CHUNKS_TOOL_NAME, {"chunk_id": str(chunk_id)}
    ) == {"chunk_id": chunk_id, "window": 1}
    assert validate_arguments(
        ADJACENT_CHUNKS_TOOL_NAME, {"chunk_id": str(chunk_id), "window": 2}
    ) == {"chunk_id": chunk_id, "window": 2}
    with pytest.raises(ToolArgumentError, match="Missing required arguments: chunk_id"):
        validate_arguments(ADJACENT_CHUNKS_TOOL_NAME, {})
    with pytest.raises(ToolArgumentError, match="chunk_id is not a valid UUID"):
        validate_arguments(ADJACENT_CHUNKS_TOOL_NAME, {"chunk_id": "not-a-uuid"})
    with pytest.raises(ToolArgumentError, match="window must be between 1 and 2"):
        validate_arguments(
            ADJACENT_CHUNKS_TOOL_NAME, {"chunk_id": str(chunk_id), "window": 3}
        )
    with pytest.raises(ToolArgumentError, match="Unknown argument keys: project"):
        validate_arguments(
            ADJACENT_CHUNKS_TOOL_NAME, {"chunk_id": str(chunk_id), "project": "p"}
        )
    ingest = validate_arguments("ingest", {"text": "hi", "filename": "a.md"})
    assert ingest["content"] == b"hi"
    assert ingest["mime"] == "text/markdown"
    assert validate_arguments("search_query_space", {"query": "people"}) == {
        "query": "people",
        "k": 10,
    }
    assert validate_arguments("resolve_entity", {"name": "Ada"}) == {"name": "Ada"}
    with pytest.raises(ToolArgumentError, match="Unknown argument keys: project"):
        validate_arguments("resolve_entity", {"name": "Ada", "project": "p"})
    with pytest.raises(ToolArgumentError, match="Missing required arguments: name"):
        validate_arguments("resolve_entity", {})
    with pytest.raises(ToolArgumentError, match="Unknown argument keys: path"):
        validate_arguments("ingest", {"path": "/tmp/x"}, path_ingest=False)
    with pytest.raises(ValueError, match="not a memory tool"):
        validate_arguments("examples.top_entities", {})


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("query_sql", {"sql": "SELECT 1"}),
        ("run_saved_query", {"namespace": "examples", "name": "safe"}),
    ],
)
def test_local_mcp_enforces_sql_row_cap_at_runtime(
    name: str, arguments: dict[str, object]
) -> None:
    surface = MagicMock(deployment_id=_DEPLOYMENT)
    facade = MagicMock(deployment_id=_DEPLOYMENT)
    execute = getattr(facade, name)
    execute.return_value.model_dump.return_value = {"rows": []}
    server = OperationMcpServer(surface=surface, open_query=facade)
    accepted = server.call_tool(name=name, arguments={**arguments, "max_rows": 1000})
    assert accepted["isError"] is False
    assert execute.call_args.kwargs["max_rows"] == 1000
    execute.reset_mock()
    refused = server.call_tool(name=name, arguments={**arguments, "max_rows": 1001})
    assert refused["isError"] is True
    assert "max_rows" in str(refused["content"])
    execute.assert_not_called()


def test_engine_mcp_offers_no_path_and_refuses_it() -> None:
    """The engine does not run on the caller's machine, so `path` is unknown."""
    surface = MagicMock()
    surface.deployment_id = _DEPLOYMENT
    ingest = MagicMock()
    server = OperationMcpServer(
        surface=surface, ingest=ingest, pipeline_readiness=MagicMock()
    )
    tools = server.list_tools()["tools"]
    assert isinstance(tools, list)
    assert tools[0]["name"] == "ingest"
    assert "path" not in tools[0]["inputSchema"]["properties"]
    result = server.call_tool(name="ingest", arguments={"path": "/etc/hosts"})
    assert result["isError"] is True
    assert "Unknown argument keys: path" in str(result["content"])
    ingest.ingest.assert_not_called()


def _deployment_tools(**composed: object) -> dict[str, int]:
    """Build an API with the given optional ports and read `GET /deployment`."""
    build_info = MagicMock()
    build_info.build_info.return_value = DeploymentBuildInfo(build_revision="abc")
    app = build_api(
        engine=MagicMock(),
        deployment_id=_DEPLOYMENT,
        build_info=build_info,
        **composed,  # type: ignore[arg-type]
    )
    response = TestClient(app).get("/deployment")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["build_revision"] == "abc"
    return body["tools"]


def test_deployment_reports_exactly_the_composed_tools() -> None:
    """`tools` follows composition: query tools with open query, archive with archive."""
    assert _deployment_tools() == {}

    surface = MagicMock()
    surface.deployment_id = _DEPLOYMENT
    open_query = MagicMock()
    open_query.deployment_id = _DEPLOYMENT
    everything = _deployment_tools(
        surface=surface,
        open_query=open_query,
        ingest=MagicMock(),
        pipeline_readiness=MagicMock(),
        archive=MagicMock(),
        forget=MagicMock(),
        document_search=MagicMock(),
        section_history=MagicMock(),
        document_references=MagicMock(),
        tags=MagicMock(),
        identity=MagicMock(),
    )
    assert everything == {
        definition.name: definition.tool_version for definition in memory_tools()
    }

    operations_only = _deployment_tools(surface=surface)
    assert set(operations_only) == {*OPERATION_TOOL_NAMES, ADJACENT_CHUNKS_TOOL_NAME}
    assert operations_only["facts_context"] == tool("facts_context").tool_version
    assert (
        operations_only[ADJACENT_CHUNKS_TOOL_NAME]
        == tool(ADJACENT_CHUNKS_TOOL_NAME).tool_version
    )


def test_read_only_mode_preserves_adjacent_chunks() -> None:
    """Read-only MCP mode preserves read tools including adjacent_chunks."""
    read_only_tools = _render(read_only=True)
    assert ADJACENT_CHUNKS_TOOL_NAME in read_only_tools
    assert "ingest" not in read_only_tools
    assert "archive_document" not in read_only_tools


def test_catalogue_imports_without_the_engine() -> None:
    """The base install can import it: no engine module loads with it."""
    probe = (
        "import sys, remember.mcp_tools\n"
        "loaded = sorted(m for m in sys.modules if m.split('.')[0] == 'rememberstack')\n"
        "assert not loaded, loaded\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True)


def test_search_documents_arguments_become_one_request() -> None:
    """Flat tool arguments split into the request and its filters."""
    parsed = validate_arguments(
        "search_documents",
        {
            "query": "q3 sales",
            "family": ["office"],
            "authors": ["alice@acme.com"],
            "created_from": "2025-01-01T00:00:00Z",
            "versions": "all",
            "k": 5,
        },
    )
    request = parsed["request"]
    assert isinstance(request, DocumentSearchRequest)
    assert request.query == "q3 sales"
    assert request.filters.family == ("office",)
    assert request.filters.authors == ("alice@acme.com",)
    assert request.filters.created_from == datetime(2025, 1, 1, tzinfo=UTC)
    assert request.versions == "all"
    assert request.k == 5
    with pytest.raises(ToolArgumentError, match="Unknown argument keys: title"):
        validate_arguments("search_documents", {"title": "x"})
    with pytest.raises(ToolArgumentError, match="cursor pages filter-only"):
        validate_arguments("search_documents", {"query": "x", "cursor": "abc"})
    with pytest.raises(ToolArgumentError, match="created_from"):
        validate_arguments("search_documents", {"created_from": "2025-01-01T00:00:00"})


def test_engine_mcp_offers_search_documents_only_when_composed() -> None:
    """The engine lists and answers search_documents through its port."""
    surface = MagicMock()
    surface.deployment_id = _DEPLOYMENT
    without = OperationMcpServer(surface=surface)
    names = [entry["name"] for entry in without.list_tools()["tools"]]  # type: ignore[union-attr]
    assert "search_documents" not in names
    refused = without.call_tool(name="search_documents", arguments={})
    assert refused["isError"] is True
    assert "tool_not_composed" in str(refused["content"])

    search = MagicMock()
    search.search_documents.return_value = DocumentSearchPage(
        documents=(), as_of=datetime(2026, 1, 1, tzinfo=UTC)
    )
    server = OperationMcpServer(surface=surface, document_search=search)
    names = [entry["name"] for entry in server.list_tools()["tools"]]  # type: ignore[union-attr]
    assert names[0] == "search_documents"
    result = server.call_tool(
        name="search_documents", arguments={"query": "report", "k": 3}
    )
    assert result["isError"] is False
    call = search.search_documents.call_args.kwargs
    assert call["deployment_id"] == _DEPLOYMENT
    assert call["request"] == DocumentSearchRequest(query="report", k=3)

    search.search_documents.side_effect = ValueError("cursor is malformed")
    bad = server.call_tool(name="search_documents", arguments={"cursor": "zz"})
    assert bad["isError"] is True
    assert "cursor is malformed" in str(bad["content"])


def test_engine_mcp_offers_section_history_only_when_composed() -> None:
    """The engine lists and answers section_history through its port (D140)."""
    surface = MagicMock()
    surface.deployment_id = _DEPLOYMENT
    without = OperationMcpServer(surface=surface)
    names = [entry["name"] for entry in without.list_tools()["tools"]]  # type: ignore[union-attr]
    assert "section_history" not in names
    refused = without.call_tool(name="section_history", arguments={})
    assert "tool_not_composed" in str(refused["content"])

    doc_id = UUID("75000000-0000-0000-0000-000000000001")
    history = MagicMock()
    history.section_history.return_value = SectionHistoryPage(
        doc_id=doc_id,
        section_key="per-diem",
        periodised=False,
        rows=(),
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        believed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    server = OperationMcpServer(surface=surface, section_history=history)
    names = [entry["name"] for entry in server.list_tools()["tools"]]  # type: ignore[union-attr]
    assert names[0] == "section_history"
    result = server.call_tool(
        name="section_history",
        arguments={"doc_id": str(doc_id), "section_key": "per-diem", "limit": 3},
    )
    assert result["isError"] is False
    call = history.section_history.call_args.kwargs
    assert call["deployment_id"] == _DEPLOYMENT
    assert call["request"] == SectionHistoryRequest(
        doc_id=doc_id, section_key="per-diem", limit=3
    )

    history.section_history.side_effect = DocumentNotFoundError(doc_id)
    missing = server.call_tool(
        name="section_history",
        arguments={"doc_id": str(doc_id), "section_key": "per-diem"},
    )
    assert missing["isError"] is True
    assert "document_not_found" in str(missing["content"])
