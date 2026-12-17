"""Layer 1 MCP memory verbs from `remember.mcp_tools`: ingest + pipeline_readiness on both servers."""

from __future__ import annotations

import base64
from datetime import datetime
from datetime import UTC
import json
import logging
from pathlib import Path
from typing import Any
from typing import cast
from typing import Literal
from uuid import UUID
from uuid import uuid4

import httpx
import pytest

from remember.client import MemoryClient
from remember.errors import MemoryApiError
from remember.mcp_engine import EngineMcpServer
from remember.mcp_tools import ADJACENT_CHUNKS_TOOL_NAME
from remember.mcp_tools import handle_memory_write_tool
from remember.mcp_tools import map_error
from remember.mcp_tools import McpMemorySettings
from remember.mcp_tools import memory_tools
from remember.mcp_tools import OPERATION_TOOL_NAMES
from remember.mcp_tools import render_tools_list
from remember.mcp_tools import tool
from rememberstack.model.client import CapabilityReadiness
from rememberstack.model.client import PipelineReadinessReport
from rememberstack.model.client import ReadinessRequirements
from rememberstack.model.client import VersionPipelineReadiness
from rememberstack.model.documents import DocumentUpload
from rememberstack.model.documents import IngestedVersion
from rememberstack.surfaces.mcp import OperationMcpServer

_DEPLOYMENT = UUID("57000000-0000-0000-0000-000000000001")
_DOC = UUID("57000000-0000-0000-0000-000000000002")
_VERSION = UUID("57000000-0000-0000-0000-000000000003")


def _requirements(*, p3: bool = False) -> ReadinessRequirements:
    """Return the exhaustive ordinary-recall readiness request."""
    return ReadinessRequirements(pipeline=True, p1=True, live_graph=True, p3=p3)


def _capabilities(*, require: ReadinessRequirements) -> dict[str, CapabilityReadiness]:
    """Return a compact ready capability payload for surface fixtures."""
    checked_at = datetime(2026, 8, 27, tzinfo=UTC)
    return {
        name: CapabilityReadiness(
            required=required, ready=True, checked_at=checked_at, reason="ready"
        )
        for name, required in require.model_dump().items()
    }


class _RecordingWriteBackend:
    """In-memory backend for shared-module unit tests."""

    def __init__(
        self,
        *,
        max_body: int | None = None,
        created: bool = True,
        parked: Literal["no_route"] | None = None,
        fail: BaseException | None = None,
    ) -> None:
        self.max_body = max_body
        self.created = created
        self.parked: Literal["no_route"] | None = parked
        self.fail = fail
        self.last_ingest: dict[str, object] | None = None
        self.last_readiness: dict[str, object] | None = None

    def ingest(
        self,
        *,
        content: bytes,
        filename: str,
        mime: str,
        title: str | None,
        source_kind: str | None,
        source_ref: str | None,
        source_modified_at: datetime | None,
        versioning_mode: Literal["snapshot", "living"],
        source_version_ref: str | None,
        version_key: str | None = None,
        effective_from: datetime | None = None,
        effective_until: datetime | None = None,
        tags: tuple[str, ...] = (),
        allow_forgotten: bool = False,
        processing: Literal["files_only", "sources", "full"] | None = None,
    ) -> IngestedVersion:
        if self.fail is not None:
            raise self.fail
        self.last_ingest = {
            "allow_forgotten": allow_forgotten,
            "processing": processing,
            "tags": tags,
            "version_key": version_key,
            "effective_from": effective_from,
            "effective_until": effective_until,
            "content": content,
            "filename": filename,
            "mime": mime,
            "title": title,
            "source_kind": source_kind,
            "source_ref": source_ref,
            "source_modified_at": source_modified_at,
            "versioning_mode": versioning_mode,
            "source_version_ref": source_version_ref,
        }
        return IngestedVersion(
            deployment_id=_DEPLOYMENT,
            doc_id=_DOC,
            version_id=_VERSION,
            content_hash="a" * 64,
            created=self.created,
            mime="text/markdown",
            title=None,
            versioning_mode="snapshot",
            parked=self.parked,
            processing=processing,
        )

    def pipeline_readiness(
        self, *, version_ids: tuple[UUID, ...], require: ReadinessRequirements
    ) -> PipelineReadinessReport:
        if self.fail is not None:
            raise self.fail
        self.last_readiness = {"version_ids": version_ids, "require": require}
        return PipelineReadinessReport(
            ready=True,
            versions=(
                VersionPipelineReadiness(
                    version_id=version_ids[0], ready=True, stages=()
                ),
            ),
            capabilities=_capabilities(require=require),  # type: ignore[arg-type]
        )

    def max_ingest_body_bytes(self) -> int | None:
        return self.max_body


class _StubOperationSurface:
    """Minimal operation surface for local MCP composition tests."""

    deployment_id = _DEPLOYMENT

    def descriptors(self) -> list[object]:
        return []

    def run(self, *, name: str, arguments: dict[str, object]) -> object:
        raise AssertionError(f"unexpected operation call {name}")


