"""The remember memory clients (D62/D65/D136).

- :class:`MemoryClient`: the typed synchronous client for one engine's HTTP API.
- :class:`Client`: the same, plus file-path ingest and ``client.account``.

Both resolve their connection with :func:`remember.connection.resolve_connection`
— explicit arguments, then ``REMEMBER_*`` environment variables, then the
stored credential file — exactly as the CLI does.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import contextmanager
from datetime import datetime
from http.cookiejar import CookieJar
from http.cookiejar import DefaultCookiePolicy
import json
import os
from pathlib import Path
import time
from typing import cast
from typing import Final
from typing import Literal
from typing import Self
from typing import TypeVar
from urllib.parse import quote
from uuid import UUID
from uuid import uuid4

import httpx
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError

from remember import account_types as AccountTypes
from remember._timestamps import normalize_utc
from remember._timestamps import optional_utc
from remember.connection import Connection
from remember.connection import EngineRoute
from remember.connection import resolve_connection
from remember.errors import _PipelineReadinessTimeout
from remember.errors import AccountApiUnavailable
from remember.errors import AgentPermissionDisabled
from remember.errors import IdentityRefused
from remember.errors import LayerUnavailable
from remember.errors import MemoryApiError
from remember.errors import PipelineDeadLettered
from remember.errors import RateLimited
from remember.errors import redact_diagnostic
from remember.errors import UnknownTag
from remember.http_routes import is_read_route
from remember.issuer import fetch_issuer_metadata
from remember.issuer import IssuerError
from remember.issuer import same_origin
from remember.issuer import send_same_origin
from remember.large_upload import BytesSource
from remember.large_upload import FileSource
from remember.large_upload import MAX_SINGLE_REQUEST_BYTES
from remember.large_upload import upload_large_file
from remember.mcp_tools import OPEN_QUERY_TOOL_NAMES
from remember.mcp_tools import validate_arguments
from remember.mcp_tools import validate_saved_query_identifier
from remember.mime import infer_upload_mime
from remember.models import ADJACENT_CHUNKS_MAX_WINDOW
from remember.models import ADJACENT_CHUNKS_MIN_WINDOW
from remember.models import ConnectorCreate
from remember.models import ConnectorDescriptor
from remember.models import ContextBundleV2
from remember.models import DeploymentBuildInfo
from remember.models import DOCUMENT_REFERENCES_DEFAULT_LIMIT
from remember.models import DOCUMENT_SEARCH_DEFAULT_K
from remember.models import DOCUMENT_SEARCH_DEFAULT_LIMIT
from remember.models import DocumentArchive
from remember.models import DocumentPage
from remember.models import DocumentReferencesPage
from remember.models import DocumentReferencesRequest
from remember.models import DocumentSearchFilters
from remember.models import DocumentSearchPage
from remember.models import DocumentSearchRequest
from remember.models import DocumentStatusFilter
from remember.models import DocumentTags
from remember.models import DocumentTagsUpdate
from remember.models import DocumentUnarchive
from remember.models import EffectivePeriodInput
from remember.models import EffectivePeriodsRequest
from remember.models import EffectivePeriodsSet
from remember.models import EffectiveTimeCleared
from remember.models import Envelope
from remember.models import Forget
from remember.models import ForgetList
from remember.models import HistoryReadTime
from remember.models import IdentityMergePage
from remember.models import IdentityPairDecision
from remember.models import IdentityPairDecisionKind
from remember.models import IdentityPairDecisionRequest
from remember.models import IdentityUnmerge
from remember.models import IngestedVersion
from remember.models import IngestProcessingLevels
from remember.models import PipelineReadinessReport
from remember.models import ProcessingLayerStates
from remember.models import ProcessingLevel
from remember.models import ProjectCreateResult
from remember.models import ProjectProvisionResult
from remember.models import QueryResultDict
from remember.models import ReadinessRequirements
from remember.models import ReadTime
from remember.models import ReferenceGenerations
from remember.models import ReferenceInput
from remember.models import ReferenceKind
from remember.models import ReferencesSet
from remember.models import SearchRequest
from remember.models import SECTION_HISTORY_DEFAULT_LIMIT
from remember.models import SectionHistoryPage
from remember.models import SectionHistoryRequest
from remember.models import Tag
from remember.models import TagCreate
from remember.models import TagList
from remember.models import TagUpdate
from remember.models import ToolDescriptor
from remember.query_sandbox.result import QueryResult

_ModelT = TypeVar("_ModelT", bound=BaseModel)

#: D156 refusals that keep their code: a duplicate name and a tag limit.
_TAG_ERROR_CODES: Final = frozenset({"conflict", "tag_limit_exceeded"})
_FORGET_ERROR_CODES: Final = frozenset({"document_forgotten", "forget_not_complete"})
#: D185 per-file processing refusals that keep their structured code.
_PROCESSING_ERROR_CODES: Final = frozenset(
    {
        "processing_level_conflict",
        "processing_level_unavailable",
        "storage_only_not_supported",
        "storage_only_admission_required",
        "processing_level_admission_mismatch",
    }
)
#: The large-file upload's refusals (D183) that keep their code: structured
#: ``{"code", "message"}`` details, and plain string details.
_UPLOAD_ERROR_CODES: Final = frozenset({"upload_too_large", "upload_parts_refused"})
_UPLOAD_DETAIL_CODES: Final = frozenset(
    {"upload_not_found", "upload_refused", "object_store_unavailable"}
)
#: D166 identity refusals; each keeps its code (``already_merged`` its merges).
_IDENTITY_ERROR_CODES: Final = frozenset(
    {
        "unknown_merge",
        "is_reversal",
        "absorbed_not_merged_into_survivor",
        "survivor_unrooted",
        "reversed_concurrently",
        "unknown_decision",
        "same_entity",
        "unknown_entity",
        "retired_entity",
        "unrooted_entity",
        "already_merged",
        "merge_failed",
    }
)
_READINESS_RETRYABLE_STATUSES: Final = frozenset({502, 503, 504, 524})

_QUERY_ERROR_HTTP_STATUS: Final[dict[str, int]] = {
    "saved_query_not_found": 404,
    "saved_query_disabled": 409,
    "saved_query_revalidation_pending": 409,
    "saved_query_incompatible": 409,
    "quota_exceeded": 409,
    "concurrency_exceeded": 409,
    "schema_version_mismatch": 409,
    "pg_unavailable": 503,
    "p1_unavailable": 503,
    "graph_unavailable": 503,
    "corpus_body_unavailable": 503,
    "generation_unavailable": 503,
    "statement_timeout": 500,
    "lock_timeout": 500,
    "cancelled": 500,
    "resource_limit": 500,
    "execution_error": 500,
    "confirmation_failed": 500,
    "parse_error": 422,
    "multiple_statements": 422,
    "statement_not_allowed": 422,
    "relation_not_allowed": 422,
    "function_not_allowed": 422,
    "function_placement_not_allowed": 422,
    "operator_not_allowed": 422,
    "invalid_parameter": 422,
    "unbounded_recursion": 422,
}


class _DiscoveryHit(BaseModel):
    """Exact wire contract for one query-space search result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["view", "function", "core_operation", "example"]
    name: str = Field(min_length=1)
    score: float
    purpose: str
    tags: tuple[str, ...]


