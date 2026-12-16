"""The engine's in-process MCP surface (retrieval §7, D50, D136).

Every tool renders from the shared catalogue in `remember.mcp_tools`, the same
definitions `remember mcp` renders. The four assured operations are always
listed; the seven open-query tools when an `OpenQueryFacade` is composed; the
Layer 1 write tools (`ingest`, `pipeline_readiness`) when both their ports are
composed; `archive_document`/`unarchive_document` when an archive port is
composed; and `forget_document` when a forget port is composed (D159). The
engine does not run on the caller's machine, so `ingest` never offers the local
`path` body source here. The nineteen `examples.*` identities are never
top-level tools — they run only through `run_saved_query`.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Sequence
from datetime import datetime
import json
import logging
from typing import Any
from typing import cast
from typing import Literal
from uuid import UUID

from remember.errors import MemoryApiError
from remember.mcp_tools import ADJACENT_CHUNKS_TOOL_NAME
from remember.mcp_tools import ARCHIVE_TOOL_NAMES
from remember.mcp_tools import DOCUMENT_REFERENCES_TOOL_NAME
from remember.mcp_tools import error_result
from remember.mcp_tools import FORGET_DOCUMENT_TOOL_NAME
from remember.mcp_tools import handle_archive_tool
from remember.mcp_tools import handle_document_references_tool
from remember.mcp_tools import handle_forget_document_tool
from remember.mcp_tools import handle_identity_tool
from remember.mcp_tools import handle_memory_write_tool
from remember.mcp_tools import handle_search_documents_tool
from remember.mcp_tools import handle_section_history_tool
from remember.mcp_tools import handle_tag_tool
from remember.mcp_tools import IDENTITY_TOOL_NAMES
from remember.mcp_tools import INGEST_TOOL_NAME
from remember.mcp_tools import invalid_arguments
from remember.mcp_tools import layer_unavailable
from remember.mcp_tools import map_error
from remember.mcp_tools import MEMORY_WRITE_TOOL_NAMES
from remember.mcp_tools import OPEN_QUERY_TOOL_NAMES
from remember.mcp_tools import OPERATION_TOOL_NAMES
from remember.mcp_tools import PIPELINE_READINESS_TOOL_NAME
from remember.mcp_tools import render_tools_list
from remember.mcp_tools import SEARCH_DOCUMENTS_TOOL_NAME
from remember.mcp_tools import SECTION_HISTORY_TOOL_NAME
from remember.mcp_tools import TAG_TOOL_NAMES
from remember.mcp_tools import tool
from remember.mcp_tools import ToolArgumentError
from remember.mcp_tools import ToolError
from remember.mcp_tools import validate_arguments
from remember.models import DocumentTags
from remember.models import DocumentTagsUpdate
from remember.models import Forget
from remember.models import IngestProcessingLevels
from remember.models import ProcessingLevel
from remember.models import Tag
from remember.models import TagCreate
from remember.models import TagList
from remember.models import TagUpdate
from rememberstack.model import DocumentForgottenError
from rememberstack.model import ForgetNotCompleteError
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import ProcessingLevelAdmissionMismatchError
from rememberstack.model import ProcessingLevelConflictError
from rememberstack.model import ProcessingLevelUnavailableError
from rememberstack.model import StorageOnlyAdmissionRequiredError
from rememberstack.model import UnknownTagError
from rememberstack.model.client import DocumentArchive
from rememberstack.model.client import DocumentReferencesPage
from rememberstack.model.client import DocumentReferencesRequest
from rememberstack.model.client import DocumentSearchPage
from rememberstack.model.client import DocumentSearchRequest
from rememberstack.model.client import DocumentUnarchive
from rememberstack.model.client import PipelineReadinessReport
from rememberstack.model.client import ReadinessRequirements
from rememberstack.model.client import SectionHistoryPage
from rememberstack.model.client import SectionHistoryRequest
from rememberstack.model.documents import ChunkNotFoundError
from rememberstack.model.documents import DocumentNotFoundError
from rememberstack.model.documents import DocumentUpload
from rememberstack.model.documents import IngestedVersion
from rememberstack.model.processing_layers import LayerSelectionError
from rememberstack.model.processing_layers import LayerUnavailableError
from rememberstack.surfaces.http_api import DocumentArchivePort
from rememberstack.surfaces.http_api import DocumentForgetPort
from rememberstack.surfaces.http_api import DocumentReferencesPort
from rememberstack.surfaces.http_api import DocumentSearchPort
from rememberstack.surfaces.http_api import IngestPort
from rememberstack.surfaces.http_api import PipelineReadinessPort
from rememberstack.surfaces.http_api import SectionHistoryPort
from rememberstack.surfaces.http_api import TagPort
from rememberstack.surfaces.operation_surface import InvalidArgumentError
from rememberstack.surfaces.operation_surface import MissingArgumentError
from rememberstack.surfaces.operation_surface import OperationSurface
from rememberstack.surfaces.operation_surface import ProcessingLayersPort
from rememberstack.surfaces.operation_surface import UnknownOperationError
from rememberstack.surfaces.operation_surface import unserved_operation_names
from rememberstack.surfaces.query_sandbox.discovery import (
    query_space_description_payload,
)
from rememberstack.surfaces.query_sandbox.errors import SandboxRejection
from rememberstack.surfaces.query_sandbox.open_query import OpenQueryFacade

logger = logging.getLogger(__name__)


def _object_store_unavailable(*, error: ObjectStoreUnavailableError) -> MemoryApiError:
    """D165: log one Rule-4-safe ERROR record and map to the 503 API error shape."""
    logger.error(
        "object store call failed; answering 503",
        extra={
            "error_code": "object_store_unavailable",
            "exception_type": type(error).__name__,
            "cause_type": error.cause_type,
            "operation": error.operation,
            "provider_code": error.provider_code,
            "provider_status_code": error.provider_status_code,
        },
    )
    return MemoryApiError(
        status_code=503,
        detail="object store temporarily unavailable",
        code="object_store_unavailable",
        retryable=True,
    )


class _LocalMemoryWriteBackend:
    """Adapt in-process ingest and readiness ports to the shared tool backend."""

    def __init__(
        self,
        *,
        ingest: IngestPort,
        pipeline_readiness: PipelineReadinessPort,
        deployment_id: UUID,
        layers: ProcessingLayersPort | None = None,
    ) -> None:
        self._ingest = ingest
        self._pipeline_readiness = pipeline_readiness
        self._deployment_id = deployment_id
        self._layers = layers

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
        processing: ProcessingLevel | None = None,
    ) -> IngestedVersion:
        """Accept one body through the composed E0 ingest port."""
        if processing is not None:
            self._check_processing_supported(processing=processing)
        upload = DocumentUpload(
            filename=filename,
            mime=mime,
            content=content,
            title=title,
            version_key=version_key,
            effective_from=effective_from,
            effective_until=effective_until,
            tags=tags,
            allow_forgotten=allow_forgotten,
            processing=processing,
        )
        try:
            if source_kind is None or source_ref is None:
                return self._ingest.ingest(
                    deployment_id=self._deployment_id, upload=upload
                )
            return self._ingest.ingest_observed(
                deployment_id=self._deployment_id,
                source_kind=source_kind,
                source_ref=source_ref,
                upload=upload,
                versioning_mode=versioning_mode,
                source_modified_at=source_modified_at,
                source_version_ref=source_version_ref,
                sync_cycle_id=None,
            )
        except DocumentForgottenError as error:
            # the same 409 the HTTP route answers (D159 §3.6)
            raise _Forgotten(
                code="document_forgotten",
                detail=f"document_forgotten: forget_id {error.forget_id}",
            ) from error
        except ForgetNotCompleteError as error:
            raise _Forgotten(
                code="forget_not_complete",
                detail=f"forget_not_complete: forget_id {error.forget_id}",
            ) from error
        except (
            ProcessingLevelConflictError,
            ProcessingLevelUnavailableError,
            StorageOnlyAdmissionRequiredError,
            ProcessingLevelAdmissionMismatchError,
        ) as error:
            raise MemoryApiError(
                status_code=error.status_code,
                detail=str(error),
                code=error.code,
                retryable=False,
            ) from error
        except ObjectStoreUnavailableError as error:
            raise _object_store_unavailable(error=error) from error

    def _check_processing_supported(self, *, processing: ProcessingLevel) -> None:
        """Enforce in-process supported processing levels before writing bytes."""
        levels_fn = getattr(self._ingest, "processing_levels", None)
        if callable(levels_fn):
            supported = levels_fn()
            if isinstance(supported, IngestProcessingLevels):
                if processing not in supported.levels:
                    raise MemoryApiError(
                        status_code=409,
                        code=(
                            "storage_only_not_supported"
                            if processing == "files_only"
                            else "processing_level_unavailable"
                        ),
                        detail=(
                            f"Processing level {processing!r} is not supported by this"
                            f" deployment (supported: {', '.join(supported.levels)});"
                            " nothing was stored."
                        ),
                        retryable=False,
                    )
                return
        if processing == "full" and self._layers is not None:
            states = self._layers.states()
            if states.claims == "disabled" or states.facts == "disabled":
                raise MemoryApiError(
                    status_code=409,
                    code="processing_level_unavailable",
                    detail=(
                        "Processing level 'full' is not available on this"
                        " deployment because claims/facts layers are disabled;"
                        " nothing was stored."
                    ),
                    retryable=False,
                )

    def pipeline_readiness(
        self, *, version_ids: tuple[UUID, ...], require: ReadinessRequirements
    ) -> PipelineReadinessReport:
        """Inspect readiness through the composed pipeline-readiness port."""
        return self._pipeline_readiness.inspect(
            version_ids=version_ids, require=require
        )

    def max_ingest_body_bytes(self) -> int | None:
        """Local engine has no served body ceiling; do not invent one."""
        return None


class _LocalDocumentArchiveBackend:
    """Adapt the in-process archive port to the shared archive tools (D159)."""

    def __init__(self, *, archive: DocumentArchivePort, deployment_id: UUID) -> None:
        self._archive = archive
        self._deployment_id = deployment_id

    def archive_document(self, *, doc_id: UUID) -> DocumentArchive:
        """Archive through the composed port; absence surfaces as a 404 shape."""
        try:
            return self._archive.archive_document(
                deployment_id=self._deployment_id, doc_id=doc_id
            )
        except DocumentNotFoundError as error:
            raise _DocumentNotFound() from error
        except ObjectStoreUnavailableError as error:
            raise _object_store_unavailable(error=error) from error

    def unarchive_document(self, *, doc_id: UUID) -> DocumentUnarchive:
        """Unarchive through the composed port; absence surfaces as a 404 shape."""
        try:
            return self._archive.unarchive_document(
                deployment_id=self._deployment_id, doc_id=doc_id
            )
        except DocumentNotFoundError as error:
            raise _DocumentNotFound() from error
        except ObjectStoreUnavailableError as error:
            raise _object_store_unavailable(error=error) from error


class _LocalDocumentForgetBackend:
    """Adapt the in-process forget port to the shared forget tool (D159)."""

    def __init__(self, *, forget: DocumentForgetPort, deployment_id: UUID) -> None:
        self._forget = forget
        self._deployment_id = deployment_id

    def forget_document(self, *, doc_id: UUID) -> Forget:
        """Forget through the composed port; absence surfaces as a 404 shape."""
        try:
            forget, _created = self._forget.forget_document(
                deployment_id=self._deployment_id, doc_id=doc_id
            )
        except DocumentNotFoundError as error:
            raise _DocumentNotFound() from error
        return forget


class _LocalDocumentSearchBackend:
    """Adapt the in-process document search port to the shared tool (D134)."""

    def __init__(self, *, search: DocumentSearchPort, deployment_id: UUID) -> None:
        self._search = search
        self._deployment_id = deployment_id

    def search_documents(self, *, request: DocumentSearchRequest) -> DocumentSearchPage:
        """Search through the composed port; a bad cursor is a 400 shape."""
        try:
            return self._search.search_documents(
                deployment_id=self._deployment_id, request=request
            )
        except ValueError as error:
            raise _BadSearchRequest(str(error)) from error


class _LocalSectionHistoryBackend:
    """Adapt the in-process section history port to the shared tool (D140)."""

    def __init__(self, *, history: SectionHistoryPort, deployment_id: UUID) -> None:
        self._history = history
        self._deployment_id = deployment_id

    def section_history(self, *, request: SectionHistoryRequest) -> SectionHistoryPage:
        """Read through the composed port with the HTTP route's refusal shapes."""
        try:
            return self._history.section_history(
                deployment_id=self._deployment_id, request=request
            )
        except DocumentNotFoundError as error:
            raise _DocumentNotFound() from error
        except ValueError as error:
            raise _BadSearchRequest(str(error)) from error