class _StubIngestPort:
    """Records DocumentUpload-shaped ingest calls."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def ingest(self, *, deployment_id: UUID, upload: DocumentUpload) -> IngestedVersion:
        self.calls.append(
            {"mode": "anonymous", "deployment_id": deployment_id, "upload": upload}
        )
        return IngestedVersion(
            deployment_id=deployment_id,
            doc_id=_DOC,
            version_id=_VERSION,
            content_hash="b" * 64,
            created=True,
            mime="text/markdown",
            title=None,
            versioning_mode="snapshot",
        )

    def ingest_observed(
        self,
        *,
        deployment_id: UUID,
        source_kind: str,
        source_ref: str,
        upload: DocumentUpload,
        versioning_mode: str,
        source_modified_at: datetime | None,
        source_version_ref: str | None,
        sync_cycle_id: UUID | None,
    ) -> IngestedVersion:
        self.calls.append(
            {
                "mode": "observed",
                "deployment_id": deployment_id,
                "source_kind": source_kind,
                "source_ref": source_ref,
                "upload": upload,
                "versioning_mode": versioning_mode,
                "source_modified_at": source_modified_at,
                "source_version_ref": source_version_ref,
                "sync_cycle_id": sync_cycle_id,
            }
        )
        return IngestedVersion(
            deployment_id=deployment_id,
            doc_id=_DOC,
            version_id=_VERSION,
            content_hash="c" * 64,
            created=True,
            mime="text/markdown",
            title=None,
            versioning_mode="snapshot",
        )


class _StubReadinessPort:
    """Returns a ready report for any version ids."""

    def inspect(
        self,
        *,
        version_ids: tuple[UUID, ...],
        require: ReadinessRequirements,
        include_blockers: bool = False,
        include_pending_quote: bool = False,
    ) -> PipelineReadinessReport:
        return PipelineReadinessReport(
            ready=True,
            versions=tuple(
                VersionPipelineReadiness(version_id=version_id, ready=True, stages=())
                for version_id in version_ids
            ),
            capabilities=_capabilities(require=require),  # type: ignore[arg-type]
        )


def _error_payload(result: dict[str, object]) -> dict[str, object]:
    assert result["isError"] is True
    content = result["content"]
    assert isinstance(content, list) and content
    block = content[0]
    assert isinstance(block, dict)
    return json.loads(str(block["text"]))["error"]


def _success_payload(result: dict[str, object]) -> dict[str, Any]:
    assert result["isError"] is False
    content = result["content"]
    assert isinstance(content, list) and content
    block = content[0]
    assert isinstance(block, dict)
    return cast("dict[str, Any]", json.loads(str(block["text"])))


def _write_descriptors() -> list[dict[str, object]]:
    """The two write tools as a host on the caller's machine renders them."""
    return render_tools_list(
        [tool("ingest"), tool("pipeline_readiness")],
        project=False,
        path_ingest=True,
        read_only=False,
    )


def _settings_with_root(
    root: Path, *, max_bytes: int | None = None
) -> McpMemorySettings:
    """Build path-safety settings for tests without mutating process env."""
    kwargs: dict[str, object] = {"ingest_roots": (root,)}
    if max_bytes is not None:
        kwargs["path_read_max_bytes"] = max_bytes
    return McpMemorySettings(**kwargs)  # type: ignore[arg-type]


def test_memory_write_descriptors_are_stable() -> None:
    """Both tools advertise fixed names, lineage guidance, and terminal-stop rules."""
    descriptors = _write_descriptors()
    assert [item["name"] for item in descriptors] == ["ingest", "pipeline_readiness"]
    ingest = descriptors[0]
    readiness = descriptors[1]
    assert isinstance(ingest["description"], str)
    assert "source_kind" in ingest["description"]
    assert "source_ref" in ingest["description"]
    assert "REMEMBERSTACK_MCP_INGEST_ROOTS" in ingest["description"]
    assert isinstance(readiness["description"], str)
    assert "if any stages[].status is dead_letter, STOP" in readiness["description"]
    assert "status=failed is NOT terminal" in readiness["description"]
    assert "created=false" in readiness["description"]
    assert "may still be processing" in readiness["description"]
    assert "live_graph" in readiness["description"]
    assert "p3=false" in readiness["description"]
    assert (
        "20–30 minutes" in readiness["description"]
        or "20-30" in readiness["description"]
    )
    ingest_schema = ingest["inputSchema"]
    assert isinstance(ingest_schema, dict)
    assert ingest_schema["additionalProperties"] is False
    assert "oneOf" in ingest_schema
    readiness_schema = readiness["inputSchema"]
    assert isinstance(readiness_schema, dict)
    assert readiness_schema["required"] == ["version_ids", "require"]


@pytest.mark.parametrize(
    ("instance", "should_validate"),
    [
        ({}, False),
        ({"path": "/tmp/x"}, True),
        ({"text": "hi", "filename": "a.md"}, True),
        ({"content_base64": "YQ==", "filename": "a.bin"}, True),
        ({"path": "/tmp/x", "text": "hi"}, False),
        ({"path": "/tmp/x", "text": "hi", "filename": "a.md"}, False),
        ({"path": "/tmp/x", "content_base64": "YQ==", "filename": "a.bin"}, False),
        ({"text": "hi", "content_base64": "YQ==", "filename": "a.md"}, False),
        (
            {
                "path": "/tmp/x",
                "text": "hi",
                "content_base64": "YQ==",
                "filename": "a.md",
            },
            False,
        ),
        ({"text": "hi"}, False),  # text without filename
        ({"content_base64": "YQ=="}, False),
        ({"filename": "a.md"}, False),
    ],
)
def test_ingest_schema_mode_matrix_with_jsonschema(
    instance: dict[str, object], should_validate: bool
) -> None:
    """Advertised oneOf forbids multi-mode payloads; 0/1/2/3-mode matrix holds."""
    jsonschema = pytest.importorskip("jsonschema")
    schema = _write_descriptors()[0]["inputSchema"]
    assert isinstance(schema, dict)
    validator = jsonschema.Draft202012Validator(schema)
    errors = list(validator.iter_errors(instance))
    if should_validate:
        assert errors == [], f"expected valid for {instance!r}, got {errors!r}"
    else:
        assert errors, f"expected invalid for {instance!r}"