class _SavedQuerySummary(BaseModel):
    """Exact wire contract for one saved-query discovery row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query_id: UUID
    namespace: str = Field(min_length=1)
    name: str = Field(min_length=1)
    version: int = Field(ge=1)
    status: str = Field(min_length=1)
    description: str | None
    origin: str = Field(min_length=1)
    assurance: str | None
    query_hash: str = Field(min_length=1)
    validated_surface_manifest_hash: str = Field(min_length=1)


class _ReadinessDeadlineExpired(Exception):
    """The readiness budget ran out before another HTTP request could start."""


class MemoryClient:
    """Typed synchronous client for query, ingest, and connector management."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        project: str | None = None,
        timeout: float = 300.0,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Resolve the connection, or wrap an injected ``httpx.Client`` as is.

        ``api_key``, ``base_url`` and ``project`` take precedence over
        ``REMEMBER_API_KEY``, ``REMEMBER_API_URL`` and ``REMEMBER_PROJECT``,
        which take precedence over the stored credential file. Construction
        makes no network call; a signed key's deployment is resolved on first
        use. ``transport`` replaces the network (tests, proxies).

        An injected ``client`` is used unchanged — its base URL and headers are
        the caller's — and cannot be combined with the other settings.
        """
        if client is not None:
            if any(
                value is not None for value in (api_key, base_url, project, transport)
            ):
                raise ValueError(
                    "an injected client cannot be combined with client settings"
                )
            self._owned = False
            self._http = client
            # Part uploads never go through a caller's client (D183).
            self._transport: httpx.BaseTransport | None = None
            self._connection: Connection | None = None
            self._route: EngineRoute | None = None
            return
        self._owned = True
        self._transport = transport
        self._http = httpx.Client(
            timeout=timeout, transport=transport, follow_redirects=False
        )
        self._connection = resolve_connection(
            api_key=api_key, api_url=base_url, project=project
        )
        self._route = EngineRoute(connection=self._connection, http=self._http)

    def __enter__(self) -> "MemoryClient":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        """Close only a transport the SDK created itself."""
        if self._owned:
            self._http.close()

    def list_operations(self) -> tuple[ToolDescriptor, ...]:
        """Return the deployment's four assured-operation descriptors."""
        payload = self._json("GET", "/operations")
        if not isinstance(payload, list):
            raise MemoryApiError(
                status_code=200, detail="GET /operations did not return a list"
            )
        return tuple(
            _validated(ToolDescriptor, item, endpoint="GET /operations")
            for item in payload
        )

    def run_operation(
        self,
        *,
        name: str,
        arguments: Mapping[str, object] | None = None,
        layers: Sequence[str] | None = None,
    ) -> Envelope | ContextBundleV2:
        """Run one assured operation and validate its exact wire contract.

        ``layers`` (D143) narrows the processing layers the operation may read:
        any of ``sources``, ``claims``, ``facts``; default every layer the
        deployment serves.
        """
        path = f"/operations/{quote(name, safe='')}"
        endpoint = f"POST {path}"
        payload = self._json(
            "POST", path, params=_layer_params(layers), json_body=dict(arguments or {})
        )
        if isinstance(payload, dict) and payload.get("contract") == "ContextBundle/v2":
            return _validated(ContextBundleV2, payload, endpoint=endpoint)
        return _validated(Envelope, payload, endpoint=endpoint)

    def query_sql(
        self,
        *,
        sql: str,
        parameters: list[object] | tuple[object, ...] = (),
        max_rows: int | None = None,
        layers: Sequence[str] | None = None,
    ) -> dict[str, object]:
        """Run one sandboxed SQL statement; returns QueryResult/v1 as a dict.

        ``layers`` (D143) limits which processing layers' views it may read.
        """
        body: dict[str, object] = {"sql": sql, "parameters": list(parameters)}
        if max_rows is not None:
            body["max_rows"] = max_rows
        return _validated_dict(
            QueryResult,
            self._json(
                "POST", "/query/sql", params=_layer_params(layers), json_body=body
            ),
            endpoint="POST /query/sql",
        )

    def open_query(
        self,
        sql: str,
        *,
        parameters: Sequence[object] = (),
        max_rows: int | None = None,
    ) -> QueryResultDict:
        """Run one sandboxed SQL statement; returns QueryResultDict with .rows attribute."""
        res = self.query_sql(sql=sql, parameters=list(parameters), max_rows=max_rows)
        return QueryResultDict(res)

    def explain_query(
        self, sql: str, *, parameters: Sequence[object] = ()
    ) -> QueryResultDict:
        """EXPLAIN one SQL statement without executing it."""
        res = self.explain_sql(sql=sql, parameters=list(parameters))
        return QueryResultDict(res)

    def facts_context(
        self,
        query: str,
        *,
        k: int | None = None,
        candidate_k: int | None = None,
        time: Mapping[str, object] | None = None,
        hops: int | None = None,
        predicate: str | None = None,
        entity_ids: Sequence[str | UUID] | None = None,
        documents: DocumentSearchFilters | Mapping[str, object] | None = None,
    ) -> Envelope:
        """Run the assured facts_context operation.

        ``documents`` (D134/D156), e.g. ``{"tags": {"all": ["project:x"]}}``,
        keeps facts supported by matching documents; contradicting evidence
        and competing facts from other documents stay in the answer, marked
        ``in_documents_filter=False``. An unregistered tag raises
        ``UnknownTag``.
        """
        args: dict[str, object] = {"query": query}
        if k is not None:
            args["k"] = k
        if candidate_k is not None:
            args["candidate_k"] = candidate_k
        if time is not None:
            args["time"] = dict(time)
        if hops is not None:
            args["hops"] = hops
        if predicate is not None:
            args["predicate"] = predicate
        if entity_ids is not None:
            args["entity_ids"] = [str(e) for e in entity_ids]
        if documents is not None:
            args["documents"] = _documents_argument(documents)
        res = self.run_operation(name="facts_context", arguments=args)
        assert isinstance(res, Envelope)
        return res

    def combined_context(
        self,
        query: str,
        *,
        k: int | None = None,
        candidate_k: int | None = None,
        time: Mapping[str, object] | None = None,
        layers: Sequence[str] | None = None,
        documents: DocumentSearchFilters | Mapping[str, object] | None = None,
    ) -> ContextBundleV2:
        """Run the assured combined_context operation.

        ``layers`` (D143) narrows the layers it reads; a side with none of its
        layers admitted comes back empty with a ``boundary`` negative.
        ``documents`` (D134/D156) reaches both sides unchanged.
        """
        args: dict[str, object] = {"query": query}
        if k is not None:
            args["k"] = k
        if candidate_k is not None:
            args["candidate_k"] = candidate_k
        if time is not None:
            args["time"] = dict(time)
        if documents is not None:
            args["documents"] = _documents_argument(documents)
        res = self.run_operation(name="combined_context", arguments=args, layers=layers)
        assert isinstance(res, ContextBundleV2)
        return res

    def claims_and_sources_context(
        self,
        query: str,
        *,
        k: int | None = None,
        candidate_k: int | None = None,
        time: Mapping[str, object] | None = None,
        layers: Sequence[str] | None = None,
        documents: DocumentSearchFilters | Mapping[str, object] | None = None,
    ) -> Envelope:
        """Run the assured claims_and_sources_context operation.

        ``time`` (D140) reads the text in force for the scope (default
        current), e.g. ``{"mode": "at", "at": "2026-02-01T00:00:00Z"}``.
        ``layers`` (D143) narrows the channels: ``["sources"]`` answers from
        source passages only. ``documents`` (D134/D156) returns only what
        matching documents say.
        """
        args: dict[str, object] = {"query": query}
        if k is not None:
            args["k"] = k
        if candidate_k is not None:
            args["candidate_k"] = candidate_k
        if time is not None:
            args["time"] = dict(time)
        if documents is not None:
            args["documents"] = _documents_argument(documents)
        res = self.run_operation(
            name="claims_and_sources_context", arguments=args, layers=layers
        )
        assert isinstance(res, Envelope)
        return res

    def resolve_entity(self, name: str) -> Envelope:
        """Run the assured resolve_entity operation."""
        res = self.run_operation(name="resolve_entity", arguments={"name": name})
        assert isinstance(res, Envelope)
        return res

    def explain_sql(
        self,
        *,
        sql: str,
        parameters: list[object] | tuple[object, ...] = (),
        layers: Sequence[str] | None = None,
    ) -> dict[str, object]:
        """EXPLAIN one SQL statement without executing it."""
        return _validated_dict(
            QueryResult,
            self._json(
                "POST",
                "/query/sql/explain",
                params=_layer_params(layers),
                json_body={"sql": sql, "parameters": list(parameters)},
            ),
            endpoint="POST /query/sql/explain",
        )

    def describe_query_space(
        self, *, pattern: str | None = None, include_examples: bool = False
    ) -> dict[str, object]:
        """Manifest-backed schema discovery."""
        params: dict[str, str | int] = {
            "include_examples": "true" if include_examples else "false"
        }
        if pattern is not None:
            params["pattern"] = pattern
        payload = self._json("GET", "/query/space", params=params)
        if not isinstance(payload, dict):
            raise MemoryApiError(
                status_code=200, detail="GET /query/space did not return an object"
            )
        return payload

    def search_query_space(self, *, query: str, k: int = 10) -> list[dict[str, object]]:
        """Search checked-in manifest text only."""
        return _validated_list(
            _DiscoveryHit,
            self._json("GET", "/query/space/search", params={"query": query, "k": k}),
            endpoint="GET /query/space/search",
        )

    def list_saved_queries(
        self, *, namespace: str | None = None, status: str | None = None
    ) -> list[dict[str, object]]:
        """List saved-query registry metadata."""
        params: dict[str, str | int] = {}
        if namespace is not None:
            params["namespace"] = namespace
        if status is not None:
            params["status"] = status
        return _validated_list(
            _SavedQuerySummary,
            self._json("GET", "/query/saved", params=params if params else None),
            endpoint="GET /query/saved",
        )

    def describe_saved_query(
        self, *, namespace: str, name: str, version: int | None = None
    ) -> dict[str, object]:
        """Describe one saved-query version."""
        namespace_path = _saved_query_path_segment(value=namespace, field="namespace")
        name_path = _saved_query_path_segment(value=name, field="name")
        params: dict[str, str | int] = {}
        if version is not None:
            params["version"] = version
        payload = self._json(
            "GET",
            f"/query/saved/{namespace_path}/{name_path}",
            params=params if params else None,
        )
        if not isinstance(payload, dict):
            raise MemoryApiError(
                status_code=200,
                detail=f"GET /query/saved/{namespace}/{name} did not return an object",
            )
        return payload

    def run_saved_query(
        self,
        *,
        namespace: str,
        name: str,
        parameters: list[object] | tuple[object, ...] = (),
        version: int | None = None,
        max_rows: int | None = None,
        layers: Sequence[str] | None = None,
    ) -> dict[str, object]:
        """Execute one active saved query; returns QueryResult/v1 as a dict."""
        namespace_path = _saved_query_path_segment(value=namespace, field="namespace")
        name_path = _saved_query_path_segment(value=name, field="name")
        body: dict[str, object] = {"parameters": list(parameters)}
        if version is not None:
            body["version"] = version
        if max_rows is not None:
            body["max_rows"] = max_rows
        path = f"/query/saved/{namespace_path}/{name_path}/run"
        endpoint = f"POST {path}"
        return _validated_dict(
            QueryResult,
            self._json("POST", path, params=_layer_params(layers), json_body=body),
            endpoint=endpoint,
        )

    def call_open_query(
        self,
        *,
        name: str,
        arguments: Mapping[str, object],
        layers: Sequence[str] | None = None,
    ) -> object:
        """Dispatch one open-query infrastructure tool name through the HTTP API.

        Used by remote MCP so local and remote tools/list/call stay aligned
        without duplicating route knowledge in the transport loop. Arguments
        are validated strictly (same rules as local MCP) before the HTTP call.
        ``layers`` (D143) narrows the layers an executing tool may read.
        """
        if name not in OPEN_QUERY_TOOL_NAMES:
            raise ValueError(f"unknown open-query tool {name!r}")
        args = validate_arguments(name, arguments)
        if name == "query_sql":
            return self.query_sql(
                sql=str(args["sql"]),
                parameters=list(_sdk_param_list(args.get("parameters"))),
                max_rows=_optional_sdk_int(args.get("max_rows")),
                layers=layers,
            )
        if name == "explain_sql":
            return self.explain_sql(
                sql=str(args["sql"]),
                parameters=list(_sdk_param_list(args.get("parameters"))),
                layers=layers,
            )
        if name == "describe_query_space":
            return self.describe_query_space(
                pattern=(
                    str(args["pattern"]) if args.get("pattern") is not None else None
                ),
                include_examples=bool(args.get("include_examples", False)),
            )
        if name == "search_query_space":
            k_value = _optional_sdk_int(args.get("k"))
            return self.search_query_space(
                query=str(args["query"]), k=10 if k_value is None else k_value
            )
        if name == "list_saved_queries":
            return self.list_saved_queries(
                namespace=(
                    str(args["namespace"])
                    if args.get("namespace") is not None
                    else None
                ),
                status=(
                    str(args["status"]) if args.get("status") is not None else None
                ),
            )
        if name == "describe_saved_query":
            return self.describe_saved_query(
                namespace=str(args["namespace"]),
                name=str(args["name"]),
                version=_optional_sdk_int(args.get("version")),
            )
        if name == "run_saved_query":
            return self.run_saved_query(
                namespace=str(args["namespace"]),
                name=str(args["name"]),
                version=_optional_sdk_int(args.get("version")),
                parameters=list(_sdk_param_list(args.get("parameters"))),
                max_rows=_optional_sdk_int(args.get("max_rows")),
                layers=layers,
            )
        raise ValueError(f"unknown open-query tool {name!r}")

    def resolve(
        self, *, name: str, context_entity_ids: tuple[UUID, ...] = ()
    ) -> Envelope:
        """Resolve a name, optionally using bounded focal-entity context."""
        params: list[tuple[str, str]] = [("name", name)]
        params.extend(
            ("context_entity_ids", str(value)) for value in context_entity_ids
        )
        return _validated(
            Envelope,
            self._json("GET", "/resolve", params=tuple(params)),
            endpoint="GET /resolve",
        )

    def lookup_relations(
        self,
        *,
        subject_entity_id: UUID | None = None,
        predicate: str | None = None,
        object_entity_id: UUID | None = None,
        valid_at: datetime | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Envelope:
        """Page current or valid-time relations matching an optional pattern.

        Browse list (D154): ``limit`` / ``cursor`` in, ``next_cursor`` out.
        """
        params: dict[str, str | int] = {"limit": limit}
        if subject_entity_id is not None:
            params["subject_entity_id"] = str(subject_entity_id)
        if predicate is not None:
            params["predicate"] = predicate
        if object_entity_id is not None:
            params["object_entity_id"] = str(object_entity_id)
        if valid_at is not None:
            params["valid_at"] = normalize_utc(valid_at, field="valid_at").isoformat()
        if cursor is not None:
            params["cursor"] = cursor
        return _validated(
            Envelope,
            self._json("GET", "/lookup/relations", params=params),
            endpoint="GET /lookup/relations",
        )

    def transcript_relation(self, *, relation_id: UUID) -> Envelope:
        """Read the bounded decision transcript for one relation."""
        return _validated(
            Envelope,
            self._json("GET", f"/transcript/relation/{relation_id}"),
            endpoint=f"GET /transcript/relation/{relation_id}",
        )

    def lookup_observations(
        self,
        *,
        entity_id: UUID,
        property_query: str | None = None,
        k: int = 10,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Envelope:
        """Read live observations for one entity (D154).

        Without ``property_query`` this is a browse list (``limit`` /
        ``cursor`` → ``next_cursor``). With ``property_query`` it is ranked
        top-``k`` and must not take a cursor.
        """
        if property_query is not None and cursor is not None:
            raise ValueError(
                "cursor pages filter-only observation lookups; drop property_query or cursor"
            )
        params: dict[str, str | int] = {"entity_id": str(entity_id)}
        if property_query is not None:
            params["property_query"] = property_query
            params["k"] = k
        else:
            params["limit"] = limit
            if cursor is not None:
                params["cursor"] = cursor
        return _validated(
            Envelope,
            self._json("GET", "/lookup/observations", params=params),
            endpoint="GET /lookup/observations",
        )

    def search_claims(
        self,
        *,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        documents: DocumentSearchFilters | None = None,
        time: ReadTime | None = None,
    ) -> Envelope:
        """Search source claims; the returned envelope remains evidence grain.

        ``documents`` (D134) keeps only claims found in a document version
        matching the filters ``search_documents`` takes; each returned claim
        still cites its origin. ``time`` (D140, default current) reads only
        text in force for the scope; a claim of a document with declared
        effective periods returns its occurrence in each selected version.
        Either travels in a body, so such a search uses ``POST /search/claims``.
        """
        if documents is not None or time is not None:
            return _validated(
                Envelope,
                self._json(
                    "POST",
                    "/search/claims",
                    json_body=SearchRequest(
                        query=query,
                        k=k,
                        channel=channel,
                        documents=documents,
                        time=time,
                    ).model_dump(mode="json", exclude_none=True),
                ),
                endpoint="POST /search/claims",
            )
        return _validated(
            Envelope,
            self._json(
                "GET",
                "/search/claims",
                params={"query": query, "k": k, "channel": channel},
            ),
            endpoint="GET /search/claims",
        )

    def search_chunks(
        self,
        *,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        documents: DocumentSearchFilters | None = None,
        time: ReadTime | None = None,
    ) -> Envelope:
        """Search live source passages as separately typed evidence.

        ``documents`` (D134) keeps only chunks whose document version matches
        the filters ``search_documents`` takes. ``time`` (D140, default
        current) keeps only chunks of versions in force for the scope. Either
        travels in a body, so such a search uses ``POST /search/chunks``.
        """
        if documents is not None or time is not None:
            return _validated(
                Envelope,
                self._json(
                    "POST",
                    "/search/chunks",
                    json_body=SearchRequest(
                        query=query,
                        k=k,
                        channel=channel,
                        documents=documents,
                        time=time,
                    ).model_dump(mode="json", exclude_none=True),
                ),
                endpoint="POST /search/chunks",
            )
        return _validated(
            Envelope,
            self._json(
                "GET",
                "/search/chunks",
                params={"query": query, "k": k, "channel": channel},
            ),
            endpoint="GET /search/chunks",
        )

    def adjacent_chunks(self, *, chunk_id: UUID | str, window: int = 1) -> Envelope:
        """Fetch surrounding source chunks within a window around a target chunk in document order."""
        chunk_uuid = UUID(str(chunk_id))
        if window < ADJACENT_CHUNKS_MIN_WINDOW or window > ADJACENT_CHUNKS_MAX_WINDOW:
            raise ValueError(
                f"window must be between {ADJACENT_CHUNKS_MIN_WINDOW} and {ADJACENT_CHUNKS_MAX_WINDOW}"
            )
        return _validated(
            Envelope,
            self._json(
                "GET", f"/chunks/{chunk_uuid}/adjacent", params={"window": window}
            ),
            endpoint=f"GET /chunks/{chunk_uuid}/adjacent",
        )

    def hydrate_relation(self, *, relation_id: UUID) -> Envelope:
        """Hydrate a relation through evidence to its source documents."""
        return _validated(
            Envelope,
            self._json("GET", f"/hydrate/relation/{relation_id}"),
            endpoint=f"GET /hydrate/relation/{relation_id}",
        )

    def graph_neighborhood(
        self,
        *,
        entity_id: UUID,
        hops: int = 2,
        predicates: tuple[str, ...] = (),
        valid_at: datetime | None = None,
        believed_at: datetime | None = None,
        limit: int = 100,
        cursor: str | None = None,
        include_paths: bool = False,
    ) -> Envelope:
        """Return a typed bounded current or bitemporal neighborhood.

        Page with ``cursor`` / ``next_cursor`` (D154). The cursor pins the
        request clocks and the neighborhood scope.
        """
        return _validated(
            Envelope,
            self._json(
                "POST",
                "/graph/neighborhood",
                json_body={
                    "entity_id": str(entity_id),
                    "hops": hops,
                    "predicates": list(predicates),
                    "valid_at": _timestamp_param(valid_at, field="valid_at"),
                    "believed_at": _timestamp_param(believed_at, field="believed_at"),
                    "limit": limit,
                    "cursor": cursor,
                    "include_paths": include_paths,
                },
            ),
            endpoint="POST /graph/neighborhood",
        )

    def graph_path(
        self,
        *,
        from_entity_id: UUID,
        to_entity_id: UUID,
        max_hops: int = 4,
        predicates: tuple[str, ...] = (),
        valid_at: datetime | None = None,
        believed_at: datetime | None = None,
    ) -> Envelope:
        """Return bounded equal-length shortest paths between two entities."""
        return _validated(
            Envelope,
            self._json(
                "POST",
                "/graph/path",
                json_body={
                    "from_entity_id": str(from_entity_id),
                    "to_entity_id": str(to_entity_id),
                    "max_hops": max_hops,
                    "predicates": list(predicates),
                    "valid_at": _timestamp_param(valid_at, field="valid_at"),
                    "believed_at": _timestamp_param(believed_at, field="believed_at"),
                },
            ),
            endpoint="POST /graph/path",
        )

    def graph_citation_path(
        self, *, from_doc_id: UUID, to_doc_id: UUID, max_hops: int = 6
    ) -> Envelope:
        """Return bounded directed citation paths between two documents."""
        return _validated(
            Envelope,
            self._json(
                "POST",
                "/graph/citation-path",
                json_body={
                    "from_doc_id": str(from_doc_id),
                    "to_doc_id": str(to_doc_id),
                    "max_hops": max_hops,
                },
            ),
            endpoint="POST /graph/citation-path",
        )

    def deployment_build_info(self) -> DeploymentBuildInfo:
        """Read which code and model bindings are serving, before submitting work."""
        return _validated(
            DeploymentBuildInfo,
            self._json("GET", "/deployment"),
            endpoint="GET /deployment",
        )

    def processing_layers(self) -> ProcessingLayerStates:
        """Which processing layers the deployment serves (D143): each of claims
        and facts is ``enabled``, ``backfilling`` or ``disabled``."""
        return _validated(
            ProcessingLayerStates,
            self._json("GET", "/processing-layers"),
            endpoint="GET /processing-layers",
        )

    def ingest_processing_levels(self) -> IngestProcessingLevels:
        """Which per-file processing levels this deployment accepts and its default (D185)."""
        return _validated(
            IngestProcessingLevels,
            self._json("GET", "/ingest/processing-levels"),
            endpoint="GET /ingest/processing-levels",
        )

    def pipeline_readiness(
        self, *, version_ids: tuple[UUID, ...], require: ReadinessRequirements
    ) -> PipelineReadinessReport:
        """Inspect exact pipeline and explicitly requested capabilities."""
        return self._pipeline_readiness(version_ids=version_ids, require=require)

    def _pipeline_readiness(
        self,
        *,
        version_ids: tuple[UUID, ...],
        require: ReadinessRequirements,
        deadline: float | None = None,
    ) -> PipelineReadinessReport:
        if not version_ids:
            raise ValueError("pipeline readiness requires at least one version_id")
        return _validated(
            PipelineReadinessReport,
            self._json(
                "POST",
                "/readiness",
                params={"include_blockers": True, "include_pending_quote": True},
                json_body={
                    "version_ids": [str(version_id) for version_id in version_ids],
                    "require": require.model_dump(mode="json"),
                },
                deadline=deadline,
            ),
            endpoint="POST /readiness",
        )

    def wait_for_readiness(
        self,
        version_ids: Sequence[str | UUID],
        *,
        timeout: float = 1800.0,
        poll_interval: float = 15.0,
        require_p3: bool = False,
    ) -> PipelineReadinessReport:
        """Poll /readiness until every listed version is ready.

        The first check is immediate, so a version that is already processed
        (for example one whose ingest returned ``created=False``) returns at
        once. Later checks wait at least ``poll_interval`` seconds. Retryable
        request failures back off from 2 to 30 seconds within the same wait.

        The defaults — ``timeout`` 30 minutes, ``poll_interval`` 15 seconds —
        are starting points sized for single documents, where processing takes
        minutes; raise ``timeout`` for bulk loads.

        A stage whose status is ``failed`` has a retry scheduled and can still
        succeed, so waiting continues. A stage that is ``dead_letter`` has used
        all its retries and never becomes ready, so the wait stops at once with
        :class:`~remember.errors.PipelineDeadLettered`. Non-retryable request
        failures also stop the wait. ``TimeoutError`` carries the last
        successful report and last retryable error, when available.
        """
        deadline = time.monotonic() + timeout
        req_ids = tuple(UUID(str(v)) for v in version_ids)
        require = ReadinessRequirements(
            pipeline=True, p1=True, live_graph=True, p3=require_p3
        )
        # A nonpositive timeout has always meant one immediate check.
        request_deadline = deadline if timeout > 0 else None
        report: PipelineReadinessReport | None = None
        last_error: MemoryApiError | None = None
        retry_delay = 0.0
        while True:
            try:
                report = self._pipeline_readiness(
                    version_ids=req_ids, require=require, deadline=request_deadline
                )
            except _ReadinessDeadlineExpired:
                break
            except MemoryApiError as error:
                if error.retryable is not True:
                    raise
                last_error = error
                retry_delay = min(30.0, max(2.0, retry_delay * 2))
            else:
                if report.ready:
                    if request_deadline is None or time.monotonic() < deadline:
                        return report
                    break
                dead_lettered = tuple(
                    (version.version_id, stage.stage, stage.status)
                    for version in report.versions
                    for stage in version.stages
                    if stage.status == "dead_letter"
                )
                if dead_lettered:
                    raise PipelineDeadLettered(
                        dead_lettered=dead_lettered, report=report
                    )
                retry_delay = 0.0
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(max(poll_interval, retry_delay), remaining))
            if time.monotonic() >= deadline:
                break
        message = f"Version IDs {list(version_ids)} not ready after {timeout}s."
        if last_error is not None:
            message += f" Last error: {last_error}"
        if report is not None:
            message += f" Last report: {report}"
        raise _PipelineReadinessTimeout(
            message, report=report, last_error=last_error
        ) from last_error

    def ingest(
        self,
        source: bytes | Path | str | None = None,
        *,
        content: bytes | None = None,
        filename: str | None = None,
        mime: str | None = None,
        title: str | None = None,
        source_kind: str | None = None,
        source_ref: str | None = None,
        source_modified_at: datetime | None = None,
        versioning_mode: Literal["snapshot", "living"] = "snapshot",
        source_version_ref: str | None = None,
        source_path: str | None = None,
        version_key: str | None = None,
        effective_from: datetime | None = None,
        effective_until: datetime | None = None,
        tags: Sequence[str] | None = None,
        allow_forgotten: bool = False,
        processing: ProcessingLevel | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> IngestedVersion:
        """Push bytes through E0, optionally as a stable document lineage.

        ``source_kind`` and ``source_ref`` are a pair. Reusing them creates a
        new immutable version of the same document when the bytes change.
        ``source_path`` records where the file lives at its source (a folder
        path or URL) with the version's metadata; sending the same bytes
        again under a new name, title or path records that name too.

        ``version_key`` is your immutable name for this version, unique within
        the document: a new key always creates a version (even for bytes equal
        to the latest), and an existing key is accepted only when re-sending
        the latest version's bytes (``MemoryApiError`` 409 otherwise).
        ``effective_from`` and optional ``effective_until`` declare when this
        version's text is in force (half-open); without an end it lasts
        until the next declared start. Both need ``source_kind``/``source_ref``
        and periods need ``versioning_mode="snapshot"``. All three timestamps,
        including ``source_modified_at``, must be aware and are converted to UTC.

        ``tags`` adds registered tags (names or ids) to the document's tags
        (D156); an ingest never removes a tag and tags never decide whether a
        version is created. Any unregistered tag raises :class:`UnknownTag`
        and nothing is stored.

        Content of a forgotten document is refused with ``MemoryApiError``
        409 ``document_forgotten``. ``allow_forgotten=True`` adds it back, for
        this call only, once that forget is no longer erasing (409
        ``forget_not_complete`` until then); it returns under a new
        ``doc_id``.

        A body over :data:`MAX_SINGLE_REQUEST_BYTES` (100,000,000 bytes) is
        sent with the deployment's large-file upload when it has one (D183):
        in parts straight to storage, at most four at once, read from the
        file as they are sent. ``on_progress(sent_bytes, total_bytes)`` is
        called then, with ``0`` once the upload starts and after each stored
        part. That upload carries the filename, title, source path and MIME
        type only: a call that also sets lineage, version, effective-period
        or tag options is refused with ``ValueError``. A deployment without
        it (a self-hosted engine) takes the file in one request, as before.
        Ctrl-C (``KeyboardInterrupt``) or a failure aborts the upload.
        """
        if not isinstance(allow_forgotten, bool):
            raise ValueError("allow_forgotten must be a boolean")
        if processing is not None and processing not in (
            "files_only",
            "sources",
            "full",
        ):
            raise ValueError("processing must be 'files_only', 'sources', or 'full'")
        if (source_kind is None) != (source_ref is None):
            raise ValueError("source_kind and source_ref must be supplied together")
        if source_kind is None and (
            source_modified_at is not None
            or source_version_ref is not None
            or versioning_mode != "snapshot"
            or version_key is not None
            or effective_from is not None
            or effective_until is not None
        ):
            raise ValueError(
                "source timestamps, revisions, living mode, version keys and"
                " effective periods require source_kind/source_ref"
            )
        source_modified_at = optional_utc(
            source_modified_at, field="source_modified_at"
        )
        effective_from = optional_utc(effective_from, field="effective_from")
        effective_until = optional_utc(effective_until, field="effective_until")
        if effective_until is not None and effective_from is None:
            raise ValueError("effective_until requires effective_from")
        if effective_from is not None:
            if versioning_mode != "snapshot":
                raise ValueError("effective periods require versioning_mode='snapshot'")
            # the same validation the engine applies, before any request
            EffectivePeriodInput(
                effective_from=effective_from, effective_until=effective_until
            )

        # An explicit mime always wins. Otherwise a file path's type comes
        # from the real path name (an overridden filename does not change
        # it), and bytes take the type of the filename they are sent under.
        payload_bytes: bytes | None
        body: FileSource | BytesSource
        if isinstance(source, str):
            source = Path(source)  # a missing path raises FileNotFoundError
        if content is not None:
            payload_bytes = content
            body = BytesSource(content)
            if source is not None and filename is None:
                filename = str(source)
        elif isinstance(source, Path):
            # The size decides the path before anything is read (D183); the
            # file is opened first, so an unreadable one fails here.
            with source.open("rb") as file:
                size = os.fstat(file.fileno()).st_size
                payload_bytes = None if size > MAX_SINGLE_REQUEST_BYTES else file.read()
            body = FileSource(path=source, size=size)
            filename = filename or source.name
            mime = mime or infer_upload_mime(source.name)
        elif isinstance(source, bytes):
            payload_bytes = source
            body = BytesSource(source)
        else:
            raise ValueError("either source or content must be provided to ingest")

        if not filename:
            raise ValueError("filename is required when ingesting bytes")
        mime = mime or infer_upload_mime(filename) or "application/octet-stream"
        params: list[tuple[str, str]] = [
            ("filename", filename),
            ("mime", mime),
            ("versioning_mode", versioning_mode),
        ]
        for key, value in (
            ("title", title),
            ("source_kind", source_kind),
            ("source_ref", source_ref),
            (
                "source_modified_at",
                source_modified_at.isoformat() if source_modified_at else None,
            ),
            ("source_version_ref", source_version_ref),
            ("source_path", source_path),
            ("version_key", version_key),
            ("effective_from", effective_from.isoformat() if effective_from else None),
            (
                "effective_until",
                effective_until.isoformat() if effective_until else None,
            ),
        ):
            if value is not None:
                params.append((key, value))
        if isinstance(tags, str):
            raise ValueError("tags is a sequence of tag names or ids, not one string")
        params.extend(("tags", str(tag)) for tag in tags or ())
        if allow_forgotten:
            params.append(("allow_forgotten", "true"))
        if processing is not None:
            self._preflight_processing_level(processing=processing)
        if body.size > MAX_SINGLE_REQUEST_BYTES:
            unsupported = [
                name
                for name, value in (
                    ("source_kind", source_kind),
                    ("source_ref", source_ref),
                    ("source_modified_at", source_modified_at),
                    (
                        "versioning_mode",
                        None if versioning_mode == "snapshot" else versioning_mode,
                    ),
                    ("source_version_ref", source_version_ref),
                    ("version_key", version_key),
                    ("effective_from", effective_from),
                    ("effective_until", effective_until),
                    ("tags", tuple(tags or ()) or None),
                )
                if value is not None
            ]
            with self._storage_client() as storage:
                uploaded = upload_large_file(
                    send=self._send,
                    decoded=self._decoded,
                    validate=lambda value: _validated(
                        IngestedVersion,
                        value,
                        endpoint="POST /uploads/{upload_id}/complete",
                    ),
                    storage=storage,
                    source=body,
                    mime=mime,
                    filename=filename,
                    title=title,
                    source_path=source_path,
                    allow_forgotten=allow_forgotten,
                    processing=processing,
                    unsupported=unsupported,
                    on_progress=on_progress,
                )
            if uploaded is not None:
                self._confirm_ingested_processing(result=uploaded, requested=processing)
                return uploaded
        if payload_bytes is None:
            # No large-file upload here (a self-hosted engine): one request.
            payload_bytes = body.read(offset=0, length=body.size)
        if processing is not None:
            params.append(("processing", processing))
            ingest_path = "/ingest/with-processing"
        else:
            ingest_path = "/ingest"
        result = _validated(
            IngestedVersion,
            self._json(
                "POST",
                ingest_path,
                params=tuple(params),
                content=payload_bytes,
                headers={"Content-Type": "application/octet-stream"},
            ),
            endpoint=f"POST {ingest_path}",
        )
        self._confirm_ingested_processing(result=result, requested=processing)
        return result

    def _preflight_processing_level(self, *, processing: ProcessingLevel) -> None:
        """Verify an explicit processing level is supported before uploading bytes."""
        try:
            supported = self.ingest_processing_levels()
        except MemoryApiError as error:
            if error.status_code == 404:
                raise MemoryApiError(
                    status_code=404,
                    code="processing_levels_unsupported",
                    detail=(
                        "This deployment does not support explicit per-file"
                        " processing selection (GET /ingest/processing-levels"
                        " returned 404); nothing was uploaded."
                    ),
                    retryable=False,
                    request_id=error.request_id,
                ) from error
            raise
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
                    " nothing was uploaded."
                ),
                retryable=False,
            )

    @staticmethod
    def _confirm_ingested_processing(
        *, result: IngestedVersion, requested: ProcessingLevel | None
    ) -> None:
        """Fail closed if a server returned 200 without confirming an explicit level."""
        if requested is not None and result.processing != requested:
            raise MemoryApiError(
                status_code=200,
                code="processing_level_unconfirmed",
                detail=(
                    f"The deployment did not confirm requested processing level"
                    f" {requested!r} (got {result.processing!r}). Inspect document"
                    f" {result.doc_id} / version {result.version_id}."
                ),
                retryable=False,
            )

    @contextmanager
    def _storage_client(self) -> Iterator[httpx.Client]:
        """A client for part uploads: no API credential, no caller headers (D183).

        It uses the transport this client was built with, so tests and
        proxies see the part requests, and closes only what it created.
        """
        storage = httpx.Client(
            transport=self._transport,
            timeout=self._http.timeout,
            follow_redirects=False,
            # Storage answers set no cookie on later parts.
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        )
        try:
            yield storage
        finally:
            if self._transport is None:
                storage.close()

    def list_documents(
        self,
        *,
        limit: int = 50,
        cursor: str | None = None,
        status: DocumentStatusFilter | None = None,
        processing: ProcessingLevel | None = None,
        include_archived: bool = False,
    ) -> DocumentPage:
        """One page of the deployment's documents, newest lineage first.

        Pass the returned ``next_cursor`` back as ``cursor`` to read the next
        page; ``None`` means there are no more. ``status`` filters on each document's newest
        version, for example ``"failed"``. ``processing`` filters on each
        document's newest version's processing level. Archived documents are
        listed only with ``include_archived=True``.
        """
        if processing is not None and processing not in (
            "files_only",
            "sources",
            "full",
        ):
            raise ValueError("processing must be 'files_only', 'sources', or 'full'")
        params: dict[str, str | int] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        if status is not None:
            params["status"] = status
        if processing is not None:
            params["processing"] = processing
        if include_archived:
            params["include_archived"] = "true"
        params["include_processing"] = "true"
        params["include_pending_quote"] = "true"
        page = _validated(
            DocumentPage,
            self._json("GET", "/documents", params=params),
            endpoint="GET /documents",
        )
        if processing is not None and any(
            doc.latest.processing != processing for doc in page.documents
        ):
            raise MemoryApiError(
                status_code=200,
                code="processing_level_unconfirmed",
                detail=(
                    f"GET /documents did not confirm requested processing filter"
                    f" {processing!r}; the deployment may not support filtering"
                    " documents by processing level."
                ),
                retryable=False,
            )
        return page

    def search_documents(
        self,
        query: str | None = None,
        *,
        filters: DocumentSearchFilters | None = None,
        versions: Literal["current", "all"] = "current",
        k: int = DOCUMENT_SEARCH_DEFAULT_K,
        limit: int = DOCUMENT_SEARCH_DEFAULT_LIMIT,
        cursor: str | None = None,
        time: ReadTime | None = None,
    ) -> DocumentSearchPage:
        """Find documents by name, general metadata and content (D134 / D154).

        ``query`` matches every name a document was stored under (file name,
        title, source path, old names after a rename; partial and misspelled
        names too) and its text. ``filters`` narrow by family, authors,
        recipients, date ranges, language, thread and doc ids. Without a
        ``query`` results are newest first and ``limit`` / ``cursor`` page
        them (``next_cursor`` out); with one they are ranked by ``k`` and
        ``truncated`` discloses a cap. ``time`` (D140) picks which editions of
        a document with declared effective periods are candidates (default
        current). Invalid combinations raise
        ``pydantic.ValidationError`` before any request is sent.
        """
        return self.search_documents_request(
            request=DocumentSearchRequest(
                query=query,
                filters=filters if filters is not None else DocumentSearchFilters(),
                versions=versions,
                time=time,
                k=k,
                limit=limit,
                cursor=cursor,
            )
        )

    def search_documents_request(
        self, *, request: DocumentSearchRequest
    ) -> DocumentSearchPage:
        """Send one prepared :class:`DocumentSearchRequest` (``POST /documents/search``)."""
        body = request.model_dump(mode="json", exclude_defaults=True)
        if request.time is not None:
            # Discriminators remain required even when their tag is a default.
            body["time"] = request.time.model_dump(mode="json")
        return _validated(
            DocumentSearchPage,
            self._json("POST", "/documents/search", json_body=body),
            endpoint="POST /documents/search",
        )

    def section_history(
        self,
        *,
        doc_id: UUID | str,
        section_key: str,
        time: ReadTime | None = None,
        limit: int = SECTION_HISTORY_DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> SectionHistoryPage:
        """Follow one keyed section across a document's versions (D140 §6.2).

        ``time`` selects the versions (default: history). Each row is a
        version with its in-force intervals and the section it holds under
        ``section_key`` — or ``absent``, ``not_indexed`` or ``processing``.
        An unknown or deleted ``doc_id`` raises ``MemoryApiError`` with
        ``status_code`` 404.
        """
        return self.section_history_request(
            request=SectionHistoryRequest(
                doc_id=UUID(str(doc_id)),
                section_key=section_key,
                time=time if time is not None else HistoryReadTime(),
                limit=limit,
                cursor=cursor,
            )
        )

    def section_history_request(
        self, *, request: SectionHistoryRequest
    ) -> SectionHistoryPage:
        """Send one prepared :class:`SectionHistoryRequest`."""
        time = request.time
        params: dict[str, str | int] = {"mode": time.mode, "limit": request.limit}
        if time.mode == "at":
            params["at"] = time.at.isoformat()
        elif time.mode == "overlap":
            params["from"] = time.from_.isoformat()
            params["to"] = time.to.isoformat()
        if request.cursor is not None:
            params["cursor"] = request.cursor
        key = quote(request.section_key, safe="")
        return _validated(
            SectionHistoryPage,
            self._json(
                "GET",
                f"/documents/{request.doc_id}/sections/{key}/history",
                params=params,
            ),
            endpoint="GET /documents/{doc_id}/sections/{section_key}/history",
        )

    def set_references(
        self,
        *,
        doc_id: UUID | str,
        version_id: UUID | str,
        references: Sequence[ReferenceInput],
    ) -> ReferencesSet:
        """Replace one version's supplied references (D140 §6.3).

        ``references`` is the version's complete set, sent as NDJSON (one
        reference per line, at most 64 MiB). The latest call wins: an equal
        set is a no-op retry, a set equal to the active one cancels a newer
        pending one, and any other set becomes a new pending generation that
        the pipeline validates and activates — see
        :meth:`reference_generations`. An unknown ``from_section_key``
        rejects the whole set and the active set stays. Raises
        ``MemoryApiError`` 404 for an unknown document or version, 413 for
        an oversized set and 422 for an invalid line.
        """
        document = UUID(str(doc_id))
        version = UUID(str(version_id))
        body = "".join(
            reference.model_dump_json(exclude_none=True) + "\n"
            for reference in references
        ).encode("utf-8")
        return _validated(
            ReferencesSet,
            self._json(
                "PUT",
                f"/documents/{document}/versions/{version}/references",
                content=body,
                headers={"Content-Type": "application/x-ndjson"},
            ),
            endpoint="PUT /documents/{doc_id}/versions/{version_id}/references",
        )

    def reference_generations(
        self, *, doc_id: UUID | str, version_id: UUID | str
    ) -> ReferenceGenerations:
        """One version's reference generations with statuses and errors (D140)."""
        document = UUID(str(doc_id))
        version = UUID(str(version_id))
        return _validated(
            ReferenceGenerations,
            self._json("GET", f"/documents/{document}/versions/{version}/references"),
            endpoint="GET /documents/{doc_id}/versions/{version_id}/references",
        )

    def document_references(
        self,
        *,
        chunk_id: UUID | str | None = None,
        doc_id: UUID | str | None = None,
        section_key: str | None = None,
        direction: Literal["outgoing", "incoming", "both"] = "both",
        kinds: Sequence[ReferenceKind] | None = None,
        time: ReadTime | None = None,
        limit: int = DOCUMENT_REFERENCES_DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> DocumentReferencesPage:
        """What a passage, section or document references, and what references it.

        Give ``chunk_id`` or ``doc_id`` (with an optional ``section_key``).
        Rows resolve each reference against the target versions in force
        during each source window (D140 §6.2). An unknown or deleted document
        or chunk raises ``MemoryApiError`` 404.
        """
        return self.document_references_request(
            request=DocumentReferencesRequest(
                chunk_id=None if chunk_id is None else UUID(str(chunk_id)),
                doc_id=None if doc_id is None else UUID(str(doc_id)),
                section_key=section_key,
                direction=direction,
                kinds=None if kinds is None else tuple(kinds),
                time=time,
                limit=limit,
                cursor=cursor,
            )
        )

    def document_references_request(
        self, *, request: DocumentReferencesRequest
    ) -> DocumentReferencesPage:
        """Send one prepared :class:`DocumentReferencesRequest`."""
        return _validated(
            DocumentReferencesPage,
            self._json(
                "POST",
                "/documents/references",
                json_body=request.model_dump(
                    mode="json", by_alias=True, exclude_none=True
                ),
            ),
            endpoint="POST /documents/references",
        )

    def archive_document(self, *, doc_id: UUID | str) -> DocumentArchive:
        """Archive one document: the memory stops believing it (D159).

        Its claims stop being current testimony and facts that no other
        document supports are closed; the document stays readable as history
        (``include_archived``) and ``unarchive_document`` undoes it exactly. A
        repeat answers the same ``archived_at`` with zero counts. An unknown
        ``doc_id`` raises ``MemoryApiError`` with ``status_code`` 404.
        """
        document = UUID(str(doc_id))
        return _validated(
            DocumentArchive,
            self._json("POST", f"/documents/{document}/archive"),
            endpoint="POST /documents/{doc_id}/archive",
        )

    def unarchive_document(self, *, doc_id: UUID | str) -> DocumentUnarchive:
        """Undo an archive exactly: its testimony is current again (D159).

        Facts the archive closed reopen when they have support again. A live
        document answers zero counts. An unknown ``doc_id`` raises
        ``MemoryApiError`` with ``status_code`` 404.
        """
        document = UUID(str(doc_id))
        return _validated(
            DocumentUnarchive,
            self._json("POST", f"/documents/{document}/unarchive"),
            endpoint="POST /documents/{doc_id}/unarchive",
        )

    def forget_document(self, *, doc_id: UUID | str) -> Forget:
        """Forget one document: erase it and everything derived only from it.

        From the answer on, the document is gone from every read and its
        ``doc_id`` answers as unknown; the copies derived from it are erased
        in the background (follow ``status`` with :meth:`get_forget`). Facts
        other documents also support stay. There is no undo: the content can
        only be ingested again with ``allow_forgotten=True``. A repeat returns
        the same record. An unknown ``doc_id`` raises ``MemoryApiError`` with
        ``status_code`` 404.
        """
        document = UUID(str(doc_id))
        return _validated(
            Forget,
            self._json("POST", f"/documents/{document}/forget"),
            endpoint="POST /documents/{doc_id}/forget",
        )

    def list_forgets(self) -> ForgetList:
        """Every forget record of the deployment, oldest first."""
        return _validated(
            ForgetList, self._json("GET", "/forgets"), endpoint="GET /forgets"
        )

    def get_forget(self, *, forget_id: UUID | str) -> Forget:
        """One forget record; an unknown ``forget_id`` raises ``MemoryApiError`` 404."""
        record = UUID(str(forget_id))
        return _validated(
            Forget,
            self._json("GET", f"/forgets/{record}"),
            endpoint="GET /forgets/{forget_id}",
        )

    def list_identity_merges(
        self, *, limit: int = 50, cursor: str | None = None
    ) -> IdentityMergePage:
        """One page of entity merges, newest first (D166).

        Each merge names the survivor and the absorbed entity with their
        canonical names, who decided it (``auto`` or ``human``), when, the
        job's ``p_same`` and guard facts, and its ``reversal`` once unmerged.
        Pass ``next_cursor`` back as ``cursor`` for the next page.
        """
        params: dict[str, str | int] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        return _validated(
            IdentityMergePage,
            self._json("GET", "/identity/merges", params=params),
            endpoint="GET /identity/merges",
        )

    def unmerge_identity(self, *, merge_id: UUID | str) -> IdentityUnmerge:
        """Undo one merge; the absorbed entity becomes its own entity again.

        A merge already reversed returns that reversal with
        ``already_reversed`` true. A refusal raises :class:`IdentityRefused`
        with its code (``unknown_merge``, ``is_reversal``,
        ``absorbed_not_merged_into_survivor`` or ``survivor_unrooted``).
        """
        merge = UUID(str(merge_id))
        return _validated(
            IdentityUnmerge,
            self._json("POST", f"/identity/merges/{merge}/unmerge"),
            endpoint="POST /identity/merges/{merge_id}/unmerge",
        )

    def decide_identity_pair(
        self,
        *,
        entity_a: UUID | str,
        entity_b: UUID | str,
        decision: IdentityPairDecisionKind,
    ) -> IdentityPairDecision:
        """Decide that two entities are the same (``merge``) or not (``keep_apart``).

        A repeated decision returns the state it already produced. A refusal
        raises :class:`IdentityRefused`; ``already_merged`` (``keep_apart`` of
        two merged entities) carries the ``merge_ids`` to unmerge first.
        """
        request = IdentityPairDecisionRequest(
            entity_a=UUID(str(entity_a)),
            entity_b=UUID(str(entity_b)),
            decision=decision,
        )
        return _validated(
            IdentityPairDecision,
            self._json(
                "POST",
                "/identity/pairs/decision",
                json_body=request.model_dump(mode="json"),
            ),
            endpoint="POST /identity/pairs/decision",
        )

    def set_effective_periods(
        self,
        *,
        doc_id: UUID | str,
        version_id: UUID | str,
        periods: Sequence[EffectivePeriodInput],
    ) -> EffectivePeriodsSet:
        """Replace the periods during which one version's text is in force (D140).

        ``periods`` is the version's complete set: declarations not listed are
        retracted and new ones declared, atomically. An empty sequence leaves
        the version with no in-force period while the document keeps its
        declared effective time; :meth:`clear_effective_time` leaves it. A
        start already declared for another version of the document raises
        ``MemoryApiError`` 409, a ``living`` document 422, an unknown document
        or version 404.
        """
        document = UUID(str(doc_id))
        version = UUID(str(version_id))
        body = EffectivePeriodsRequest(periods=tuple(periods))
        return _validated(
            EffectivePeriodsSet,
            self._json(
                "PUT",
                f"/documents/{document}/versions/{version}/effective-periods",
                json_body=body.model_dump(mode="json"),
            ),
            endpoint="PUT /documents/{doc_id}/versions/{version_id}/effective-periods",
        )

    def clear_effective_time(self, *, doc_id: UUID | str) -> EffectiveTimeCleared:
        """Return a document to "the newest processed version is current" (D140).

        Retracts every declared period of the document and records the change,
        so reads pinned to an earlier instant still see what they saw. An
        unknown or deleted ``doc_id`` raises ``MemoryApiError`` 404.
        """
        document = UUID(str(doc_id))
        return _validated(
            EffectiveTimeCleared,
            self._json("DELETE", f"/documents/{document}/effective-periods"),
            endpoint="DELETE /documents/{doc_id}/effective-periods",
        )

    def list_tags(self, *, query: str | None = None) -> TagList:
        """The deployment's registered tags with their id, name and description (D156).

        ``query`` keeps the tags whose name or description contains it,
        ignoring case.
        """
        return _validated(
            TagList,
            self._json(
                "GET", "/tags", params=None if query is None else {"query": query}
            ),
            endpoint="GET /tags",
        )

    def create_tag(self, *, name: str, description: str) -> Tag:
        """Register a tag before documents carry it (D156).

        A name already registered, in any letter case, raises
        ``MemoryApiError`` 409 with ``code`` ``conflict``.
        """
        body = TagCreate(name=name, description=description)
        return _validated(
            Tag,
            self._json("POST", "/tags", json_body=body.model_dump(mode="json")),
            endpoint="POST /tags",
        )

    def update_tag(
        self,
        *,
        tag: UUID | str,
        name: str | None = None,
        description: str | None = None,
    ) -> Tag:
        """Rename or re-describe a tag, given by name or ``tag_id`` (D156).

        Documents keep the tag; the old name stops resolving at once. An
        unregistered tag raises :class:`UnknownTag`.
        """
        body = TagUpdate(name=name, description=description)
        tag_id = self._tag_id(tag=tag)
        return _validated(
            Tag,
            self._json(
                "PATCH",
                f"/tags/{tag_id}",
                json_body=body.model_dump(mode="json", exclude_none=True),
            ),
            endpoint="PATCH /tags/{tag_id}",
        )

    def delete_tag(self, *, tag: UUID | str) -> Tag:
        """Delete a tag, given by name or ``tag_id``, and all its assignments (D156)."""
        tag_id = self._tag_id(tag=tag)
        return _validated(
            Tag,
            self._json("DELETE", f"/tags/{tag_id}"),
            endpoint="DELETE /tags/{tag_id}",
        )

    def update_document_tags(
        self,
        *,
        doc_id: UUID | str,
        add: Sequence[str] | None = None,
        remove: Sequence[str] | None = None,
        set: Sequence[str] | None = None,  # noqa: A002 -- the documented argument name
    ) -> DocumentTags:
        """Change one document's tags atomically and return them (D156).

        Give ``add`` and/or ``remove``, or ``set`` to replace the whole set (an
        empty ``set`` clears it). Tags are names or ids. Any unregistered tag
        raises :class:`UnknownTag` and nothing changes; an unknown or deleted
        document raises ``MemoryApiError`` 404.
        """
        document = UUID(str(doc_id))
        for argument in (add, remove, set):
            if isinstance(argument, str):
                raise ValueError("tags are a sequence of names or ids, not a string")
        body = DocumentTagsUpdate(
            add=tuple(add or ()),
            remove=tuple(remove or ()),
            set=None if set is None else tuple(set),
        )
        return _validated(
            DocumentTags,
            self._json(
                "POST",
                f"/documents/{document}/tags",
                json_body=body.model_dump(mode="json", exclude_defaults=True),
            ),
            endpoint="POST /documents/{doc_id}/tags",
        )

    def _tag_id(self, *, tag: UUID | str) -> UUID:
        """A tag's id: the id itself, or the registered tag with this name."""
        if isinstance(tag, UUID):
            return tag
        try:
            return UUID(tag)
        except ValueError:
            pass
        # The engine matches the name exactly as the registry does (NFC,
        # ignoring case); comparing case here could disagree with it.
        matches = _validated(
            TagList,
            self._json("GET", "/tags", params={"name": tag}),
            endpoint="GET /tags",
        ).tags
        if len(matches) != 1:
            raise UnknownTag(tags=(tag,), status_code=404)
        return matches[0].tag_id

    def connectors(self) -> tuple[ConnectorDescriptor, ...]:
        """List deployment-side connectors without executing any client-side."""
        payload = self._json("GET", "/connectors")
        if not isinstance(payload, list):
            raise MemoryApiError(
                status_code=200, detail="GET /connectors did not return a list"
            )
        return tuple(
            _validated(ConnectorDescriptor, item, endpoint="GET /connectors")
            for item in payload
        )

    def add_connector(self, *, connector: ConnectorCreate) -> ConnectorDescriptor:
        """Create deployment-side connector configuration."""
        return _validated(
            ConnectorDescriptor,
            self._json(
                "POST", "/connectors", json_body=connector.model_dump(mode="json")
            ),
            endpoint="POST /connectors",
        )

    def pause_connector(self, *, connector_id: UUID) -> ConnectorDescriptor:
        """Pause connector execution in the deployment."""
        return _validated(
            ConnectorDescriptor,
            self._json("POST", f"/connectors/{connector_id}/pause"),
            endpoint=f"POST /connectors/{connector_id}/pause",
        )

    def connector_status(self, *, connector_id: UUID) -> ConnectorDescriptor:
        """Return one connector's deployment-side status."""
        return _validated(
            ConnectorDescriptor,
            self._json("GET", f"/connectors/{connector_id}"),
            endpoint=f"GET /connectors/{connector_id}",
        )

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | tuple[tuple[str, str], ...] | None = None,
        json: object | None = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        deadline: float | None = None,
        timeout_s: float | None = None,
    ) -> httpx.Response:
        """Send once; only classified reads may replay after a changed host.

        Writes surface their original failure even for connection errors or
        421. Movement refreshes their mapping only for the next operation.
        Timeouts never trigger discovery or replay.
        """
        merged: dict[str, str] = dict(headers or {})

        def request_once(url: str) -> httpx.Response:
            timeout = (
                httpx.USE_CLIENT_DEFAULT
                if timeout_s is None
                else httpx.Timeout(timeout_s)
            )
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _ReadinessDeadlineExpired()
                timeout = httpx.Timeout(
                    **{
                        phase: remaining if value is None else min(value, remaining)
                        for phase, value in self._http.timeout.as_dict().items()
                    }
                )
            return self._http.request(
                method,
                url,
                params=params,
                json=json,
                content=content,
                headers=merged,
                timeout=timeout,
            )

        if self._route is None:
            try:
                return request_once(path)
            except httpx.HTTPError as error:
                raise _transport_failure(
                    error, authorization=self._http.headers.get("Authorization", "")
                ) from error
        read = is_read_route(method=method, path=path)
        for attempt in (1, 2):
            base, authorization = self._route.target()
            if authorization is not None:
                merged["Authorization"] = authorization
            try:
                response = request_once(base.rstrip("/") + path)
            except httpx.TimeoutException as error:
                raise _transport_failure(
                    error, authorization=authorization or ""
                ) from error
            except httpx.NetworkError as error:
                if attempt == 1:
                    changed = self._route.re_resolve(previous_url=base)
                    if read and changed:
                        continue
                raise _transport_failure(
                    error, authorization=authorization or ""
                ) from error
            except httpx.HTTPError as error:
                raise _transport_failure(
                    error, authorization=authorization or ""
                ) from error
            if (
                attempt == 1
                and self._route.key_routed
                and _looks_moved(response, method=method, path=path)
            ):
                changed = self._route.re_resolve(previous_url=base)
                if read and changed:
                    response.close()
                    continue
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    def _json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | tuple[tuple[str, str], ...] | None = None,
        json_body: object | None = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        deadline: float | None = None,
    ) -> object:
        """Send one request, map typed HTTP failure, and decode JSON."""
        response = self._send(
            method,
            path,
            params=params,
            json=json_body,
            content=content,
            headers=headers,
            deadline=deadline,
        )
        return self._decoded(response, method=method, path=path)

    def _decoded(self, response: httpx.Response, *, method: str, path: str) -> object:
        """Map one response's typed HTTP failure, or decode its JSON body."""
        body = _response_json(response, method=method, path=path)
        if response.status_code == 429:
            raise _rate_limited(response, body=body)
        if not response.is_success:
            secrets = (response.request.headers.get("Authorization", ""),)
            detail = f"Deployment answered HTTP {response.status_code}."
            code: str | None = None
            readiness_failure = (
                path == "/readiness" and 500 <= response.status_code < 600
            )
            retryable: bool | None = (
                response.status_code in _READINESS_RETRYABLE_STATUSES
                if readiness_failure
                else None
            )
            request_id: str | None = None
            if isinstance(body, dict) and set(body) == {"detail"}:
                public_detail = body["detail"]
                if isinstance(public_detail, dict):
                    if path.startswith("/query/"):
                        structured = _structured_query_error(
                            detail=public_detail, status_code=response.status_code
                        )
                        if structured is not None:
                            code, detail, retryable, request_id = structured
                        else:
                            detail = (
                                "deployment API returned a malformed structured error"
                            )
                    elif readiness_failure:
                        detail = str(public_detail.get("message") or public_detail)
                        if isinstance(public_detail.get("code"), str):
                            code = redact_diagnostic(
                                public_detail["code"], secrets=secrets
                            )
                        if isinstance(public_detail.get("retryable"), bool):
                            retryable = public_detail["retryable"]
                        if isinstance(public_detail.get("request_id"), str):
                            request_id = public_detail["request_id"]
                    elif public_detail.get("code") == "layer_unavailable":
                        raise LayerUnavailable(
                            detail=redact_diagnostic(
                                str(public_detail.get("message") or ""), secrets=secrets
                            ),
                            layer=redact_diagnostic(
                                str(public_detail.get("layer") or ""), secrets=secrets
                            ),
                        )
                    elif public_detail.get("code") == "unknown_tag" and isinstance(
                        public_detail.get("tags"), list
                    ):
                        raise UnknownTag(
                            tags=tuple(
                                redact_diagnostic(str(tag), secrets=secrets)
                                for tag in public_detail["tags"]
                            ),
                            status_code=response.status_code,
                        )
                    elif public_detail.get("code") in _TAG_ERROR_CODES and (
                        isinstance(public_detail.get("message"), str)
                    ):
                        code = str(public_detail["code"])
                        detail = str(public_detail["message"])
                    elif (
                        path.startswith("/identity/")
                        and isinstance(public_detail.get("code"), str)
                        and public_detail.get("code") in _IDENTITY_ERROR_CODES
                        and isinstance(public_detail.get("message"), str)
                    ):
                        raise _identity_refused(
                            detail=public_detail,
                            status_code=response.status_code,
                            secrets=secrets,
                        )
                    elif public_detail.get("code") in _FORGET_ERROR_CODES:
                        # D159: an ingest a forget record refuses keeps its
                        # code; the detail keeps the record's forget_id.
                        code = str(public_detail["code"])
                        detail = str(public_detail)
                    elif public_detail.get("code") in _PROCESSING_ERROR_CODES:
                        # D185: per-file processing refusals keep their code.
                        code = str(public_detail["code"])
                        detail = (
                            str(public_detail["message"])
                            if isinstance(public_detail.get("message"), str)
                            else str(public_detail)
                        )
                    elif public_detail.get("code") == "invalid_parameter" and (
                        isinstance(public_detail.get("message"), str)
                    ):
                        # The structured 422 of operation arguments and of a
                        # D143 layers selection keeps its code.
                        code = "invalid_parameter"
                        detail = str(public_detail["message"])
                    elif (
                        path.startswith("/uploads")
                        and public_detail.get("code") in _UPLOAD_ERROR_CODES
                        and isinstance(public_detail.get("message"), str)
                    ):
                        # The large-file upload's refusals (D183), such as
                        # upload_too_large and upload_parts_refused, keep their code.
                        code = str(public_detail["code"])
                        detail = str(public_detail["message"])
                    else:
                        detail = str(public_detail)
                else:
                    detail = str(public_detail)
                    if path.startswith("/uploads") and detail in _UPLOAD_DETAIL_CODES:
                        code = detail
            elif isinstance(body, dict) and "detail" in body:
                detail = "deployment API returned a malformed error envelope"
            raise MemoryApiError(
                status_code=response.status_code,
                detail=redact_diagnostic(detail, secrets=secrets),
                code=code,
                retryable=retryable,
                request_id=redact_diagnostic(request_id, secrets=secrets)
                if request_id
                else None,
            )
        return body