class _LocalDocumentReferencesBackend:
    """Adapt the in-process references port to the shared tool (D140)."""

    def __init__(
        self, *, references: DocumentReferencesPort, deployment_id: UUID
    ) -> None:
        self._references = references
        self._deployment_id = deployment_id

    def document_references(
        self, *, request: DocumentReferencesRequest
    ) -> DocumentReferencesPage:
        """Read through the composed port with the HTTP route's refusal shapes."""
        try:
            return self._references.document_references(
                deployment_id=self._deployment_id, request=request
            )
        except DocumentNotFoundError as error:
            raise _DocumentNotFound() from error
        except ChunkNotFoundError as error:
            raise _ChunkNotFound() from error
        except ValueError as error:
            raise _BadSearchRequest(str(error)) from error


class _LocalTagBackend:
    """Adapt the in-process tag port to the shared tag tools (D156)."""

    def __init__(self, *, tags: TagPort) -> None:
        self._tags = tags

    def list_tags(self, *, query: str | None) -> TagList:
        """List through the composed port."""
        return self._tags.list_tags(query=query)

    def create_tag(self, *, request: TagCreate) -> Tag:
        """Register through the composed port."""
        return self._tags.create_tag(request=request)

    def update_tag(self, *, tag: str, request: TagUpdate) -> Tag:
        """Rename or re-describe through the composed port (name or id)."""
        return self._tags.update_tag(tag=tag, request=request)

    def delete_tag(self, *, tag: str) -> Tag:
        """Delete through the composed port (name or id)."""
        return self._tags.delete_tag(tag=tag)

    def update_document_tags(
        self, *, doc_id: UUID, request: DocumentTagsUpdate
    ) -> DocumentTags:
        """Change tags through the composed port; absence is a 404 shape."""
        try:
            return self._tags.update_document_tags(doc_id=doc_id, request=request)
        except DocumentNotFoundError as error:
            raise _DocumentNotFound() from error