def test_ingest_text_happy_path_points_at_pipeline_readiness() -> None:
    """Successful ingest returns version_id and async guidance, never blocks."""
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={
            "text": "remember this",
            "filename": "note.md",
            "source_kind": "agent",
            "source_ref": "conv-1",
        },
        backend=backend,
    )
    payload = _success_payload(result)
    assert payload["version_id"] == str(_VERSION)
    assert payload["created"] is True
    assert payload["pipeline"]["next_tool"] == "pipeline_readiness"
    assert payload["pipeline"]["poll_with"] == {
        "version_ids": [str(_VERSION)],
        "require": {"pipeline": True, "p1": True, "live_graph": True, "p3": False},
    }
    guidance = payload["pipeline"]["guidance"].lower()
    assert "stop immediately if any stages[].status is dead_letter" in guidance
    assert "failed stage is retrying" in guidance
    assert "live_graph" in guidance and "p3=false" in guidance
    assert backend.last_ingest is not None
    assert backend.last_ingest["content"] == b"remember this"
    assert backend.last_ingest["mime"] == "text/markdown"
    assert backend.last_ingest["source_kind"] == "agent"


def test_ingest_created_false_guidance_is_honest() -> None:
    """Content-hash no-op still points at a single readiness check."""
    backend = _RecordingWriteBackend(created=False)
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "same bytes", "filename": "note.md"},
        backend=backend,
    )
    payload = _success_payload(result)
    assert payload["created"] is False
    assert (
        "no-op" in payload["pipeline"]["guidance"].lower()
        or "already" in payload["pipeline"]["guidance"].lower()
    )
    guidance = payload["pipeline"]["guidance"].lower()
    assert "may still be processing" in guidance
    assert "keep polling" in guidance
    assert "dead_letter" in guidance and "failed stage is retrying" in guidance


def test_ingest_parked_no_route_tells_the_agent_not_to_poll() -> None:
    """An unrouted MIME is reported at ingest, so the agent tells the user now."""
    backend = _RecordingWriteBackend(parked="no_route")
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={
            "content_base64": base64.b64encode(b"%PDF-1.7").decode(),
            "filename": "scan.pdf",
        },
        backend=backend,
    )
    payload = _success_payload(result)
    assert payload["parked"] == "no_route"
    assert payload["pipeline"]["status"] == "parked_no_route"
    assert "next_tool" not in payload["pipeline"]
    guidance = payload["pipeline"]["guidance"].lower()
    assert "do not poll pipeline_readiness" in guidance
    assert "conversion route" in guidance


def test_ingest_path_and_base64_modes(tmp_path: Path) -> None:
    """Path (with roots) and content_base64 resolve bytes with documented mime defaults."""
    source = tmp_path / "doc.bin"
    source.write_bytes(b"\x00\x01\x02")
    backend = _RecordingWriteBackend()
    settings = _settings_with_root(tmp_path)

    path_result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(source)},
        backend=backend,
        settings=settings,
    )
    path_payload = _success_payload(path_result)
    assert path_payload["version_id"] == str(_VERSION)
    assert backend.last_ingest is not None
    assert backend.last_ingest["content"] == b"\x00\x01\x02"
    assert backend.last_ingest["filename"] == "doc.bin"

    encoded = base64.b64encode(b"pdf-bytes").decode("ascii")
    b64_result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"content_base64": encoded, "filename": "x.pdf"},
        backend=backend,
    )
    _success_payload(b64_result)
    assert backend.last_ingest is not None
    assert backend.last_ingest["content"] == b"pdf-bytes"
    assert backend.last_ingest["mime"] == "application/pdf"


def test_path_without_roots_is_rejected(tmp_path: Path) -> None:
    """Fail closed: path is refused when REMEMBERSTACK_MCP_INGEST_ROOTS is empty."""
    source = tmp_path / "secret.md"
    source.write_text("nope", encoding="utf-8")
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(source)},
        backend=backend,
        settings=McpMemorySettings(ingest_roots=()),
    )
    payload = _error_payload(result)
    assert payload["code"] == "path_not_allowed"
    assert payload["retryable"] is False
    assert "REMEMBERSTACK_MCP_INGEST_ROOTS" in str(payload["detail"])
    assert backend.last_ingest is None


def test_path_symlink_escape_is_rejected(tmp_path: Path) -> None:
    """Resolved path must stay inside a configured root after symlink resolution."""
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("exfil", encoding="utf-8")
    link = root / "escape"
    link.symlink_to(secret)
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(link)},
        backend=backend,
        settings=_settings_with_root(root),
    )
    payload = _error_payload(result)
    assert payload["code"] == "path_not_allowed"
    assert backend.last_ingest is None


def test_path_fifo_is_rejected(tmp_path: Path) -> None:
    """Non-regular files (FIFO) are rejected before read."""
    import os

    root = tmp_path / "root"
    root.mkdir()
    fifo = root / "pipe"
    os.mkfifo(fifo)
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(fifo)},
        backend=backend,
        settings=_settings_with_root(root),
    )
    payload = _error_payload(result)
    assert payload["code"] == "path_not_regular_file"
    assert backend.last_ingest is None