def _identity_refused(
    *, detail: dict[object, object], status_code: int, secrets: tuple[str, ...]
) -> MemoryApiError:
    """One D166 identity refusal; ``already_merged`` keeps its ``merge_ids``."""
    raw = detail.get("merge_ids", [])
    try:
        if not isinstance(raw, list):
            raise ValueError("merge_ids must be a list")
        merge_ids = tuple(UUID(str(value)) for value in raw)
    except ValueError:
        return MemoryApiError(
            status_code=status_code,
            detail="deployment API returned a malformed identity refusal",
        )
    return IdentityRefused(
        status_code=status_code,
        code=str(detail["code"]),
        detail=redact_diagnostic(str(detail["message"]), secrets=secrets),
        merge_ids=merge_ids,
    )


def _documents_argument(
    documents: DocumentSearchFilters | Mapping[str, object],
) -> dict[str, object]:
    """The JSON ``documents`` operation argument, validated locally first (D156)."""
    filters = (
        documents
        if isinstance(documents, DocumentSearchFilters)
        else DocumentSearchFilters.model_validate(documents)
    )
    return filters.model_dump(mode="json", exclude_defaults=True)


def _layer_params(layers: Sequence[str] | None) -> tuple[tuple[str, str], ...] | None:
    """The D143 ``layers`` selection as repeated query parameters, or none."""
    if layers is None:
        return None
    if isinstance(layers, str) or not layers:
        # Omitting ``layers`` reads every served layer; an empty selection is
        # not that request, so it is refused rather than widened.
        raise ValueError(
            "layers must name at least one of sources, claims, facts; omit it"
            " to read every layer the deployment serves"
        )
    return tuple(("layers", str(layer)) for layer in layers)