class _ChunkNotFound(Exception):
    """The HTTP-shaped absence the shared tool maps to ``chunk_not_found``."""

    status_code = 404
    detail = "chunk_not_found"


class _BadSearchRequest(Exception):
    """The HTTP-shaped refusal of a malformed cursor."""

    status_code = 400

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class _DocumentNotFound(Exception):
    """The HTTP-shaped absence the shared tool maps to ``document_not_found``."""

    status_code = 404
    detail = "document_not_found"


class _Forgotten(Exception):
    """The HTTP-shaped 409 a forget record answers an ingest with (D159 §3.6)."""

    status_code = 409

    def __init__(self, *, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class OperationMcpServer:
    """Render assured operations, optional write tools, and open-query tools."""

    def __init__(
        self,
        *,
        surface: OperationSurface,
        open_query: OpenQueryFacade | None = None,
        ingest: IngestPort | None = None,
        pipeline_readiness: PipelineReadinessPort | None = None,
        archive: DocumentArchivePort | None = None,
        forget: DocumentForgetPort | None = None,
        document_search: DocumentSearchPort | None = None,
        section_history: SectionHistoryPort | None = None,
        document_references: DocumentReferencesPort | None = None,
        tags: TagPort | None = None,
        processing_layers: ProcessingLayersPort | None = None,
    ) -> None:
        """Bind the MCP server to the operation surface and optional ports.

        Fail closed when operation and open-query authorities are composed for
        different deployments — one MCP server is one trust domain (D50). Write
        tools require both ingest and pipeline_readiness; half-wiring either
        port alone is refused so tools/list never advertises a half-broken pair.
        Operation-only compositions omit the write tools (O2).
        the archive tools are advertised only when `archive` is composed,
        `forget_document` only when `forget` is, and
        `search_documents` only when `document_search` is, and
        `section_history` only when `section_history` is, and
        `document_references` only when `document_references` is, and the
        five tag tools only when `tags` is (D156).
        """
        if open_query is not None and open_query.deployment_id != surface.deployment_id:
            raise ValueError(
                "the operation surface and the open-query facade serve different"
                " deployments — one deployment is one trust domain (D50)"
            )
        if (ingest is None) != (pipeline_readiness is None):
            raise ValueError(
                "ingest and pipeline_readiness must both be composed or both"
                " omitted — half-wired write tools are not allowed"
            )
        self._surface = surface
        self._layers = processing_layers
        self._open_query = open_query
        self._write_backend: _LocalMemoryWriteBackend | None = None
        if ingest is not None and pipeline_readiness is not None:
            self._write_backend = _LocalMemoryWriteBackend(
                ingest=ingest,
                pipeline_readiness=pipeline_readiness,
                deployment_id=surface.deployment_id,
                layers=processing_layers,
            )
        self._archive_backend: _LocalDocumentArchiveBackend | None = (
            None
            if archive is None
            else _LocalDocumentArchiveBackend(
                archive=archive, deployment_id=surface.deployment_id
            )
        )
        self._forget_backend: _LocalDocumentForgetBackend | None = (
            None
            if forget is None
            else _LocalDocumentForgetBackend(
                forget=forget, deployment_id=surface.deployment_id
            )
        )
        self._search_backend: _LocalDocumentSearchBackend | None = (
            None
            if document_search is None
            else _LocalDocumentSearchBackend(
                search=document_search, deployment_id=surface.deployment_id
            )
        )
        self._history_backend: _LocalSectionHistoryBackend | None = (
            None
            if section_history is None
            else _LocalSectionHistoryBackend(
                history=section_history, deployment_id=surface.deployment_id
            )
        )

        self._references_backend: _LocalDocumentReferencesBackend | None = (
            None
            if document_references is None
            else _LocalDocumentReferencesBackend(
                references=document_references, deployment_id=surface.deployment_id
            )
        )
        self._tag_backend: _LocalTagBackend | None = (
            None if tags is None else _LocalTagBackend(tags=tags)
        )

    def list_tools(self) -> dict[str, object]:
        """List the composed catalogue tools, in catalogue order.

        `search_documents` follows the archive tools when a search port is
        composed.

        Write tools lead when both ports are composed, then the archive tools
        when archive is composed, the four assured operations, `adjacent_chunks`,
        and the seven §3.1 tools when open query is composed. `examples.*` never
        appear as top-level tools.
        """
        names: list[str] = []
        if self._write_backend is not None:
            names.extend((INGEST_TOOL_NAME, PIPELINE_READINESS_TOOL_NAME))
        if self._archive_backend is not None:
            names.extend(ARCHIVE_TOOL_NAMES)
        if self._forget_backend is not None:
            names.append(FORGET_DOCUMENT_TOOL_NAME)
        if self._search_backend is not None:
            names.append(SEARCH_DOCUMENTS_TOOL_NAME)
        if self._history_backend is not None:
            names.append(SECTION_HISTORY_TOOL_NAME)
        if self._references_backend is not None:
            names.append(DOCUMENT_REFERENCES_TOOL_NAME)
        if self._tag_backend is not None:
            names.extend(TAG_TOOL_NAMES)
        # D143 §7.4: operations whose layer the deployment does not serve
        # (facts_context, resolve_entity without facts) are not listed.
        unserved = unserved_operation_names(layers=self._layers)
        names.extend(name for name in OPERATION_TOOL_NAMES if name not in unserved)
        names.append(ADJACENT_CHUNKS_TOOL_NAME)
        if self._open_query is not None:
            names.extend(OPEN_QUERY_TOOL_NAMES)
        return {
            "tools": render_tools_list(
                [tool(name) for name in names],
                project=False,
                path_ingest=False,
                read_only=False,
            )
        }

    def call_tool(
        self, *, name: str, arguments: dict[str, object]
    ) -> dict[str, object]:
        """Run a write, assured-operation, or open-query tool.

        Operation answers use their declared contract as JSON text. Open-query
        answers are QueryResult/v1 or discovery payloads. Every failure is the
        catalogue's one structured error envelope.
        """
        if name in ARCHIVE_TOOL_NAMES:
            return handle_archive_tool(
                name=name, arguments=arguments, backend=self._archive_backend
            )
        if name == FORGET_DOCUMENT_TOOL_NAME:
            return handle_forget_document_tool(
                arguments=arguments, backend=self._forget_backend
            )
        if name == SEARCH_DOCUMENTS_TOOL_NAME:
            return handle_search_documents_tool(
                arguments=arguments, backend=self._search_backend
            )
        if name == SECTION_HISTORY_TOOL_NAME:
            return handle_section_history_tool(
                arguments=arguments, backend=self._history_backend
            )
        if name == DOCUMENT_REFERENCES_TOOL_NAME:
            return handle_document_references_tool(
                arguments=arguments, backend=self._references_backend
            )
        if name in TAG_TOOL_NAMES:
            return handle_tag_tool(
                name=name, arguments=arguments, backend=self._tag_backend
            )
        if name in IDENTITY_TOOL_NAMES:
            # D166 §10.1: the identity tools are served by `remember mcp`
            # over the HTTP API; this in-process server does not compose them.
            return handle_identity_tool(name=name, arguments=arguments, backend=None)
        if name in MEMORY_WRITE_TOOL_NAMES:
            return handle_memory_write_tool(
                name=name,
                arguments=arguments,
                backend=self._write_backend,
                path_ingest=False,
            )
        if name in OPEN_QUERY_TOOL_NAMES:
            if self._open_query is None:
                return error_result(
                    ToolError(
                        code="tool_not_composed",
                        detail=f"open-query tool {name!r} is not composed here.",
                        status_code=None,
                        retryable=False,
                        agent_action="Use a tool from tools/list.",
                    )
                )
            try:
                payload = _run_open_query(
                    facade=self._open_query, name=name, arguments=arguments
                )
            except (SandboxRejection, ValueError) as error:
                return error_result(map_error(error))
            except Exception:  # noqa: BLE001 — the MCP wire boundary
                return _internal_error(name=name)
            return {
                "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
                "isError": False,
            }
        if name == ADJACENT_CHUNKS_TOOL_NAME:
            try:
                args = validate_arguments(name, arguments)
                chunk_id = cast(UUID, args["chunk_id"])
                window = cast(int, args["window"])
                envelope = self._surface.adjacent_chunks(
                    chunk_id=chunk_id, window=window
                )
            except ToolArgumentError as error:
                return error_result(error.error)
            except Exception:  # noqa: BLE001 — the MCP wire boundary
                return _internal_error(name=name)
            return {
                "content": [{"type": "text", "text": envelope.model_dump_json()}],
                "isError": False,
            }
        try:
            result = self._surface.run(name=name, arguments=arguments)
        except UnknownOperationError as error:
            return error_result(
                ToolError(
                    code="unknown_tool",
                    detail=str(error),
                    status_code=None,
                    retryable=False,
                    agent_action="Call tools/list and use one of the listed tools.",
                )
            )
        except (MissingArgumentError, InvalidArgumentError) as error:
            return error_result(invalid_arguments(detail=str(error)))
        except UnknownTagError as error:
            # D156: the 422 unknown_tag the HTTP route answers, before retrieval.
            return error_result(
                map_error(
                    MemoryApiError(
                        status_code=error.status_code,
                        detail=str(error),
                        code=error.code,
                    )
                )
            )
        except LayerSelectionError as error:
            # D143 §7.2: the 422 the HTTP route answers, as engine-mode maps it.
            return error_result(
                map_error(
                    MemoryApiError(
                        status_code=422, detail=str(error), code="invalid_parameter"
                    )
                )
            )
        except (  # error-contract: expected layer unavailable result
            LayerUnavailableError
        ) as error:
            return error_result(
                layer_unavailable(layer=error.layer.value, detail=str(error))
            )
        except Exception:  # noqa: BLE001 — the MCP wire boundary
            return _internal_error(name=name)
        return {
            "content": [{"type": "text", "text": result.model_dump_json()}],
            "isError": False,
        }


def _internal_error(*, name: str) -> dict[str, object]:
    """Log an unexpected failure with its traceback; tell the agent nothing internal.

    Called from inside an ``except`` block, so ``logger.exception`` records
    the active exception.
    """
    logger.exception(
        "MCP tool %s failed unexpectedly", name, extra={"error_code": "mcp_tool_failed"}
    )
    return error_result(
        ToolError(
            code="internal_error",
            detail="Unexpected internal failure; the server logged the details.",
            status_code=None,
            retryable=False,
            agent_action=(
                "Do not busy-retry; report the failure to an operator or as a"
                " product defect."
            ),
        )
    )


def _run_open_query(
    *, facade: OpenQueryFacade, name: str, arguments: Mapping[str, object]
) -> object:
    """Validate one open-query call against the catalogue and run it.

    Returns a JSON-serializable payload (a QueryResult dump or description
    dicts). Raises SandboxRejection or ValueError for typed failures.
    """
    args = validate_arguments(name, arguments)
    parameters = cast("Sequence[object]", args.get("parameters", ()))
    max_rows = cast("int | None", args.get("max_rows"))
    version = cast("int | None", args.get("version"))
    namespace = cast("str | None", args.get("namespace"))
    if name == "query_sql":
        return _query_result_payload(
            facade.query_sql(
                sql=cast(str, args["sql"]), parameters=parameters, max_rows=max_rows
            )
        )
    if name == "explain_sql":
        return _query_result_payload(
            facade.explain_sql(sql=cast(str, args["sql"]), parameters=parameters)
        )
    if name == "describe_query_space":
        description = facade.describe_query_space(
            pattern=cast("str | None", args["pattern"]),
            include_examples=cast(bool, args["include_examples"]),
        )
        return query_space_description_payload(description)
    if name == "search_query_space":
        hits = facade.search_query_space(
            query=cast(str, args["query"]), k=cast(int, args["k"])
        )
        return [
            {
                "kind": hit.kind,
                "name": hit.name,
                "score": hit.score,
                "purpose": hit.purpose,
                "tags": list(hit.tags),
            }
            for hit in hits
        ]
    if name == "list_saved_queries":
        rows = facade.list_saved_queries(
            namespace=namespace, status=cast("str | None", args["status"])
        )
        return [
            {
                "query_id": str(row.query_id),
                "namespace": row.namespace,
                "name": row.name,
                "version": row.version,
                "status": row.status,
                "description": row.description,
                "origin": row.origin,
                "assurance": row.assurance,
                "query_hash": row.query_hash,
                "validated_surface_manifest_hash": row.validated_surface_manifest_hash,
            }
            for row in rows
        ]
    if name == "describe_saved_query":
        detail = facade.describe_saved_query(
            namespace=cast(str, namespace),
            name=cast(str, args["name"]),
            version=version,
        )
        return {
            "query_id": str(detail.query_id),
            "namespace": detail.namespace,
            "name": detail.name,
            "version": detail.version,
            "status": detail.status,
            "description": detail.description,
            "origin": detail.origin,
            "assurance": detail.assurance,
            "sql": detail.sql,
            "query_hash": detail.query_hash,
            "parameter_schema": detail.parameter_schema,
            "declared_result_schema": detail.declared_result_schema,
            "declared_interpretation": detail.declared_interpretation,
            "query_space_major": detail.query_space_major,
            "default_limits": detail.default_limits,
            "validated_surface_manifest_hash": detail.validated_surface_manifest_hash,
            "validation_report": detail.validation_report,
            "author_principal": detail.author_principal,
            "approver_principal": detail.approver_principal,
        }
    if name == "run_saved_query":
        return _query_result_payload(
            facade.run_saved_query(
                namespace=cast(str, namespace),
                name=cast(str, args["name"]),
                version=version,
                parameters=parameters,
                max_rows=max_rows,
            )
        )
    raise ValueError(f"unknown open-query tool {name!r}")


def _query_result_payload(result: Any) -> dict[str, Any]:
    """Serialize a QueryResult for MCP text content."""
    return cast("dict[str, Any]", result.model_dump(mode="json"))