def test_path_directory_is_rejected(tmp_path: Path) -> None:
    """Directories are not regular files."""
    root = tmp_path / "root"
    root.mkdir()
    nested = root / "dir"
    nested.mkdir()
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(nested)},
        backend=backend,
        settings=_settings_with_root(root),
    )
    payload = _error_payload(result)
    assert payload["code"] == "path_not_regular_file"


def test_path_oversized_hits_local_resource_guard(tmp_path: Path) -> None:
    """LOCAL RESOURCE GUARD bounds path reads when no capability limit exists."""
    root = tmp_path / "root"
    root.mkdir()
    big = root / "big.bin"
    big.write_bytes(b"x" * 100)
    backend = _RecordingWriteBackend(max_body=None)
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(big)},
        backend=backend,
        settings=_settings_with_root(root, max_bytes=50),
    )
    payload = _error_payload(result)
    assert payload["code"] == "path_too_large"
    assert "LOCAL RESOURCE GUARD" in str(payload["detail"])
    assert backend.last_ingest is None


def test_path_oversized_uses_capability_cap_when_served(tmp_path: Path) -> None:
    """When a capability limit is served, path reads use that bound."""
    root = tmp_path / "root"
    root.mkdir()
    big = root / "big.bin"
    big.write_bytes(b"x" * 100)
    backend = _RecordingWriteBackend(max_body=40)
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(big)},
        backend=backend,
        settings=_settings_with_root(root, max_bytes=10_000),
    )
    payload = _error_payload(result)
    assert payload["code"] == "path_too_large"
    assert "capability" in str(payload["detail"]).lower()


def test_path_embedded_nul_is_rejected(tmp_path: Path) -> None:
    """Embedded NUL in path strings is rejected before filesystem access."""
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(tmp_path / "a") + "\x00.txt"},
        backend=backend,
        settings=_settings_with_root(tmp_path),
    )
    assert _error_payload(result)["code"] == "path_not_allowed"


def test_filename_override_mime_matches_sdk_path_name(tmp_path: Path) -> None:
    """MIME is guessed from the real path name, not an overridden filename (SDK)."""
    root = tmp_path / "root"
    root.mkdir()
    source = root / "report.md"
    source.write_text("# hi", encoding="utf-8")
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(source), "filename": "report.pdf"},
        backend=backend,
        settings=_settings_with_root(root),
    )
    _success_payload(result)
    assert backend.last_ingest is not None
    assert backend.last_ingest["filename"] == "report.pdf"
    assert backend.last_ingest["mime"] == "text/markdown"


def test_ingest_rejects_mutual_exclusion_and_lineage_pair() -> None:
    """Exactly one body source; source_kind/source_ref must travel together."""
    backend = _RecordingWriteBackend()
    both_bodies = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "a", "filename": "a.md", "path": "/tmp/x"},
        backend=backend,
    )
    assert _error_payload(both_bodies)["code"] == "invalid_arguments"

    half_lineage = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "a", "filename": "a.md", "source_kind": "agent"},
        backend=backend,
    )
    assert _error_payload(half_lineage)["code"] == "source_lineage_pair"

    living_without_pair = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "a", "filename": "a.md", "versioning_mode": "living"},
        backend=backend,
    )
    assert _error_payload(living_without_pair)["code"] == "source_lineage_pair"


@pytest.mark.parametrize(
    "extra",
    [
        {"source_modified_at": "2026-08-10T12:00:00+00:00"},
        {"source_version_ref": "rev-1"},
    ],
)
def test_lineage_extras_require_pair(extra: dict[str, object]) -> None:
    """source_modified_at / source_version_ref alone require the lineage pair."""
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "a", "filename": "a.md", **extra},
        backend=backend,
    )
    assert _error_payload(result)["code"] == "source_lineage_pair"


def test_lone_surrogate_utf8_is_encoding_error() -> None:
    """Lone surrogates are not valid UTF-8 bodies."""
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "bad\ud800text", "filename": "a.md"},
        backend=backend,
    )
    payload = _error_payload(result)
    assert payload["code"] == "encoding_error"
    assert payload["retryable"] is False
    assert backend.last_ingest is None


def test_ingest_path_unreadable_and_bad_base64(tmp_path: Path) -> None:
    """Local path errors and bad base64 fail closed before the backend."""
    backend = _RecordingWriteBackend()
    missing = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(tmp_path / "no-such-file.md")},
        backend=backend,
        settings=_settings_with_root(tmp_path),
    )
    assert _error_payload(missing)["code"] == "path_unreadable"

    bad_b64 = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"content_base64": "%%%", "filename": "x.bin"},
        backend=backend,
    )
    assert _error_payload(bad_b64)["code"] == "invalid_arguments"

    data_url = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={
            "content_base64": "data:text/plain;base64,YQ==",
            "filename": "x.txt",
        },
        backend=backend,
    )
    assert _error_payload(data_url)["code"] == "invalid_arguments"
    assert backend.last_ingest is None