def _optional_sdk_int(value: object) -> int | None:
    """Coerce an optional integer argument without treating bool as int."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("expected an integer")
    return value


def _sdk_param_list(value: object) -> list[object]:
    """Coerce optional positional parameters to a list for SQL tools."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    raise ValueError("parameters must be a JSON array")


def _timestamp_param(value: datetime | None, *, field: str) -> str | None:
    """Render an optional timestamp as a UTC wire value."""
    instant = optional_utc(value, field=field)
    return None if instant is None else instant.isoformat()


def _saved_query_path_segment(*, value: str, field: str) -> str:
    """Validate a registry identifier before encoding it as one URL segment."""
    from remember.query_sandbox.errors import SandboxRejection

    try:
        validated = validate_saved_query_identifier(value=value, field=field)
    except SandboxRejection as error:
        raise ValueError(error.message) from error
    return quote(validated, safe="")


def _structured_query_error(
    *, detail: dict[object, object], status_code: int
) -> tuple[str, str, bool | None, str | None] | None:
    """Accept public query errors and correctly typed optional diagnostics."""
    if (
        not {"code", "message"}
        <= set(detail)
        <= {"code", "message", "retryable", "request_id"}
    ):
        return None
    code = detail.get("code")
    message = detail.get("message")
    if not isinstance(code, str) or not isinstance(message, str) or not message:
        return None
    if _QUERY_ERROR_HTTP_STATUS.get(code) != status_code:
        return None
    retryable = detail.get("retryable")
    request_id = detail.get("request_id")
    if "retryable" in detail and not isinstance(retryable, bool):
        return None
    if "request_id" in detail and not isinstance(request_id, str):
        return None
    return (
        code,
        message,
        retryable if isinstance(retryable, bool) else None,
        request_id if isinstance(request_id, str) else None,
    )