def test_capability_limit_preflight_only_when_served() -> None:
    """O1: size preflight uses served capability; absent limit means no preflight."""
    limited = _RecordingWriteBackend(max_body=4)
    too_big = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "12345", "filename": "a.txt"},
        backend=limited,
    )
    assert _error_payload(too_big)["code"] == "body_too_large"
    assert limited.last_ingest is None

    unlimited = _RecordingWriteBackend(max_body=None)
    large_ok = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "x" * 2_000_000, "filename": "big.txt"},
        backend=unlimited,
    )
    assert large_ok["isError"] is False
    assert unlimited.last_ingest is not None
    assert len(unlimited.last_ingest["content"]) == 2_000_000  # type: ignore[arg-type]


def test_empty_body_from_empty_path_file(tmp_path: Path) -> None:
    """Empty files are rejected as empty_body before the backend call."""
    empty = tmp_path / "empty.md"
    empty.write_bytes(b"")
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"path": str(empty)},
        backend=backend,
        settings=_settings_with_root(tmp_path),
    )
    assert _error_payload(result)["code"] == "empty_body"
    assert backend.last_ingest is None


def test_pipeline_readiness_happy_path() -> None:
    """Readiness returns the report shape without a second envelope."""
    backend = _RecordingWriteBackend()
    result = handle_memory_write_tool(
        path_ingest=True,
        name="pipeline_readiness",
        arguments={
            "version_ids": [str(_VERSION)],
            "require": _requirements(p3=True).model_dump(),
        },
        backend=backend,
    )
    payload = _success_payload(result)
    assert payload["ready"] is True
    assert payload["versions"][0]["version_id"] == str(_VERSION)
    assert backend.last_readiness == {
        "version_ids": (_VERSION,),
        "require": _requirements(p3=True),
    }


def test_pipeline_readiness_rejects_bad_args() -> None:
    """Version ids and all four strict Boolean capability keys are required."""
    backend = _RecordingWriteBackend()
    missing = handle_memory_write_tool(
        path_ingest=True, name="pipeline_readiness", arguments={}, backend=backend
    )
    assert _error_payload(missing)["code"] == "invalid_arguments"

    as_int = handle_memory_write_tool(
        path_ingest=True,
        name="pipeline_readiness",
        arguments={"version_ids": [str(_VERSION)], "require": {"pipeline": True}},
        backend=backend,
    )
    assert _error_payload(as_int)["code"] == "invalid_arguments"

    empty_list = handle_memory_write_tool(
        path_ingest=True,
        name="pipeline_readiness",
        arguments={"version_ids": []},
        backend=backend,
    )
    assert _error_payload(empty_list)["code"] == "invalid_arguments"

    non_string = handle_memory_write_tool(
        path_ingest=True,
        name="pipeline_readiness",
        arguments={"version_ids": [123]},
        backend=backend,
    )
    assert _error_payload(non_string)["code"] == "invalid_arguments"

    malformed = handle_memory_write_tool(
        path_ingest=True,
        name="pipeline_readiness",
        arguments={"version_ids": ["not-a-uuid"]},
        backend=backend,
    )
    assert _error_payload(malformed)["code"] == "invalid_arguments"

    over_limit = handle_memory_write_tool(
        path_ingest=True,
        name="pipeline_readiness",
        arguments={"version_ids": [str(uuid4()) for _ in range(1001)]},
        backend=backend,
    )
    assert _error_payload(over_limit)["code"] == "invalid_arguments"


@pytest.mark.parametrize(
    ("status_code", "detail", "expected_code", "retryable", "expected_status"),
    [
        (413, "body_too_large", "body_too_large", False, 413),
        (422, "empty_body", "empty_body", False, 422),
        (403, "dispatch_refused:cap_hit", "dispatch_refused", False, 403),
        (423, "dispatch_parked:policy", "dispatch_parked", False, 423),
        (401, "missing token", "unauthorized", False, 401),
        (403, "wrong deployment", "insufficient_permission", False, 403),
        (400, "bad request", "engine_client_error", False, 400),
        (502, "data_plane_upstream_error", "engine_unavailable", True, 502),
        (0, "connection reset", "transport_error", True, 0),
        (403, "spend_safety:reservation_refused", "spend_safety", False, 403),
        (402, "reservation_refused:no_budget", "spend_safety", False, 402),
        (429, "spend_cap:daily", "spend_safety", False, 429),
        (429, "slow down", "rate_limited", True, 429),
    ],
)
def test_error_mapping_table(
    status_code: int,
    detail: str,
    expected_code: str,
    retryable: bool,
    expected_status: int,
) -> None:
    """Cloud and engine failures map to exact structured envelopes."""
    error = map_error(MemoryApiError(status_code=status_code, detail=detail))
    assert error.code == expected_code
    assert error.retryable is retryable
    assert error.status_code == expected_status
    assert error.agent_action
    if expected_code == "dispatch_refused":
        assert error.reason_code == "cap_hit"
    if expected_code == "dispatch_parked":
        assert error.reason_code == "policy"
    if expected_code == "spend_safety" and ":" in detail:
        assert error.reason_code is not None


def test_unexpected_exception_is_internal_error_and_logged(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unknown failures are non-retryable internal_error with a logged traceback."""
    # Surface fixtures migrate in-process, and Alembic's `fileConfig` runs with
    # `disable_existing_loggers` at its default of True — so by the time this
    # test runs inside the full suite, this module's logger has been disabled
    # and caplog sees nothing. Production applies migrations in a separate
    # `setup` container that exits before the API starts (compose.yaml), so the
    # side effect is test-order-only. Re-enable the logger rather than drop the
    # assertions: the logged traceback is how an operator finds a programmer
    # defect that reached an MCP client.
    tool_logger = logging.getLogger(handle_memory_write_tool.__module__)
    monkeypatch.setattr(tool_logger, "disabled", False)
    backend = _RecordingWriteBackend(fail=RuntimeError("boom programmer defect"))
    with caplog.at_level(logging.ERROR):
        result = handle_memory_write_tool(
            path_ingest=True,
            name="ingest",
            arguments={"text": "x", "filename": "x.md"},
            backend=backend,
        )
    payload = _error_payload(result)
    assert payload["code"] == "internal_error"
    assert payload["retryable"] is False
    assert payload["status_code"] is None
    assert any("internal_error" in record.message for record in caplog.records)
    assert any(record.exc_info is not None for record in caplog.records)


def test_backend_errors_surface_as_structured_tool_errors() -> None:
    """HTTP-style backend failures become isError JSON, not bare strings."""
    backend = _RecordingWriteBackend(
        fail=MemoryApiError(status_code=403, detail="dispatch_refused:halt")
    )
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "x", "filename": "x.md"},
        backend=backend,
    )
    payload = _error_payload(result)
    assert payload["code"] == "dispatch_refused"
    assert payload["reason_code"] == "halt"
    assert payload["retryable"] is False


def test_tool_not_composed_when_backend_absent() -> None:
    """Local operation-only composition returns tool_not_composed for writes."""
    result = handle_memory_write_tool(
        path_ingest=True,
        name="ingest",
        arguments={"text": "x", "filename": "x.md"},
        backend=None,
    )
    assert _error_payload(result)["code"] == "tool_not_composed"


def test_local_mcp_omits_write_tools_without_ports() -> None:
    """O2: operation-only local MCP lists the operations, adjacent_chunks, and no write tools."""
    server = OperationMcpServer(
        surface=_StubOperationSurface()  # type: ignore[arg-type]
    )
    names = [tool["name"] for tool in server.list_tools()["tools"]]  # type: ignore[index]
    assert names == [*OPERATION_TOOL_NAMES, ADJACENT_CHUNKS_TOOL_NAME]
    result = server.call_tool(
        name="ingest", arguments={"text": "x", "filename": "a.md"}
    )
    assert _error_payload(result)["code"] == "tool_not_composed"
    for name in ("list_identity_merges", "unmerge_identity", "decide_identity_pair"):
        refused = server.call_tool(name=name, arguments={})
        assert _error_payload(refused)["code"] == "tool_not_composed"


def test_local_mcp_refuses_half_wired_ports() -> None:
    """Half-composing ingest without readiness (or vice versa) fails closed."""
    with pytest.raises(ValueError, match="both be composed"):
        OperationMcpServer(
            surface=_StubOperationSurface(),  # type: ignore[arg-type]
            ingest=_StubIngestPort(),  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="both be composed"):
        OperationMcpServer(
            surface=_StubOperationSurface(),  # type: ignore[arg-type]
            pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
        )


def test_local_mcp_wires_write_tools_when_ports_composed() -> None:
    """Full local composition advertises and dispatches the static write pair."""
    ingest = _StubIngestPort()
    server = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=ingest,  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    names = [tool["name"] for tool in server.list_tools()["tools"]]  # type: ignore[index]
    assert names[:2] == ["ingest", "pipeline_readiness"]

    result = server.call_tool(
        name="ingest",
        arguments={
            "text": "local note",
            "filename": "local.md",
            "source_kind": "agent",
            "source_ref": "t1",
            "source_modified_at": "2026-08-10T12:00:00+00:00",
        },
    )
    payload = _success_payload(result)
    assert payload["version_id"] == str(_VERSION)
    assert payload["pipeline"]["poll_with"]["require"] == _requirements().model_dump()
    assert len(ingest.calls) == 1
    assert ingest.calls[0]["mode"] == "observed"
    upload = ingest.calls[0]["upload"]
    assert isinstance(upload, DocumentUpload)
    assert upload.content == b"local note"

    ready = server.call_tool(
        name="pipeline_readiness",
        arguments={
            "version_ids": [str(_VERSION)],
            "require": _requirements().model_dump(),
        },
    )
    assert _success_payload(ready)["ready"] is True


def _served_catalogue() -> dict[str, object]:
    """A ``GET /deployment`` body serving every catalogue tool."""
    return {"tools": {item.name: item.tool_version for item in memory_tools()}}


def test_remember_mcp_lists_write_tools_first_and_ingests() -> None:
    """Engine mode lists the served write tools and proxies ingest/readiness."""
    ingested: list[bytes] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/deployment":
            return httpx.Response(200, json=_served_catalogue())
        if request.url.path == "/ingest":
            ingested.append(request.content)
            return httpx.Response(
                200,
                json={
                    "deployment_id": str(_DEPLOYMENT),
                    "doc_id": str(_DOC),
                    "version_id": str(_VERSION),
                    "content_hash": "d" * 64,
                    "created": True,
                    "mime": "text/markdown",
                    "title": None,
                    "versioning_mode": "snapshot",
                },
            )
        if request.url.path == "/readiness":
            return httpx.Response(
                200,
                json={
                    "ready": False,
                    "versions": [
                        {
                            "version_id": str(_VERSION),
                            "ready": False,
                            "stages": [
                                {
                                    "stage": "structure",
                                    "component_version": "1",
                                    "status": "running",
                                }
                            ],
                        }
                    ],
                    "capabilities": {
                        name: {
                            "required": required,
                            "ready": False,
                            "checked_at": "2026-08-27T00:00:00Z",
                            "reason": "stage_incomplete",
                        }
                        for name, required in _requirements().model_dump().items()
                    },
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})

    transport = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(respond)
    )
    server = EngineMcpServer(client=MemoryClient(client=transport), path_ingest=True)
    names = [tool["name"] for tool in server.list_tools()["tools"]]  # type: ignore[index]
    assert names[:2] == ["ingest", "pipeline_readiness"]

    result = server.call_tool(
        name="ingest", arguments={"text": "remote body", "filename": "r.md"}
    )
    payload = _success_payload(result)
    assert payload["pipeline"]["status"] == "accepted_not_ready"
    assert payload["pipeline"]["poll_with"]["require"] == _requirements().model_dump()
    assert ingested == [b"remote body"]

    readiness = server.call_tool(
        name="pipeline_readiness",
        arguments={
            "version_ids": [str(_VERSION)],
            "require": _requirements().model_dump(),
        },
    )
    ready_payload = _success_payload(readiness)
    assert ready_payload["ready"] is False
    assert ready_payload["versions"][0]["stages"][0]["status"] == "running"


def test_remember_mcp_maps_cloud_body_too_large() -> None:
    """Server-side 413 body_too_large becomes a structured non-retryable error."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ingest":
            return httpx.Response(413, json={"detail": "body_too_large"})
        return httpx.Response(404, json={"detail": "Not Found"})

    transport = httpx.Client(
        base_url="http://memory.test", transport=httpx.MockTransport(respond)
    )
    server = EngineMcpServer(client=MemoryClient(client=transport), path_ingest=True)
    result = server.call_tool(
        name="ingest", arguments={"text": "x", "filename": "x.md"}
    )
    payload = _error_payload(result)
    assert payload["code"] == "body_too_large"
    assert payload["status_code"] == 413
    assert payload["retryable"] is False


def test_remote_and_local_descriptors_match() -> None:
    """Both servers share one schema source for the static write pair."""
    descriptors = _write_descriptors()
    remote_names = [tool["name"] for tool in descriptors]
    assert "recipe" not in json.dumps(descriptors).lower()
    local = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=_StubIngestPort(),  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    local_names = [
        tool["name"]
        for tool in local.list_tools()["tools"]  # type: ignore[index]
        if tool["name"] in {"ingest", "pipeline_readiness"}  # type: ignore[index]
    ]
    assert remote_names == local_names == ["ingest", "pipeline_readiness"]
    _ = uuid4()


def test_mcp_ingest_files_only_does_not_advise_waiting_on_conversion() -> None:
    """D185: files_only ingest omits readiness polling and advises no conversion wait."""
    assert tool("ingest").tool_version == 5
    for created in (True, False):
        backend = _RecordingWriteBackend(created=created)
        result = handle_memory_write_tool(
            path_ingest=True,
            name="ingest",
            arguments={
                "text": "session transcript",
                "filename": "session.log",
                "processing": "files_only",
            },
            backend=backend,
        )
        payload = _success_payload(result)
        assert payload["processing"] == "files_only"
        assert payload["pipeline"]["status"] == "stored_files_only"
        assert "next_tool" not in payload["pipeline"]
        assert "poll_with" not in payload["pipeline"]
        guidance = payload["pipeline"]["guidance"].lower()
        assert "do not wait on conversion" in guidance
        assert "pipeline_readiness" in guidance


def test_mcp_ingest_rejects_invalid_or_unsupported_processing() -> None:
    """Invalid values fail locally; legacy backends without processing fail closed."""
    backend = _RecordingWriteBackend()
    bad = _error_payload(
        handle_memory_write_tool(
            path_ingest=True,
            name="ingest",
            arguments={"text": "x", "filename": "x.md", "processing": "bogus"},
            backend=backend,
        )
    )
    assert bad["code"] == "invalid_arguments"
    assert backend.last_ingest is None

    class _LegacyBackend:
        def ingest(
            self,
            *,
            content: bytes,
            filename: str,
            mime: str,
            title: str | None,
            source_kind: str | None,
            source_ref: str | None,
            source_modified_at: datetime | None,
            versioning_mode: Literal["snapshot", "living"],
            source_version_ref: str | None,
        ) -> IngestedVersion:
            return IngestedVersion(
                deployment_id=_DEPLOYMENT,
                doc_id=_DOC,
                version_id=_VERSION,
                content_hash="a" * 64,
                created=True,
            )

        def pipeline_readiness(
            self, *, version_ids: tuple[UUID, ...], require: ReadinessRequirements
        ) -> PipelineReadinessReport:
            raise AssertionError("unused")

        def max_ingest_body_bytes(self) -> int | None:
            return None

    legacy = _LegacyBackend()
    # Omitting processing still succeeds on legacy backend.
    ok = handle_memory_write_tool(
        path_ingest=False,
        name="ingest",
        arguments={"text": "x", "filename": "x.md"},
        backend=legacy,  # type: ignore[arg-type]
    )
    assert ok["isError"] is False
    # Explicit processing fails closed without calling ingest.
    err = _error_payload(
        handle_memory_write_tool(
            path_ingest=False,
            name="ingest",
            arguments={"text": "x", "filename": "x.md", "processing": "files_only"},
            backend=legacy,  # type: ignore[arg-type]
        )
    )
    assert err["code"] == "processing_levels_unsupported"


def test_in_process_mcp_enforces_supported_processing_and_maps_errors() -> None:
    """OperationMcpServer enforces supported levels, forwards processing, and fails closed."""
    from remember.models import IngestProcessingLevels
    from rememberstack.model import ProcessingLevelConflictError

    class _ConfirmingIngestPort(_StubIngestPort):
        def __init__(
            self,
            *,
            levels: tuple[Literal["files_only", "sources", "full"], ...] = (
                "files_only",
                "sources",
                "full",
            ),
            confirm: bool = True,
            fail: Exception | None = None,
        ) -> None:
            super().__init__()
            self._levels = levels
            self._confirm = confirm
            self._fail = fail

        def processing_levels(self) -> IngestProcessingLevels:
            return IngestProcessingLevels(levels=self._levels, default="full")

        def ingest(
            self, *, deployment_id: UUID, upload: DocumentUpload
        ) -> IngestedVersion:
            if self._fail is not None:
                raise self._fail
            res = super().ingest(deployment_id=deployment_id, upload=upload)
            if self._confirm:
                return res.model_copy(
                    update={"processing": upload.processing or "full"}
                )
            return res

    # 1. Supported files_only succeeds and returns stored_files_only guidance.
    port = _ConfirmingIngestPort()
    local = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=port,  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    payload = _success_payload(
        local.call_tool(
            name="ingest",
            arguments={
                "text": "log",
                "filename": "log.txt",
                "processing": "files_only",
            },
        )
    )
    assert payload["processing"] == "files_only"
    assert payload["pipeline"]["status"] == "stored_files_only"
    assert port.calls[0]["upload"].processing == "files_only"  # type: ignore[union-attr]

    # 2. Unsupported files_only rejected before calling ingest().
    no_files_only = _ConfirmingIngestPort(levels=("sources", "full"))
    local_no_fo = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=no_files_only,  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    err = _error_payload(
        local_no_fo.call_tool(
            name="ingest",
            arguments={
                "text": "log",
                "filename": "log.txt",
                "processing": "files_only",
            },
        )
    )
    assert err["code"] == "storage_only_not_supported"
    assert err["status_code"] == 409
    assert not no_files_only.calls

    # 3. Legacy port without processing_levels() fails closed before any write.
    plain_port = _StubIngestPort()
    local_legacy = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=plain_port,  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    for level in ("files_only", "sources", "full"):
        err2 = _error_payload(
            local_legacy.call_tool(
                name="ingest",
                arguments={"text": "doc", "filename": "d.md", "processing": level},
            )
        )
        assert err2["code"] == "processing_levels_unsupported"
        assert err2["status_code"] == 404
    assert not plain_port.calls

    # 3b. Explicit processing=None is rejected by the non-nullable schema.
    err_null = _error_payload(
        local.call_tool(
            name="ingest",
            arguments={"text": "doc", "filename": "d.md", "processing": None},
        )
    )
    assert err_null["code"] == "invalid_arguments"

    # 3c. Ceiling port without full rejects full before writing.
    sources_ceiling = _ConfirmingIngestPort(levels=("files_only", "sources"))
    local_ceiling = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=sources_ceiling,  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    err_full = _error_payload(
        local_ceiling.call_tool(
            name="ingest",
            arguments={"text": "doc", "filename": "d.md", "processing": "full"},
        )
    )
    assert err_full["code"] == "processing_level_unavailable"
    assert err_full["status_code"] == 409
    assert not sources_ceiling.calls

    # 4. Unconfirmed response fails closed.
    unconfirmed = _ConfirmingIngestPort(confirm=False)
    local_unconfirmed = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=unconfirmed,  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    err3 = _error_payload(
        local_unconfirmed.call_tool(
            name="ingest",
            arguments={"text": "doc", "filename": "d.md", "processing": "sources"},
        )
    )
    assert err3["code"] == "processing_level_unconfirmed"

    # 5. Conflict exception maps to 409 processing_level_conflict.
    conflict_port = _ConfirmingIngestPort(
        fail=ProcessingLevelConflictError(
            existing_processing="sources", requested_processing="full", doc_id=_DOC
        )
    )
    local_conflict = OperationMcpServer(
        surface=_StubOperationSurface(),  # type: ignore[arg-type]
        ingest=conflict_port,  # type: ignore[arg-type]
        pipeline_readiness=_StubReadinessPort(),  # type: ignore[arg-type]
    )
    err4 = _error_payload(
        local_conflict.call_tool(
            name="ingest",
            arguments={"text": "doc", "filename": "d.md", "processing": "full"},
        )
    )
    assert err4["code"] == "processing_level_conflict"
    assert err4["status_code"] == 409
    assert err4["retryable"] is False


def test_mcp_error_mapping_preserves_d185_codes() -> None:
    from remember.errors import MemoryApiError
    from remember.mcp_tools import map_error

    for code, status in (
        ("processing_level_conflict", 409),
        ("processing_level_unavailable", 409),
        ("storage_only_not_supported", 409),
        ("processing_level_admission_mismatch", 409),
        ("storage_only_admission_required", 403),
        ("processing_levels_unsupported", 404),
        ("processing_level_unconfirmed", 200),
    ):
        mapped = map_error(MemoryApiError(status_code=status, detail="d", code=code))
        assert mapped.code == code
        assert mapped.status_code == status
        assert mapped.retryable is False