def _validated_list(
    model: type[_ModelT], payload: object, *, endpoint: str
) -> list[dict[str, object]]:
    """Validate every member of one list atomically against its wire contract."""
    if not isinstance(payload, list):
        raise MemoryApiError(
            status_code=200, detail=f"{endpoint} returned an invalid response body"
        )
    try:
        return [
            item.model_dump(mode="json") for item in map(model.model_validate, payload)
        ]
    except (ValidationError, TypeError) as error:
        raise MemoryApiError(
            status_code=200, detail=f"{endpoint} returned an invalid response body"
        ) from error


def _validated_dict(
    model: type[_ModelT], payload: object, *, endpoint: str
) -> dict[str, object]:
    """Validate and JSON-render one object-shaped public wire response."""
    return _validated(model, payload, endpoint=endpoint).model_dump(mode="json")


def _validated(model: type[_ModelT], payload: object, *, endpoint: str) -> _ModelT:
    """Validate one JSON-mode response or raise the SDK's public error type."""
    try:
        return model.model_validate(payload, strict=False)
    except (ValidationError, TypeError) as error:
        raise MemoryApiError(
            status_code=200, detail=f"{endpoint} returned an invalid response body"
        ) from error


class Client(MemoryClient):
    """The memory client, plus file-path ingest and the issuer's account API.

    ``Client(api_key="rmb_…")`` reaches the key's default project without the
    caller naming a host; ``Client(api_key="rmb_…", project="docs")`` another
    project the key covers; ``Client()`` a self-hosted engine at
    ``REMEMBER_API_URL`` or ``http://127.0.0.1:8000``. See
    :class:`MemoryClient` for the arguments.
    """

    @classmethod
    def from_env(cls, **overrides: object) -> Self:
        """Same as ``Client(**overrides)``: arguments, then environment, then the file."""
        return cls(**overrides)  # type: ignore[arg-type]

    @property
    def account(self) -> AccountApi:
        """The key issuer's account API, called with the same key.

        Raises :class:`~remember.errors.AccountApiUnavailable` on use when the
        key has no issuer or the issuer advertises no account API.
        """
        return AccountApi(connection=self._connection, http=self._http)

    def ingest_file(
        self,
        file_path: str | Path,
        *,
        filename: str | None = None,
        mime: str | None = None,
        title: str | None = None,
        source_kind: str | None = None,
        source_ref: str | None = None,
        source_modified_at: datetime | None = None,
        versioning_mode: Literal["snapshot", "living"] = "snapshot",
        source_version_ref: str | None = None,
        source_path: str | None = None,
        version_key: str | None = None,
        effective_from: datetime | None = None,
        effective_until: datetime | None = None,
        tags: Sequence[str] | None = None,
        allow_forgotten: bool = False,
        processing: ProcessingLevel | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> IngestedVersion:
        """Alias for :meth:`ingest` accepting a string file path or :class:`pathlib.Path`."""
        return self.ingest(
            file_path,
            filename=filename,
            mime=mime,
            title=title,
            source_kind=source_kind,
            source_ref=source_ref,
            source_modified_at=source_modified_at,
            versioning_mode=versioning_mode,
            source_version_ref=source_version_ref,
            source_path=source_path,
            version_key=version_key,
            effective_from=effective_from,
            effective_until=effective_until,
            tags=tags,
            allow_forgotten=allow_forgotten,
            processing=processing,
            on_progress=on_progress,
        )

    def __enter__(self) -> Self:
        """Support ``with Client(...) as memory:`` returning Self."""
        super().__enter__()
        return self


class AccountApi:
    """Calls to the account API of the key's issuer (D136 §8.3).

    The issuer is the signed key's ``iss``; the API's base URL is the issuer
    metadata's ``remember_account_endpoint``. Which operations exist, and
    which permissions they need, is the issuer's to define.
    """

    def __init__(self, *, connection: Connection | None, http: httpx.Client) -> None:
        """Bind the client's resolved connection and HTTP client."""
        self._connection = connection
        self._http = http

    def whoami(self) -> dict[str, object]:
        """The issuer's view of this key: person, organisation, projects, permissions."""
        return self._object("GET", "/v1/keys/self")

    def get(
        self, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> object:
        """``GET`` one account-API path (relative to the account endpoint)."""
        return self._request("GET", path, params=params)

    def list_projects(self) -> dict[str, object]:
        """List the key's visible projects and whether the caller is an owner."""
        return self._object("GET", self._org_path("projects"))

    def get_project(self, *, project_id: str) -> dict[str, object]:
        """Read a covered project's cap, activation and deployment state."""
        return self._object("GET", self._project_path(project_id))

    def create_project(
        self,
        *,
        name: str,
        monthly_subcap_credits: str | None = None,
        memory_mode: ProcessingLevel | None = None,
        idempotency_key: str | None = None,
    ) -> ProjectCreateResult:
        """Create Project metadata and verify any explicitly requested memory mode."""
        body: dict[str, object] = {
            "name": name,
            "monthly_subcap_credits": monthly_subcap_credits,
        }
        if memory_mode is not None:
            if memory_mode not in ("files_only", "sources", "full"):
                raise ValueError("memory_mode must be files_only, sources or full")
            body["memory_mode"] = memory_mode
        result = self._object(
            "POST",
            self._org_path("projects"),
            json_body=body,
            idempotency_key=_project_idempotency_key(idempotency_key),
        )
        project = result.get("project")
        if memory_mode is not None and (
            not isinstance(project, dict) or project.get("memory_mode") != memory_mode
        ):
            raise MemoryApiError(
                status_code=200,
                detail="The issuer did not confirm the requested memory mode. "
                "Check the Project before retrying or requesting setup.",
            )
        return cast(ProjectCreateResult, result)

    def set_project_spend_cap(
        self, *, project_id: str, monthly_subcap_credits: str | None
    ) -> dict[str, object]:
        """Set a project's monthly cap in credits, or pass None to clear it."""
        return self._object(
            "PUT",
            self._project_path(project_id) + "/spend-cap",
            json_body={"monthly_subcap_credits": monthly_subcap_credits},
        )

    def request_project_provisioning(
        self, *, project_id: str, idempotency_key: str | None = None
    ) -> ProjectProvisionResult:
        """Request wallet-funded setup and return its receipt."""
        result = self._object(
            "POST",
            self._project_path(project_id) + "/provision",
            idempotency_key=_project_idempotency_key(idempotency_key),
        )
        return cast(ProjectProvisionResult, result)

    def list_keys(self) -> dict[str, object] | list[object]:
        """List key metadata visible to the caller, without the secrets."""
        path = self._org_path("keys")
        payload = self.get(path)
        if not isinstance(payload, (dict, list)):
            raise MemoryApiError(
                status_code=200, detail=f"GET {path} did not return an object or array"
            )
        return payload

    def create_key(
        self,
        *,
        name: str,
        projects: Sequence[str] | Literal["org:*"] | None = None,
        permissions: Sequence[str] | None = None,
        default_project_id: str | None = None,
        lifetime_days: int | None = None,
    ) -> dict[str, object]:
        """Create a child key with the given coverage and return its one-time secret."""
        if isinstance(projects, str) and projects != "org:*":
            raise ValueError('projects must be a sequence of project ids or "org:*"')
        if isinstance(permissions, str):
            raise ValueError("permissions must be a sequence of permission names")
        body: dict[str, object] = {"name": name}
        if projects is not None:
            body["projects"] = projects if isinstance(projects, str) else list(projects)
        if permissions is not None:
            body["permissions"] = list(permissions)
        if default_project_id is not None:
            body["default_project_id"] = default_project_id
        if lifetime_days is not None:
            body["lifetime_days"] = lifetime_days
        return self._object("POST", self._org_path("keys"), json_body=body)

    def revoke_key(self, *, key_id: str) -> dict[str, object]:
        """Revoke a key and any keys that descend from it."""
        return self._object("DELETE", f"{self._org_path('keys')}/{_account_id(key_id)}")

    def get_organisation(self) -> AccountTypes.Organisation:
        """Read the organisation bound to this key."""
        return cast(AccountTypes.Organisation, self._object("GET", self._org_path()))

    def get_billing_status(self) -> AccountTypes.BillingStatus:
        """Read the organisation's balance and billing state."""
        return cast(
            AccountTypes.BillingStatus,
            self._object("GET", self._org_path("billing/status")),
        )

    def create_billing_portal_session(self) -> AccountTypes.BillingPortalSession:
        """Return a short-lived URL for the organisation's Stripe billing portal."""
        return cast(
            AccountTypes.BillingPortalSession,
            self._object("POST", self._org_path("billing/portal-session")),
        )

    def get_auto_top_up(self) -> AccountTypes.AutoTopUpSettings:
        """Read auto top-up settings and payment method availability."""
        return cast(
            AccountTypes.AutoTopUpSettings,
            self._object("GET", self._org_path("billing/auto-top-up")),
        )

    def list_credit_grants(self) -> list[AccountTypes.CreditGrant]:
        """List credit purchase grants."""
        return cast(
            list[AccountTypes.CreditGrant],
            self._array("GET", self._org_path("billing/grants")),
        )

    def list_ledger_entries(self, *, limit: int = 50) -> list[AccountTypes.LedgerEntry]:
        """List the most recent ledger entries."""
        return cast(
            list[AccountTypes.LedgerEntry],
            self._array(
                "GET", self._org_path("billing/ledger"), params={"limit": limit}
            ),
        )

    def get_purchase_options(self) -> AccountTypes.PurchaseOptions:
        """Read the account's current purchase offer."""
        return cast(
            AccountTypes.PurchaseOptions,
            self._object("GET", self._org_path("billing/purchase-options")),
        )

    def list_statements(self) -> list[AccountTypes.StatementSummary]:
        """List published billing statements."""
        return cast(
            list[AccountTypes.StatementSummary],
            self._array("GET", self._org_path("billing/statements")),
        )

    def get_statement(self, *, statement_id: str) -> AccountTypes.StatementDetail:
        """Read a published billing statement."""
        return cast(
            AccountTypes.StatementDetail,
            self._object(
                "GET",
                f"{self._org_path('billing/statements')}/{_account_id(statement_id)}",
            ),
        )

    def get_memory_search_stats(
        self, *, project_id: str | None = None, month: str | None = None
    ) -> AccountTypes.MemorySearchStats:
        """Read recorded API and MCP searches for 30 UTC dates or a month starting YYYY-MM-01."""
        params = {}
        if project_id is not None:
            params["project_id"] = _account_id(project_id)
        if month is not None:
            params["month"] = month
        return cast(
            AccountTypes.MemorySearchStats,
            self._object("GET", self._org_path("memory-search-stats"), params=params),
        )

    def get_spend_gate(self, *, deployment_id: str) -> AccountTypes.SpendGate:
        """Read dispatch admission and headroom for a deployment."""
        return cast(
            AccountTypes.SpendGate,
            self._object("GET", self._spend_safety_path(deployment_id) + "/gate"),
        )

    def get_spend_usage(self, *, deployment_id: str) -> AccountTypes.SpendUsage:
        """Read deployment spend, estimates and settlement adjustments."""
        return cast(
            AccountTypes.SpendUsage,
            self._object("GET", self._spend_safety_path(deployment_id) + "/usage"),
        )

    def list_processing_quotes(
        self, *, project_id: str, quote_id: str | None = None
    ) -> AccountTypes.ProcessingQuoteList:
        """List pending processing quotes or look up one exact quote."""
        requested_id = str(UUID(quote_id)) if quote_id is not None else None
        result = cast(
            AccountTypes.ProcessingQuoteList,
            self._object(
                "GET",
                self._project_path(project_id) + "/processing-quotes",
                params={"quote_id": requested_id} if requested_id is not None else None,
            ),
        )
        if requested_id is not None:
            result["quotes"] = [
                quote
                for quote in result["quotes"]
                if quote["quote_id"].lower() == requested_id
            ]
        return result

    def continue_processing_quote(
        self, *, project_id: str, quote_id: str, quote_digest: str
    ) -> AccountTypes.ProcessingQuote:
        """Continue processing using the digest of the quoted terms."""
        return cast(
            AccountTypes.ProcessingQuote,
            self._object(
                "POST",
                f"{self._project_path(project_id)}/processing-quotes/{_account_id(quote_id)}/continue",
                json_body={"quote_digest": quote_digest},
            ),
        )

    def create_mount_session(
        self, *, project_id: str, idempotency_key: str
    ) -> AccountTypes.MountSessionStart:
        """Open a mount session. Only the initial response contains the one-time ticket."""
        return cast(
            AccountTypes.MountSessionStart,
            self._object(
                "POST",
                self._org_path("mount-sessions"),
                json_body={
                    "project_id": project_id,
                    "idempotency_key": idempotency_key,
                },
            ),
        )

    def get_mount_session(self, *, session_id: str) -> AccountTypes.MountSession:
        """Read mount session metadata."""
        return cast(
            AccountTypes.MountSession,
            self._object(
                "GET", f"{self._org_path('mount-sessions')}/{_account_id(session_id)}"
            ),
        )

    def close_mount_session(self, *, session_id: str) -> AccountTypes.MountSession:
        """Close a mount session and return the revoked record."""
        return cast(
            AccountTypes.MountSession,
            self._object(
                "DELETE",
                f"{self._org_path('mount-sessions')}/{_account_id(session_id)}",
            ),
        )

    def revoke_self(self) -> None:
        """Revoke this bearer key and all of its descendants."""
        self._request("DELETE", "/v1/keys/self", no_content=True)

    def _spend_safety_path(self, deployment_id: str) -> str:
        return (
            f"{self._org_path('deployments')}/{_account_id(deployment_id)}/spend-safety"
        )

    def _project_path(self, project_id: str) -> str:
        """Address one project in the signed key's organisation."""
        return f"{self._org_path('projects')}/{_account_id(project_id)}"

    def _org_path(self, resource: str = "") -> str:
        """Use the organisation claim for routing. The issuer authorizes the call."""
        claims = self._connection.claims if self._connection else None
        if claims is None or not claims.org:
            raise AccountApiUnavailable(
                detail="this account call needs an organisation-bound signed key"
            )
        organisation = f"/v1/orgs/{_account_id(claims.org)}"
        return f"{organisation}/{resource}" if resource else organisation

    def _array(
        self, method: str, path: str, *, params: Mapping[str, str | int] | None = None
    ) -> list[object]:
        payload = self._request(method, path, params=params)
        if not isinstance(payload, list) or not all(
            isinstance(item, dict) for item in payload
        ):
            raise MemoryApiError(
                status_code=200,
                detail=f"{method} {path} did not return an array of objects",
            )
        return payload

    def _object(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json_body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, object]:
        """Check that the account endpoint returned a JSON object."""
        payload = self._request(
            method,
            path,
            params=params,
            json_body=json_body,
            idempotency_key=idempotency_key,
        )
        if not isinstance(payload, dict):
            raise MemoryApiError(
                status_code=200, detail=f"{method} {path} did not return an object"
            )
        return payload

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json_body: dict[str, object] | None = None,
        idempotency_key: str | None = None,
        no_content: bool = False,
    ) -> object:
        """Send the request to the signed key's issuer account endpoint."""
        base = self._base_url()
        assert self._connection is not None and self._connection.authorization
        headers = {
            "Authorization": self._connection.authorization,
            "Accept": "application/json",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        request = self._http.build_request(
            method,
            base.rstrip("/") + "/" + path.lstrip("/"),
            params=params,
            headers=headers,
            json=json_body,
        )
        try:
            response = send_same_origin(self._http, request)
        except httpx.HTTPError as error:
            raise _transport_failure(
                error, authorization=request.headers["Authorization"]
            ) from error
        if no_content and response.is_success:
            if response.status_code != 204:
                raise MemoryApiError(
                    status_code=response.status_code,
                    detail=f"{method} {path} did not return HTTP 204",
                )
            return None
        body = _response_json(response, method=method, path=path)
        if response.is_success:
            return body
        if response.status_code == 429:
            raise _rate_limited(response, body=body)
        raise _account_error(
            response, body=body, authorization=headers["Authorization"]
        )

    def _base_url(self) -> str:
        connection = self._connection
        if connection is None or connection.claims is None:
            raise AccountApiUnavailable(
                detail=(
                    "the account API needs a signed key from an issuer; this "
                    "client has none (a self-hosted engine has no account API)"
                )
            )
        metadata = fetch_issuer_metadata(connection.claims.iss, http=self._http)
        if not metadata.remember_account_endpoint:
            raise AccountApiUnavailable(
                detail=f"issuer {metadata.issuer} advertises no remember_account_endpoint"
            )
        try:
            endpoint = metadata.endpoint("remember_account_endpoint")
        except IssuerError as error:
            raise AccountApiUnavailable(detail=error.detail) from error
        if not same_origin(connection.claims.iss, endpoint):
            raise AccountApiUnavailable(
                detail="account endpoint must share the issuer origin"
            )
        return endpoint


def _account_id(value: str) -> str:
    """Encode an opaque account ID as a single non-traversing path segment."""
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or any(char in value for char in "/\\%")
    ):
        raise ValueError("an account id must be a single path segment")
    return quote(value, safe="")


def _project_idempotency_key(value: str | None) -> str:
    """Use the caller's retry key or generate a fresh key for this POST."""
    if value is None:
        return str(uuid4())
    if not (
        isinstance(value, str)
        and 1 <= len(value) <= 160
        and value.isascii()
        and value.isprintable()
        and value == value.strip()
    ):
        raise ValueError(
            "Idempotency-Key must be 1 to 160 printable ASCII characters with no surrounding spaces"
        )
    return value


def _looks_moved(response: httpx.Response, *, method: str, path: str) -> bool:
    """Check for a misdirected response after validating the reserved error."""
    if response.status_code not in {404, 421}:
        return False
    body = _response_json(response, method=method, path=path)
    return response.status_code == 421 or not (
        isinstance(body, dict) and "detail" in body
    )


def _transport_failure(error: httpx.HTTPError, *, authorization: str) -> MemoryApiError:
    """Keep the network cause while removing any echoed Authorization value."""
    detail = redact_diagnostic(str(error), secrets=(authorization,))
    return MemoryApiError(
        status_code=0,
        detail=detail,
        retryable=isinstance(
            error,
            (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError),
        ),
    )


def _response_json(response: httpx.Response, *, method: str, path: str) -> object:
    """Parse JSON and validate the reserved outage code before route decoding."""
    try:
        try:
            # The decoder accepts NaN and infinities. Envelope validation
            # rejects those values in the reserved error's typed fields.
            body = response.json()
        except ValueError as error:
            if type(error) is ValueError:
                # Inspect the envelope when an integer exceeded Python's
                # conversion limit, before applying an HTTP status fallback.
                body = response.json(parse_int=lambda _: None)
                _check_object_store_error(response, body=body)
            raise
    except RecursionError:
        # A parser depth failure must stop readiness polling even on a 5xx.
        raise MemoryApiError(
            status_code=response.status_code,
            detail=(
                f"{method} {path} returned invalid JSON"
                if response.is_success
                else "deployment API returned a malformed structured error"
            ),
        ) from None
    except ValueError as error:
        if response.is_success:
            raise MemoryApiError(
                status_code=response.status_code,
                detail=f"{method} {path} returned invalid JSON",
            ) from error
        return None
    _check_object_store_error(response, body=body)
    return body


def _check_object_store_error(response: httpx.Response, *, body: object) -> None:
    """Raise for any response carrying the reserved object-store outage code."""
    if not isinstance(body, dict):
        return
    detail = body.get("detail")
    code = "object_store_unavailable"
    fields = detail if isinstance(detail, dict) else {}
    if fields.get("code") != code and body.get("code") != code:
        return
    message = fields.get("message")
    retryable = fields.get("retryable")
    request_id = fields.get("request_id")
    if (
        response.status_code != 503
        or set(body) != {"detail"}
        or fields.get("code") != code
        or fields.keys() - {"code", "message", "retryable", "request_id"}
        or not isinstance(message, str)
        or not message
        or not isinstance(retryable, bool)
        or ("request_id" in fields and not isinstance(request_id, str))
    ):
        raise MemoryApiError(
            status_code=response.status_code,
            detail="deployment API returned a malformed structured error",
        )
    secrets = (response.request.headers.get("Authorization", ""),)
    raise MemoryApiError(
        status_code=503,
        detail=redact_diagnostic(message, secrets=secrets),
        code=code,
        retryable=retryable,
        request_id=redact_diagnostic(request_id, secrets=secrets)
        if request_id
        else request_id,
    )


def _rate_limited(response: httpx.Response, *, body: object) -> RateLimited:
    """The typed ``429``: admission code, message, and ``Retry-After``."""
    code: str | None = None
    detail = "rate limited"
    envelope = body.get("detail") if isinstance(body, dict) else None
    if isinstance(envelope, dict):
        if isinstance(envelope.get("code"), str):
            code = envelope["code"]
        detail = str(envelope.get("message") or code or detail)
    elif isinstance(envelope, str):
        detail = envelope
    secrets = (response.request.headers.get("Authorization", ""),)
    return RateLimited(
        detail=redact_diagnostic(detail, secrets=secrets),
        code=code,
        retry_after=_retry_after(response),
    )


def _account_error(
    response: httpx.Response, *, body: object, authorization: str
) -> MemoryApiError:
    """Keep the issuer's code and any owner instructions, with credentials redacted."""
    envelope = body.get("detail") if isinstance(body, dict) else None
    fields = envelope if isinstance(envelope, dict) else {}
    secrets = (authorization,)
    code = fields.get("code")
    if envelope == "owner_only" and response.status_code == 403:
        code = envelope
    if isinstance(envelope, dict):
        detail = str(envelope.get("message") or code or envelope)
    elif isinstance(envelope, list):
        detail = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    else:
        detail = response.text if envelope is None else str(envelope)
    detail = redact_diagnostic(detail, secrets=secrets)
    if response.status_code == 403 and code == "agent_permission_disabled":
        action = fields.get("action")
        settings_url = fields.get("settings_url")
        return AgentPermissionDisabled(
            detail=detail,
            action=redact_diagnostic(action, secrets=secrets)
            if isinstance(action, str)
            else None,
            settings_url=redact_diagnostic(settings_url, secrets=secrets)
            if isinstance(settings_url, str)
            else None,
        )
    return MemoryApiError(
        status_code=response.status_code,
        detail=detail,
        code=redact_diagnostic(code, secrets=secrets)
        if isinstance(code, str)
        else None,
    )


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds from ``Retry-After``, when the server sent a usable one."""
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        # HTTP-date form; the caller's own backoff is better than a bad guess.
        return None
