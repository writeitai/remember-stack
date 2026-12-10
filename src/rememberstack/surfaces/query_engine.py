"""The zero-LLM query engine (retrieval §2-§3): resolve, lookup, search, hydrate.

The one correctness rule is D48: ranked PostgreSQL P1 statements nominate only
through the invariant-bearing authority joins, and every returned record then
passes by-ID hydration against the live spine. A superseded fact can never be
served as current, and hydration rejects are counted in
`dropped_by_hydration` so results are honest about their denominator. No
primitive calls an LLM; reads never trigger anything.
"""

import base64
import binascii
from collections import Counter
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import AbstractContextManager
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from datetime import UTC
from functools import wraps
from itertools import batched
import json
import logging
import math
from time import monotonic
from typing import Any
from typing import cast
from typing import Final
from typing import Literal
from typing import TYPE_CHECKING
import unicodedata
from uuid import UUID

from sqlalchemy import text
from sqlalchemy import TextClause
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from remember.models import HistoryReadTime
from remember.retrieval import ContextRetrievalBudget
from remember.retrieval import DEFAULT_CONTEXT_CANDIDATES
from remember.retrieval import DEFAULT_CONTEXT_K
from remember.retrieval import DEFAULT_RETRIEVAL_DATABASE_BUDGET_SECONDS
from remember.retrieval import MAX_CONTEXT_K
from remember.retrieval import MAX_RETRIEVAL_DATABASE_BUDGET_SECONDS
from rememberstack.core.cursor_scope import assert_cursor_scope
from rememberstack.core.cursor_scope import cursor_scope_hash
from rememberstack.core.document_filters import any_live_document_matches
from rememberstack.core.document_filters import archived_lineage_hidden
from rememberstack.core.document_filters import claim_selected_matching
from rememberstack.core.document_filters import fact_supported_matching
from rememberstack.core.document_filters import is_empty
from rememberstack.core.document_filters import live_version_matches
from rememberstack.core.document_filters import matching_occurrence_exists
from rememberstack.core.embedding_input_policy import EMBEDDING_INPUT_POLICY_VERSION
from rememberstack.core.ranking import DEFAULT_RRF_K
from rememberstack.core.ranking import reciprocal_rank_fusion
from rememberstack.core.ranking import rerank_by_signal
from rememberstack.core.ranking import rerank_by_weighted_signals
from rememberstack.core.temporal import inclusive_request
from rememberstack.core.text_scope import claim_in_scope
from rememberstack.core.text_scope import claim_selected
from rememberstack.core.text_scope import fact_in_scope
from rememberstack.core.text_scope import fact_in_scope_by_kind
from rememberstack.core.text_scope import lineage_periodised
from rememberstack.core.text_scope import TextScope
from rememberstack.core.text_scope import version_selected
from rememberstack.core.text_scope import WINDOW_SQL
from rememberstack.model import ADJACENT_CHUNKS_MAX_WINDOW
from rememberstack.model import ADJACENT_CHUNKS_MIN_WINDOW
from rememberstack.model import AggregateBucket
from rememberstack.model import AggregateReport
from rememberstack.model import AtTemporalScope
from rememberstack.model import ChangeRecord
from rememberstack.model import ChunkEvidenceResult
from rememberstack.model import ClaimOccurrence
from rememberstack.model import CoMember
from rememberstack.model import Contradiction
from rememberstack.model import current_temporal_scope
from rememberstack.model import CurrentTemporalScope
from rememberstack.model import EmbeddingRequest
from rememberstack.model import EntityCandidate
from rememberstack.model import Envelope
from rememberstack.model import EvidenceResult
from rememberstack.model import EvidenceTotal
from rememberstack.model import FactEvidence
from rememberstack.model import FactResult
from rememberstack.model import FactSupport
from rememberstack.model import Freshness
from rememberstack.model import Grain
from rememberstack.model import GraphNode
from rememberstack.model import HistoryTemporalScope
from rememberstack.model import Negative
from rememberstack.model import NegativeKind
from rememberstack.model import OverlapTemporalScope
from rememberstack.model import PageRef
from rememberstack.model import ProviderCallError
from rememberstack.model import RankedItem
from rememberstack.model import ResolutionThresholds
from rememberstack.model import ResolverConfig
from rememberstack.model import ScanRow
from rememberstack.model import ScopePending
from rememberstack.model import SourceRecord
from rememberstack.model import TranscriptEntry
from rememberstack.model import Truncation
from rememberstack.model import Validity
from rememberstack.model.assured_operations import AtFactTime
from rememberstack.model.assured_operations import CurrentFactTime
from rememberstack.model.assured_operations import FactTime
from rememberstack.model.assured_operations import HistoryFactTime
from rememberstack.model.assured_operations import OverlapFactTime
from rememberstack.model.claims import EvidenceSpan
from rememberstack.model.client import DocumentSearchFilters
from rememberstack.model.client import EffectiveInterval
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.client import ReadTime
from rememberstack.model.envelope import SCOPE_PENDING_MAX_DOC_IDS
from rememberstack.model.fact_windows import FactWindow
from rememberstack.model.fact_windows import TemporalMatch
from rememberstack.model.processing_layers import LayerAdmission
from rememberstack.ports.model_provider import ModelProviderPort
from rememberstack.ports.p1_index import ClaimVectorLookupPort
from rememberstack.ports.p1_index import merge_accounts
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS
from rememberstack.ports.p1_index import P1EntityScopeTooBroadError
from rememberstack.ports.p1_index import P1Nomination
from rememberstack.ports.p1_index import P1SearchAccount
from rememberstack.ports.p1_index import P1SearchIds
from rememberstack.ports.p1_index import P1SearchPort
from rememberstack.ports.p1_index import P1SearchResult
from rememberstack.ports.p1_index import P1SearchUnavailableError
from rememberstack.ports.p1_index import P1Termination
from rememberstack.ports.p1_index import search_account
from rememberstack.ports.postgres_read import PostgresReadPoolPort
from rememberstack.spine.effective_time import belief_watermark
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.lifecycle import REVIEW_MOOT_SQL
from rememberstack.spine.processing_layers import admit_layers_on
from rememberstack.spine.retrieval_eligibility import candidate_mention_coverage_ctes
from rememberstack.spine.retrieval_eligibility import fact_eligibility_ctes
from rememberstack.spine.retrieval_eligibility import SURVIVOR_SCOPE_BODY
from rememberstack.spine.surface_cost import current_surface_scope
from rememberstack.spine.surface_cost import open_surface_scope
from rememberstack.spine.surface_cost import SqlSurfaceCostRecorder
from rememberstack.spine.surface_cost import SurfaceCallSite
from rememberstack.spine.surface_cost import SurfaceCostKind
from rememberstack.spine.surface_cost import SurfaceCostOutcome
from rememberstack.spine.tags import resolve_filter_tags_on
from rememberstack.surfaces.graph_queries import GraphBusyError
from rememberstack.surfaces.graph_queries import GraphHydrationError

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from rememberstack.surfaces.graph_queries import GraphQueries

DEFAULT_DELTA_LIMIT = 500
"""How many change-feed rows one `delta` page returns before truncating —
a starting point to measure, not a committed constant (retrieval §13)."""

DEFAULT_LOOKUP_BROWSE_LIMIT = 50
"""Default page size for filter-only relation/observation browse (D154)."""

MAX_LOOKUP_BROWSE_LIMIT = 200
"""Maximum page size for filter-only relation/observation browse (D154)."""

DEFAULT_TRANSCRIPT_LIMIT = 40
"""How many decision-history rows one `transcript` returns before truncating
— recent-first. A starting point to measure, not a committed constant: long
entity resolution logs (hundreds of mention rows) must not blow a reader
context, and S18 forbids silent caps, so the envelope always signals when
this bound applies."""

DEFAULT_SCAN_BATCH = 1_000
"""How many rows the batch `scan` cursor fetches per round-trip."""

CONTRADICTION_COMEMBER_CAP = 25
"""How many co-members a contradiction block returns inline before it caps
(S23 / D154). Typical groups are 2–3 sides, so the cap is rarely reached — but
when it is, the block still carries group_id/returned/total, never a one-sided
answer. Paging co-members is out of scope. WP-5.6 measured this starting cap
below its explicit 16 KiB inline-envelope budget; that budget is an operating
target, not a protocol limit."""

RESOLVE_CONTEXT_LIMIT: Final = 8
"""Maximum focal entities in WP-5.6's bounded S51 context tie-break."""

QUERY_RESOLVE_TRIGRAM_FLOOR: Final = float(
    ResolverConfig.model_fields["trigram_floor"].default
)
"""Shipped T1 recall floor. The write path constructs ResolverConfig with these defaults."""

QUERY_RESOLVE_CANDIDATE_LIMIT: Final = int(
    ResolverConfig.model_fields["blocking_limit"].default
)
"""Shipped blocking width. Query resolve discloses this cap instead of hiding it."""

QUERY_RESOLVE_T3_FLOOR: Final = float(
    ResolutionThresholds.model_fields["t3_reject"].default
)
"""Shipped T3 reject band. Scores at or below it are not query candidates."""


@dataclass(frozen=True, slots=True)
class _ResolveHit:
    """One current survivor a query-time tier is willing to show."""

    entity_id: UUID
    canonical_name: str
    tier: str
    score: float


INTERACTIVE_HYDRATION_BATCH_SIZE: Final = 256
"""Maximum ids in one WP-5.6-measured Postgres confirmation hop."""

BOUNDED_SEMANTIC_CANDIDATES: Final = 400
"""Maximum Postgres-filtered claim ids read from P1 for a semantic rerank.

This is candidate work, not the returned evidence budget: every bounded Batch B
composition returns at most 50 evidence records. Four hundred matches the existing
interactive nomination ceiling and keeps hub-entity/time-window vector reads
bounded without ever nominating globally and filtering afterward.
"""

FACTS_CONTEXT_CONFIRMATION_BATCH_SIZE: Final = 30
"""Maximum fact nominations confirmed by PostgreSQL in one interactive query."""

FACTS_CONTEXT_CONFIRMATION_MIN_BATCH_SIZE: Final = 16
"""Minimum confirmation batch for small result counts, within the 30-row cap."""


FACTS_CONTEXT_PROFILE_ENTITY_K: Final = 20
"""Maximum profile-text entity nominations used to rescue enumerative queries."""

DEFAULT_FACTS_CONTEXT_HOPS: Final = 1
"""Ordinary D97 neighborhood depth; named graph recipes may still ask for two."""

CONTEXT_ENTITY_LIMIT: Final = 20
"""Maximum explicit survivor anchors on a context operation."""

_EVIDENCE_STANCES: Final = ("supports", "contradicts")
"""Stable two-stance order for selection and exact-total disclosure."""

_RERANK_SIGNALS = {"graph_distance": True, "evidence_count": False}
"""The inspectable rerank signals and whether each sorts ascending: nearer
the focal entity wins (ascending), more corroboration wins (descending)."""

_BOUNDED_AGGREGATE_FORMS = frozenset(
    {"group_by_predicate", "group_by_object", "delta_top_entities", "predicate_absence"}
)
"""The aggregate forms that take a `limit` and so must disclose truncation.
`count` and `timeline` are naturally bounded (one row / one row per year)."""


def _encode_lookup_cursor(
    *, scope_hash: str, evaluated_at: datetime, ingested_at: datetime, fact_id: UUID
) -> str:
    """Pack a browse-lookup keyset position with its pinned belief instant."""
    raw = json.dumps(
        {
            "v": 1,
            "s": scope_hash,
            "e": evaluated_at.isoformat(),
            "a": ingested_at.isoformat(),
            "i": str(fact_id),
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_lookup_cursor(
    token: str | None, *, scope_hash: str
) -> tuple[datetime, tuple[datetime, UUID] | None]:
    """Unpack a browse-lookup cursor, or raise when it is malformed."""
    if token is None:
        return datetime.now(tz=UTC), None
    padding = "=" * (-len(token) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(token + padding).decode())
        if int(payload["v"]) != 1:
            raise ValueError("bad version")
        evaluated_at = datetime.fromisoformat(payload["e"])
        ingested_at = datetime.fromisoformat(payload["a"])
        fact_id = UUID(str(payload["i"]))
        payload_scope = payload["s"]
    except (
        ValueError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
        binascii.Error,
    ) as error:
        raise ValueError(f"invalid lookup cursor: {token!r}") from error
    if evaluated_at.tzinfo is None or ingested_at.tzinfo is None:
        raise ValueError(f"invalid lookup cursor: {token!r}")
    assert_cursor_scope(payload_scope=payload_scope, expected_scope=scope_hash)
    return evaluated_at, (ingested_at, fact_id)


def _lookup_relations_scope_hash(
    *,
    deployment_id: UUID,
    subject_entity_id: UUID | None,
    predicate: str | None,
    object_entity_id: UUID | None,
    valid_at: datetime | None,
) -> str:
    """Scope of a relations browse listing (filters that define membership)."""
    return cursor_scope_hash(
        {
            "subject_entity_id": None
            if subject_entity_id is None
            else str(subject_entity_id),
            "predicate": predicate,
            "object_entity_id": None
            if object_entity_id is None
            else str(object_entity_id),
            "valid_at": None if valid_at is None else valid_at.isoformat(),
        },
        deployment_id=deployment_id,
    )


def _lookup_observations_scope_hash(
    *, deployment_id: UUID, entity_id: UUID, valid_at: datetime | None
) -> str:
    """Scope of an observations browse listing."""
    return cursor_scope_hash(
        {
            "entity_id": str(entity_id),
            "valid_at": None if valid_at is None else valid_at.isoformat(),
        },
        deployment_id=deployment_id,
    )


def _encode_feed_cursor(*, at: datetime, item_id: UUID) -> str:
    """Pack a delta feed position into one opaque, resumable token."""
    raw = f"{at.isoformat()}|{item_id}".encode()
    return base64.urlsafe_b64encode(raw).decode()


def _decode_feed_cursor(token: str | None) -> tuple[datetime, UUID] | None:
    """Unpack a feed cursor into (at, id), or None when there is no cursor."""
    if token is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        at_text, id_text = raw.rsplit("|", 1)
        return (datetime.fromisoformat(at_text), UUID(id_text))
    except (ValueError, binascii.Error) as error:
        raise ValueError(f"invalid delta cursor: {token!r}") from error


def _with_surface[**P, T](
    surface: SurfaceCostKind,
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Open a D91 request scope around a public QueryEngine method."""

    def decorator(method: Callable[P, T]) -> Callable[P, T]:
        @wraps(method)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
            with open_surface_scope(surface=surface):
                return method(*args, **kwargs)

        return wrapped

    return decorator


def _requires_layer[**P](
    layer: ProcessingLayer,
) -> Callable[[Callable[P, Envelope]], Callable[P, Envelope]]:
    """Gate a single-layer read on the deployment's processing layers (D143 §7.2).

    A layer the deployment does not serve is ``LayerUnavailableError`` before
    any read; an empty answer while the layer is still being backfilled is a
    ``boundary``, never ``known_empty``. A deployment that serves the layer
    fully gets the method's own envelope unchanged.
    """

    def decorator(method: Callable[P, Envelope]) -> Callable[P, Envelope]:
        @wraps(method)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> Envelope:
            engine = cast("QueryEngine", args[0])
            admission = engine.layer_admission(
                deployment_id=cast(UUID, kwargs["deployment_id"]),
                channels=frozenset({layer}),
            )
            return disclose_layers(
                envelope=method(*args, **kwargs), admission=admission
            )

        return wrapped

    return decorator


def unconsulted_layer_envelope(
    *,
    grain: Grain,
    time: FactTime | None,
    evaluated_at: datetime,
    layers: frozenset[ProcessingLayer],
) -> Envelope:
    """The synthetic ``combined_context`` child none of whose channels is admitted.

    D143 §7.3: an empty envelope of the child's grain, with the temporal scope
    its direct operation would report, the bundle's freshness, no truncation
    and a ``boundary`` naming the layers that were not consulted.
    """
    names = ", ".join(sorted(layer.value for layer in layers))
    if grain is Grain.FACT:
        return _facts_context_graph_boundary(
            time=time or CurrentFactTime(),
            evaluated_at=evaluated_at,
            explanation=(
                f"the {names} layer was not consulted: this deployment does not"
                " process it, or the request excluded it"
            ),
            workaround="answer from claims_and_sources_context",
        )
    return _envelope(
        grain=Grain.EVIDENCE,
        temporal_scope=_text_temporal_scope(
            scope=TextScope.of(time=time, evaluated_at=evaluated_at)
        ),
        freshness=_freshness(at=evaluated_at),
        negative=Negative(
            kind=NegativeKind.BOUNDARY,
            explanation=(
                f"the {names} layers were not consulted: this deployment does not"
                " process them, or the request excluded them"
            ),
            workaround="answer from facts_context",
        ),
    )


_EVIDENCE_LAYERS: Final = frozenset({ProcessingLayer.SOURCES, ProcessingLayer.CLAIMS})
"""The channels of the claims-and-sources operation (D143 §7.2)."""

_FACTS_ONLY: Final = frozenset({ProcessingLayer.FACTS})
"""The mandatory dependency of an entity-scoped read."""


def disclose_layers(*, envelope: Envelope, admission: LayerAdmission) -> Envelope:
    """Turn an empty ``known_empty`` answer into a ``boundary`` when a layer was
    not consulted or is still being backfilled (D143 §7.3)."""
    if admission.complete or envelope.negative is None:
        return envelope
    if envelope.negative.kind is not NegativeKind.KNOWN_EMPTY:
        return envelope
    return envelope.model_copy(
        update={
            "negative": Negative(
                kind=NegativeKind.BOUNDARY,
                explanation=f"nothing found, but {admission.boundary_explanation()}",
                workaround=(
                    "check GET /processing-layers; retry once the backfill finishes,"
                    " or widen the layers selection"
                ),
            )
        }
    )


def _with_fact_snapshot[**P](method: Callable[P, Envelope]) -> Callable[P, Envelope]:
    """Run the default compound recipe in one bounded PostgreSQL snapshot."""

    @wraps(method)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> Envelope:
        engine = cast("QueryEngine", args[0])
        call_kwargs = cast(dict[str, Any], dict(kwargs))
        evaluation = cast(
            datetime | None, call_kwargs.get("evaluated_at")
        ) or datetime.now(UTC)
        selected_time = (
            cast(FactTime | None, call_kwargs.get("time")) or CurrentFactTime()
        )
        deadline = monotonic() + engine.database_budget_seconds
        call_kwargs["evaluated_at"] = evaluation
        call_kwargs["_database_deadline"] = deadline
        try:
            with engine._fact_snapshot(
                deadline=deadline, evaluated_at=evaluation
            ) as connection:
                call_kwargs["_snapshot_connection"] = connection
                return method(*args, **call_kwargs)
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            _report_query_read_failure(error=error)
            return _facts_context_graph_boundary(
                time=selected_time,
                evaluated_at=evaluation,
                explanation=(
                    "the fact authority could not open one common snapshot inside"
                    " the operation budget"
                ),
                workaround="retry the bounded fact-context operation",
            )

    return wrapped


class QueryEngine:
    """The typed read path over one deployment's spine and P1 indexes."""

    def __init__(
        self,
        *,
        engine: Engine,
        search_index: P1SearchPort,
        model_provider: ModelProviderPort,
        embedding_model: str,
        batch_engine: Engine | None = None,
        fact_read_pool: PostgresReadPoolPort | None = None,
        surface_cost: SqlSurfaceCostRecorder | None = None,
        database_budget_seconds: float = DEFAULT_RETRIEVAL_DATABASE_BUDGET_SECONDS,
    ) -> None:
        """Bind the engine to the spine, the P1 indexes, and the embedder.

        Embedding a query string is not an LLM call (retrieval §3): the
        provider's embed endpoint is the semantic channel's entry.

        `batch_engine` is the SEPARATE resource pool the batch surface uses
        (retrieval §9): `scan`'s streaming exports run against it so a large
        export can never starve the interactive connection pool. It defaults
        to the interactive engine — correct for a single-pool deployment —
        but a deployment that wants isolation passes a second engine bound
        to its own connection pool.

        `fact_read_pool` is the shared bounded admission authority for D97's
        P1 nomination and fact confirmation. The stock profile supplies a
        dedicated no-overflow engine. Other compositions may omit it only when
        they do not expose `facts_context`; that operation fails closed rather
        than opening an unbounded connection.

        `database_budget_seconds` is one finite, positive wall-clock budget
        shared by admission and every nested PostgreSQL read in an operation.
        It belongs to this engine instance; changing it never reprocesses data.
        """
        if (
            not math.isfinite(database_budget_seconds)
            or not 0 < database_budget_seconds <= MAX_RETRIEVAL_DATABASE_BUDGET_SECONDS
        ):
            raise ValueError(
                "database_budget_seconds must be finite and positive, at most 3600 seconds"
            )
        self._database_budget_seconds = database_budget_seconds
        self._engine = engine
        self._search_index = search_index
        self._claim_vector_index = (
            search_index if isinstance(search_index, ClaimVectorLookupPort) else None
        )
        self._model_provider = model_provider
        self._embedding_model = embedding_model
        # Active D80 generation pointer for this query surface (library single-
        # tenant / deployment-scoped binding). Search and hydration prefer
        # rows under this pair so dual-generation cutover stays coherent.
        self._policy_generation = EMBEDDING_INPUT_POLICY_VERSION
        self._embedder_generation = embedding_model
        self._batch_engine = batch_engine or engine
        self._fact_read_pool = fact_read_pool
        self._surface_cost = surface_cost

    @property
    def database_budget_seconds(self) -> float:
        """Return this engine instance's operation-wide PostgreSQL deadline budget."""
        return self._database_budget_seconds

    @contextmanager
    def _fact_connection(
        self, *, deadline: float, isolation_level: str | None = None
    ) -> Iterator[Connection]:
        """Open one fact read through bounded admission when it is configured."""
        if self._fact_read_pool is not None:
            with self._fact_read_pool.connect(
                deadline=deadline, isolation_level=isolation_level
            ) as connection:
                yield connection
            return
        raise SQLAlchemyTimeoutError(
            "bounded fact-context PostgreSQL read admission is not configured"
        )

    @contextmanager
    def _ranked_read_context(self) -> Iterator[None]:
        """Hold one read-only repeatable-read P1 snapshot for an operation.

        D142 §8.2: every P1 nomination, continuation and confirmation of one
        operation reads the same database state through the shared retrieval
        pool. Without a pool (test doubles) each call reads its own snapshot.
        """
        snapshot = cast(
            Callable[..., AbstractContextManager[Connection]] | None,
            getattr(self._fact_read_pool, "snapshot", None),
        )
        in_snapshot = getattr(self._fact_read_pool, "in_snapshot", None)
        if not callable(snapshot) or (callable(in_snapshot) and in_snapshot()):
            yield  # no pool, or an enclosing operation already holds the snapshot
            return
        with snapshot(deadline=monotonic() + self.database_budget_seconds):
            yield

    @contextmanager
    def _operation(self, *, evaluated_at: datetime | None) -> Iterator[datetime]:
        """Own one ranked operation's context; yield its pinned instant.

        D142 §8.2 (review r1 P1-3, P1-4): readiness, nomination, confirmation,
        hydration and pending/freshness reads of one operation share one
        read-only REPEATABLE READ snapshot, one deadline and one authority
        instant. An enclosing operation's context is joined, not nested.
        """
        pool = self._fact_read_pool
        current = pool.operation() if pool is not None else None
        if current is not None:
            yield current.evaluated_at
            return
        if pool is None:
            yield evaluated_at or datetime.now(UTC)
            return
        with pool.snapshot(
            deadline=monotonic() + self.database_budget_seconds,
            evaluated_at=evaluated_at,
        ):
            operation = pool.operation()
            yield (
                operation.evaluated_at
                if operation
                else (evaluated_at or datetime.now(UTC))
            )

    @contextmanager
    def _read(self) -> Iterator[Connection]:
        """The operation's snapshot connection, else a fresh read connection."""
        pool = self._fact_read_pool
        if pool is not None and pool.operation() is not None:
            with pool.connect(deadline=None) as connection:
                yield connection
            return
        with self._engine.connect() as connection:
            yield connection

    @contextmanager
    def _consistent_read(self) -> Iterator[Connection]:
        """A multi-statement read on one snapshot: the operation's, else its own."""
        pool = self._fact_read_pool
        if pool is not None and pool.operation() is not None:
            with pool.connect(deadline=None) as connection:
                yield connection
            return
        with self._engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            yield connection

    @contextmanager
    def _fact_snapshot(
        self, *, deadline: float, evaluated_at: datetime | None = None
    ) -> Iterator[Connection]:
        """Open the common read-only repeatable-read cut for a compound recipe."""
        if self._fact_read_pool is None:
            raise SQLAlchemyTimeoutError(
                "bounded fact-context PostgreSQL read admission is not configured"
            )
        snapshot = cast(
            Callable[..., AbstractContextManager[Connection]] | None,
            getattr(self._fact_read_pool, "snapshot", None),
        )
        if callable(snapshot):
            with snapshot(deadline=deadline, evaluated_at=evaluated_at) as connection:
                yield cast(Connection, connection)
            return
        with self._fact_connection(
            deadline=deadline, isolation_level="REPEATABLE READ"
        ) as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            connection.exec_driver_sql("SELECT 1")
            yield connection

    def _resolve_documents(
        self, *, deployment_id: UUID, documents: DocumentSearchFilters | None
    ) -> DocumentSearchFilters | None:
        """Resolve the filter's D156 tags to ids, refusing unknown tags first."""
        if documents is None or documents.tags is None:
            return documents
        with self._read() as connection:
            return resolve_filter_tags_on(
                connection=connection, deployment_id=deployment_id, filters=documents
            )

    def _empty_explanation(
        self,
        *,
        deployment_id: UUID,
        documents: DocumentSearchFilters | None,
        empty: bool,
        unfiltered: str,
    ) -> str:
        """The ``known_empty`` explanation of a completed read (D156 §4.5).

        Only a completed, empty, filtered read asks whether any live document
        matches the filter, so it can say which of the two cases occurred;
        every other read keeps its ordinary explanation and costs nothing.
        """
        if not empty or documents is None:
            return unfiltered
        statement, parameters = any_live_document_matches(
            filters=documents, prefix="documents_"
        )
        with self._read() as connection:
            matched = connection.execute(
                text(statement), {"deployment_id": deployment_id, **parameters}
            ).scalar_one()
        if matched:
            return (
                f"{unfiltered}: live documents match the documents filter,"
                " but none of them says anything relevant"
            )
        return f"{unfiltered}: no live document matches the documents filter"

    def _touched_pending(
        self,
        *,
        deployment_id: UUID,
        scope: TextScope,
        query: str,
        documents: DocumentSearchFilters | None,
        probes: tuple[
            tuple[Literal["chunk", "claim"], Literal["semantic", "bm25"], int], ...
        ],
        entity_ids: tuple[UUID, ...] = (),
    ) -> tuple[UUID, ...]:
        """Pending lineages the query reaches although their text is excluded (§3.7).

        The scope drops a version that is in force but not ready before the
        ranked cut, so an empty answer alone cannot tell "nothing is in force"
        from "the in-force text is still processing". When (and only when)
        some lineage has such a version for the window — a small set, read
        through a partial index — each of the request's own nominations
        (``probes``: grain, channel and k, exactly as the request ranked) is
        run once more over just those lineages' readable editions. A pending
        lineage is reported when its text would have made that nomination's
        top k: its score is at least the k-th score of the real nomination
        (any score when the real one returned fewer than k), and a lexical hit
        is a real term match. Semantic probes reuse the request's query
        embedding. The probe only names lineages; its hits never enter the
        answer or its top-k.
        """
        index = self._search_index
        methods = {
            ("chunk", "semantic"): "search_chunks_scored",
            ("chunk", "bm25"): "search_chunks_lexical_scored",
            ("claim", "semantic"): "search_claims_scored",
            ("claim", "bm25"): "search_claims_lexical_scored",
        }
        if not any(
            callable(getattr(index, methods[(grain, channel)], None))
            for grain, channel, _ in probes
        ):
            return ()  # an index without scores cannot rank a probe
        # Review r1 P1-8: explicit document restrictions apply before the cap,
        # and one row past it marks the enumeration (and so the answer)
        # incomplete even when no enumerated lineage is touched.
        with self._read() as connection:
            candidates = tuple(
                connection.execute(
                    _PENDING_IN_FORCE,
                    {
                        "deployment_id": deployment_id,
                        "limit": SCOPE_PENDING_PROBE_LINEAGES + 1,
                        "pending_doc_ids": [str(item) for item in documents.doc_ids]
                        if documents is not None and documents.doc_ids
                        else None,
                        **scope.parameters(),
                    },
                ).scalars()
            )
        enumerated = len(candidates) <= SCOPE_PENDING_PROBE_LINEAGES
        candidates = candidates[:SCOPE_PENDING_PROBE_LINEAGES]
        if not candidates:
            return _Touched((), complete=enumerated)
        testimony = getattr(index, "nominate_testimony_scored", None)
        if entity_ids and callable(testimony):
            touched_by_testimony = self._touched_by_testimony(
                deployment_id=deployment_id,
                scope=scope,
                query=query,
                probes=probes,
                entity_ids=entity_ids,
                candidates=candidates,
                testimony=testimony,
                documents=documents,
            )
            return _Touched(
                touched_by_testimony,
                complete=enumerated and _touched_complete(touched_by_testimony),
            )
        restricted = (documents or DocumentSearchFilters()).model_copy(
            update={"doc_ids": candidates}
        )
        readable = TextScope.of(time=HistoryReadTime(), evaluated_at=scope.evaluated_at)
        touched: dict[UUID, None] = {}
        complete = enumerated
        for grain, channel, k in probes:
            method = getattr(index, methods[(grain, channel)], None)
            if not callable(method):
                continue
            arguments: dict[str, Any] = {
                "deployment_id": str(deployment_id),
                "k": k,
                "entity_ids": tuple(str(entity) for entity in entity_ids),
            }
            if grain == "claim":
                arguments["current_only"] = True
            else:
                arguments["policy_generation"] = self._policy_generation
                arguments["embedder_generation"] = self._embedder_generation
            if channel == "semantic":
                arguments["vector"] = self._embed(
                    query=query,
                    call_site=(
                        SurfaceCallSite.SEARCH_CLAIMS
                        if grain == "claim"
                        else SurfaceCallSite.SEARCH_CHUNKS
                    ),
                    deployment_id=deployment_id,
                )
            else:
                arguments["query"] = query
            answered = cast(
                tuple[P1Nomination, ...],
                method(**arguments, documents=documents, time=scope),
            )
            probed = cast(
                tuple[P1Nomination, ...],
                method(**arguments, documents=restricted, time=readable),
            )
            complete = (
                complete
                and search_account(answered).termination.complete
                and search_account(probed).termination.complete
            )
            floor = answered[-1].score if len(answered) >= k else None
            hits = [
                item.item_id
                for item in probed
                if (channel != "bm25" or item.score > 0)
                and (floor is None or item.score >= floor)
            ]
            if not hits:
                continue
            with self._read() as connection:
                for doc_id in connection.execute(
                    _PENDING_CLAIM_DOCS if grain == "claim" else _PENDING_ITEM_DOCS,
                    {"deployment_id": deployment_id, "ids": hits},
                ).scalars():
                    touched[doc_id] = None
        return _Touched(touched, complete=complete)

    def _touched_by_testimony(
        self,
        *,
        deployment_id: UUID,
        scope: TextScope,
        query: str,
        probes: tuple[
            tuple[Literal["chunk", "claim"], Literal["semantic", "bm25"], int], ...
        ],
        entity_ids: tuple[UUID, ...],
        candidates: tuple[UUID, ...],
        testimony: Callable[..., object],
        documents: DocumentSearchFilters | None = None,
    ) -> tuple[UUID, ...]:
        """The entity-scoped form of the §3.7 probe: replay the real nomination.

        An entity-filtered context nominates through
        ``nominate_testimony_scored`` (mentions across versions, survivor
        resolution, coverage-first ranking). The probe runs that same
        nomination, at the same k and scope, with its candidate set widened
        to the pending lineages' readable editions; any of their items in the
        result would have made the real cut. One code path, so the probe
        cannot drift from what the request ranked.
        """
        pending = tuple(str(doc_id) for doc_id in candidates)
        touched: dict[UUID, None] = {}
        complete = True
        for grain, channel, k in probes:
            arguments: dict[str, Any] = {
                "deployment_id": str(deployment_id),
                "grain": grain,
                "channel": channel,
                "k": k,
                "entity_ids": tuple(str(entity) for entity in entity_ids),
                "time": scope,
                "pending_doc_ids": pending,
            }
            if documents is not None:
                arguments["documents"] = documents
            if channel == "semantic":
                arguments["vector"] = self._embed(
                    query=query,
                    call_site=(
                        SurfaceCallSite.CLAIMS_AND_SOURCES_CLAIMS
                        if grain == "claim"
                        else SurfaceCallSite.CLAIMS_AND_SOURCES_CHUNKS
                    ),
                    deployment_id=deployment_id,
                )
            else:
                arguments["query"] = query
            replayed = cast(tuple[P1Nomination, ...], testimony(**arguments))
            complete = complete and search_account(replayed).termination.complete
            hits = [item.item_id for item in replayed]
            if not hits:
                continue
            with self._read() as connection:
                for doc_id in connection.execute(
                    _PENDING_CLAIM_DOCS if grain == "claim" else _PENDING_ITEM_DOCS,
                    {"deployment_id": deployment_id, "ids": hits},
                ).scalars():
                    if doc_id in candidates:
                        touched[doc_id] = None
        return _Touched(touched, complete=complete)

    def _scoped_freshness(
        self,
        *,
        deployment_id: UUID,
        scope: TextScope,
        doc_ids: Sequence[UUID],
        pending_complete: bool = True,
    ) -> Freshness:
        """Freshness of a time-scoped read, with its pending lineages (§3.7).

        ``pending_complete`` (D142 §8.6) is false when a probe stopped on a
        bound; the reported count is then a lower bound.
        """
        if not doc_ids and pending_complete:
            return _freshness()
        with self._read() as connection:
            pending = _scope_pending(
                connection=connection,
                deployment_id=deployment_id,
                scope=scope,
                doc_ids=doc_ids,
                complete=pending_complete,
            )
        return _freshness(scope_pending=pending)

    def layer_admission(
        self,
        *,
        deployment_id: UUID,
        channels: frozenset[ProcessingLayer],
        requested: frozenset[ProcessingLayer] | None = None,
        mandatory: frozenset[ProcessingLayer] = frozenset(),
    ) -> LayerAdmission:
        """Which of a read's channels it may consult (D143 §7.2).

        Inside an operation it reads the operation's snapshot, so a compound
        read never needs a second session for its layer gate (D168).
        """
        with self._read() as connection:
            return admit_layers_on(
                connection=connection,
                deployment_id=deployment_id,
                channels=channels,
                requested=requested,
                mandatory=mandatory,
            )

    @_with_surface(SurfaceCostKind.LOOKUP)
    @_requires_layer(ProcessingLayer.FACTS)
    def resolve(
        self,
        *,
        deployment_id: UUID,
        name: str,
        context_entity_ids: tuple[UUID, ...] = (),
    ) -> Envelope:
        """Resolve a name to ranked current entities over T0–T3, never T4.

        T0 is an exact match on a current alias and returns the whole homonym
        set. A miss falls through to the write path's trigram and phonetic
        blockers (T1/T2), and only an empty block embeds the query string and
        searches entity profile vectors (T3). That embed is metered on
        ``resolve_entity``; it is not an LLM call, and an outer request scope
        keeps its own surface. Nothing here adjudicates: every survivor the
        tier returns stays visible, and more than one candidate is ambiguity
        rather than a guess (S51). Fuzzy and embedding tiers stop at the
        write-path blocking width and disclose that cap. Focal entities only
        reorder the returned set by how many distinct current relations touch
        them.
        """
        context_entity_ids = tuple(dict.fromkeys(context_entity_ids))
        if len(context_entity_ids) > RESOLVE_CONTEXT_LIMIT:
            raise ValueError(
                f"resolve context accepts at most {RESOLVE_CONTEXT_LIMIT} entities"
            )
        lemma = normalized_lemma(surface=name)
        if not lemma:
            return _unknown_entity(name=name)
        # D142 §8.2 (review r2 P1-4): every tier, the ANN search, its
        # confirmation and the context counts read one operation snapshot.
        try:
            with self._operation(evaluated_at=None):
                return self._resolve_in_operation(
                    deployment_id=deployment_id,
                    name=name,
                    lemma=lemma,
                    context_entity_ids=context_entity_ids,
                )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            if not _deadline_expired(error):
                raise
            _report_query_read_failure(error=error)
            return _operation_deadline_boundary(grain=Grain.FACT)

    def _resolve_in_operation(
        self,
        *,
        deployment_id: UUID,
        name: str,
        lemma: str,
        context_entity_ids: tuple[UUID, ...],
    ) -> Envelope:
        """The tiers of ``resolve`` inside its operation context."""
        stop_reason: str | None = None
        with self._read() as connection:
            hits, truncated = _string_resolve_hits(
                connection=connection, deployment_id=deployment_id, lemma=lemma
            )
        if not hits:
            embedding = self._embedding_resolve_hits(
                deployment_id=deployment_id, name=name
            )
            if isinstance(embedding, Envelope):
                return embedding
            hits, truncated, stop_reason = embedding
        context_hits: dict[UUID, int] = {}
        if context_entity_ids:
            with self._read() as connection:
                context_hits = _context_hit_counts(
                    connection=connection,
                    deployment_id=deployment_id,
                    candidate_ids=tuple(hit.entity_id for hit in hits),
                    context_entity_ids=context_entity_ids,
                )
        candidates = tuple(
            EntityCandidate(
                entity_id=hit.entity_id,
                canonical_name=hit.canonical_name,
                tier=hit.tier,
                context_hits=context_hits.get(hit.entity_id, 0),
            )
            for hit in sorted(
                hits,
                key=lambda hit: (
                    -context_hits.get(hit.entity_id, 0),
                    -hit.score,
                    hit.canonical_name,
                    hit.entity_id.bytes,
                ),
            )
        )
        if not candidates:
            return _unknown_entity(name=name)
        truncation = _resolve_truncation(returned=len(candidates), truncated=truncated)
        if stop_reason is not None:
            # review r2 P1-4: an early-stopped ANN tier stays disclosed
            truncation = Truncation(
                truncated=True,
                returned=len(candidates),
                estimated_total=len(candidates),
                total_is_exact=False,
                reason=stop_reason,
            )
        return _envelope(
            grain=Grain.FACT,
            entities=candidates,
            freshness=_freshness(),
            truncation=truncation,
        )

    def documents_about(
        self, *, deployment_id: UUID, entity: str, k: int = 20
    ) -> Envelope:
        """List live ingested documents carrying a resolved mention of an entity."""
        _validate_batch_b_k(k=k)
        entity_id, resolution = self._resolve_context_entity(
            deployment_id=deployment_id, entity=entity, grain=Grain.EVIDENCE
        )
        if resolution is not None:
            return resolution
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _DOCUMENTS_ABOUT,
                    {
                        "deployment_id": deployment_id,
                        "entity_id": entity_id,
                        "limit": k,
                    },
                )
                .mappings()
                .all()
            )
        total = int(rows[0]["total_count"]) if rows else 0
        sources = tuple(
            SourceRecord(
                doc_id=row["doc_id"],
                title=row["title"],
                source_kind=row["source_kind"],
                markdown_uri=row["markdown_uri"],
                mention_count=row["mention_count"],
                first_mentioned_at=row["first_mentioned_at"],
                last_mentioned_at=row["last_mentioned_at"],
            )
            for row in rows
        )
        return _envelope(
            grain=Grain.EVIDENCE,
            entities=(),
            sources=sources,
            freshness=_freshness(),
            truncation=_bounded_truncation(returned=len(sources), total=total, k=k),
            negative=None
            if sources
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation=(
                    f"no ingested document has a resolved mention of {entity!r}"
                ),
                workaround="use text search to find unresolved textual mentions",
            ),
        )

    @_with_surface(SurfaceCostKind.LIBRARY)
    def claims_about(
        self, *, deployment_id: UUID, entity: str, query: str | None = None, k: int = 20
    ) -> Envelope:
        """Return current testimony from chunks mentioning one resolved entity."""
        _validate_batch_b_k(k=k)
        entity_id, resolution = self._resolve_context_entity(
            deployment_id=deployment_id, entity=entity, grain=Grain.EVIDENCE
        )
        if resolution is not None:
            return resolution
        candidate_limit = BOUNDED_SEMANTIC_CANDIDATES if query is not None else k
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _CLAIMS_ABOUT_CANDIDATES,
                    {
                        "deployment_id": deployment_id,
                        "entity_id": entity_id,
                        "candidate_limit": candidate_limit,
                    },
                )
                .mappings()
                .all()
            )
        candidate_ids = tuple(row["claim_id"] for row in rows)
        total = int(rows[0]["total_count"]) if rows else 0
        ordered_ids, ranking = self._rank_bounded_claims(
            deployment_id=deployment_id,
            claim_ids=candidate_ids,
            query=query,
            k=k,
            call_site=SurfaceCallSite.CLAIMS_ABOUT,
        )
        evidence, dropped, _coverage = self._confirm_claims(
            deployment_id=deployment_id, claim_ids=ordered_ids
        )
        confirmed = {record.claim_id for record in evidence}
        return _envelope(
            grain=Grain.EVIDENCE,
            evidence=evidence,
            ranking=tuple(item for item in ranking if item.item_id in confirmed),
            freshness=_freshness(),
            truncation=_bounded_truncation(returned=len(evidence), total=total, k=k),
            dropped_by_hydration=dropped,
            negative=None
            if evidence
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation=f"no current source testimony mentions {entity!r}",
                workaround="broaden the query or inspect the mentioning documents",
            ),
        )

    @_with_surface(SurfaceCostKind.LIBRARY)
    def claims_as_of(
        self,
        *,
        deployment_id: UUID,
        from_: datetime,
        to: datetime,
        query: str | None = None,
        k: int = 20,
    ) -> Envelope:
        """Return historical testimony whose source-valid interval intersects a window."""
        _validate_batch_b_k(k=k)
        if to < from_:
            raise ValueError(
                "claims_as_of 'to' must be greater than or equal to 'from'"
            )
        candidate_limit = BOUNDED_SEMANTIC_CANDIDATES if query is not None else k
        window = inclusive_request(from_=from_, to=to)
        with self._engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            rows = (
                connection.execute(
                    _CLAIMS_AS_OF_CANDIDATES,
                    {
                        "deployment_id": deployment_id,
                        "from": window.start,
                        "to_exclusive": window.end,
                        "candidate_limit": candidate_limit,
                    },
                )
                .mappings()
                .all()
            )
            excluded_unstamped = int(
                connection.execute(
                    _UNSTAMPED_CLAIM_COUNT, {"deployment_id": deployment_id}
                ).scalar_one()
            )
        candidate_ids = tuple(row["claim_id"] for row in rows)
        total = int(rows[0]["total_count"]) if rows else 0
        ordered_ids, ranking = self._rank_bounded_claims(
            deployment_id=deployment_id,
            claim_ids=candidate_ids,
            query=query,
            k=k,
            call_site=SurfaceCallSite.CLAIMS_AS_OF,
        )
        evidence, dropped, _coverage = self._confirm_claims(
            deployment_id=deployment_id, claim_ids=ordered_ids, current_only=False
        )
        confirmed = {record.claim_id for record in evidence}
        return _envelope(
            grain=Grain.EVIDENCE,
            evidence=evidence,
            ranking=tuple(item for item in ranking if item.item_id in confirmed),
            freshness=_freshness(),
            truncation=_bounded_truncation(returned=len(evidence), total=total, k=k),
            dropped_by_hydration=dropped,
            excluded_unstamped=excluded_unstamped,
            negative=None
            if evidence
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="no source-valid claim intersects the requested time window",
                workaround="widen the window or search unstamped testimony by text",
            ),
        )

    def chunk_neighbors(
        self, *, deployment_id: UUID, chunk_id: UUID, radius: int = 1
    ) -> Envelope:
        """Read a current source chunk and its section-order neighbors."""
        if not 1 <= radius <= 2:
            raise ValueError("chunk neighbor radius must be between 1 and 2")
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _CHUNK_NEIGHBORS,
                    {
                        "deployment_id": deployment_id,
                        "chunk_id": chunk_id,
                        "radius": radius,
                    },
                )
                .mappings()
                .all()
            )
        candidate_ids = tuple(row["chunk_id"] for row in rows)
        if not candidate_ids:
            return _envelope(
                grain=Grain.EVIDENCE,
                freshness=_freshness(),
                negative=Negative(
                    kind=NegativeKind.UNKNOWN_ENTITY,
                    explanation=(
                        f"chunk_id {chunk_id} does not identify a current source chunk"
                    ),
                    workaround="search live source chunks again and use a returned chunk_id",
                ),
            )
        chunks, dropped, _coverage = self._confirm_chunks(
            deployment_id=deployment_id, chunk_ids=candidate_ids
        )
        requested = radius * 2 + 1
        edge_truncated = len(candidate_ids) < requested
        return _envelope(
            grain=Grain.EVIDENCE,
            chunks=chunks,
            freshness=_freshness(),
            truncation=Truncation(
                truncated=edge_truncated,
                returned=len(chunks),
                estimated_total=requested,
                total_is_exact=True,
            ),
            dropped_by_hydration=dropped,
            negative=None
            if chunks
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="the neighboring source coordinates did not confirm",
                workaround="search live source chunks again",
            ),
        )

    @_with_surface(SurfaceCostKind.OPERATION)
    @_requires_layer(ProcessingLayer.FACTS)
    def facts_context(
        self,
        *,
        deployment_id: UUID,
        query: str,
        entity_ids: tuple[UUID, ...] = (),
        k: int = DEFAULT_CONTEXT_K,
        candidate_k: int | None = None,
        evidence_per_fact: int = 3,
        predicate: str | None = None,
        time: FactTime | None = None,
        evaluated_at: datetime | None = None,
        documents: DocumentSearchFilters | None = None,
        _database_deadline: float | None = None,
        _required_entity_ids: tuple[UUID, ...] | None = None,
        _optional_entity_nodes: Mapping[UUID, GraphNode] | None = None,
    ) -> Envelope:
        """Return adjudicated facts under an explicit current-belief time scope.

        D142 §8.2 (review r1 P1-3): standalone calls own one ranked-read
        context (snapshot, deadline, pinned instant); calls from a compound
        recipe join the recipe's.

        ``documents`` (D134/D156) keeps a fact only with live support from a
        matching document, before ranking. Supporting evidence then comes from
        matching documents only; contradicting evidence and contradiction
        co-members come from every document, marked ``in_documents_filter``,
        and each ``evidence_totals`` row adds its matching count (§4.4). The
        fact's value, window, support and contradiction status are unchanged.
        """
        selected_time = time or CurrentFactTime()
        try:
            with self._operation(evaluated_at=evaluated_at) as evaluation:
                return self._facts_context_in_operation(
                    deployment_id=deployment_id,
                    query=query,
                    entity_ids=entity_ids,
                    k=k,
                    candidate_k=candidate_k,
                    evidence_per_fact=evidence_per_fact,
                    predicate=predicate,
                    time=time,
                    evaluated_at=evaluation,
                    documents=documents,
                    _database_deadline=_database_deadline,
                    _required_entity_ids=_required_entity_ids,
                    _optional_entity_nodes=_optional_entity_nodes,
                )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            if not _deadline_expired(error):
                raise
            _report_query_read_failure(error=error)
            return _operation_deadline_boundary(grain=Grain.FACT)
        except P1EntityScopeTooBroadError as error:
            return _entity_scope_too_broad(
                grain=Grain.FACT, explanation=str(error)
            ).model_copy(
                update={
                    "temporal_scope": _fact_temporal_scope(
                        time=selected_time,
                        evaluated_at=evaluated_at or datetime.now(UTC),
                    )
                }
            )

    def _facts_context_in_operation(
        self,
        *,
        deployment_id: UUID,
        query: str,
        entity_ids: tuple[UUID, ...] = (),
        k: int = DEFAULT_CONTEXT_K,
        candidate_k: int | None = None,
        evidence_per_fact: int = 3,
        predicate: str | None = None,
        time: FactTime | None = None,
        evaluated_at: datetime | None = None,
        documents: DocumentSearchFilters | None = None,
        _database_deadline: float | None = None,
        _required_entity_ids: tuple[UUID, ...] | None = None,
        _optional_entity_nodes: Mapping[UUID, GraphNode] | None = None,
    ) -> Envelope:
        """The facts_context body inside its operation context."""
        _validate_facts_context_bounds(k=k, evidence_per_fact=evidence_per_fact)
        documents = self._resolve_documents(
            deployment_id=deployment_id,
            documents=None if documents is None or is_empty(documents) else documents,
        )
        candidate_k = ContextRetrievalBudget(
            k=k, candidate_k=candidate_k
        ).candidate_depth
        _validate_optional_predicate(predicate=predicate)
        entity_ids = _validate_context_entity_ids(entity_ids=entity_ids)
        required_entity_ids = (
            entity_ids
            if _required_entity_ids is None
            else _validate_context_entity_ids(entity_ids=_required_entity_ids)
        )
        if not set(required_entity_ids).issubset(entity_ids):
            raise ValueError("required fact-context anchors must be inside entity_ids")
        optional_entity_nodes = dict(_optional_entity_nodes or {})
        if not set(optional_entity_nodes).issubset(entity_ids):
            raise ValueError("optional fact-context nodes must be inside entity_ids")
        if set(optional_entity_nodes).intersection(required_entity_ids):
            raise ValueError("required fact-context anchors cannot be optional nodes")
        selected_time = time or CurrentFactTime()
        evaluation = evaluated_at or datetime.now(UTC)
        gate_scope = TextScope.of(time=selected_time, evaluated_at=evaluation)
        operation = self._fact_read_pool.operation() if self._fact_read_pool else None
        # Review r2 P1-2: one operation deadline, not a fresh local budget.
        database_deadline = (
            _database_deadline
            if _database_deadline is not None
            else operation.deadline
            if operation is not None
            else monotonic() + self.database_budget_seconds
        )
        if self._fact_read_pool is None:
            raise SQLAlchemyTimeoutError(
                "bounded fact-context PostgreSQL read admission is not configured"
            )
        if required_entity_ids:
            with self._fact_connection(deadline=database_deadline) as connection:
                _configure_facts_context_connection(
                    connection=connection, deadline=database_deadline
                )
                if not _context_entities_are_current(
                    connection=connection,
                    deployment_id=deployment_id,
                    entity_ids=required_entity_ids,
                ):
                    return _unknown_context_entity(
                        grain=Grain.FACT,
                        evaluated_at=evaluation,
                        temporal_scope=_fact_temporal_scope(
                            time=selected_time, evaluated_at=evaluation
                        ),
                    )
        nominated = self._nominate_facts_context(
            deployment_id=deployment_id,
            query=query,
            entity_ids=entity_ids,
            ranking_entity_ids=required_entity_ids,
            predicate=predicate,
            time=selected_time,
            evaluated_at=evaluation,
            deadline=database_deadline,
            candidate_k=candidate_k,
            documents=documents,
        )
        candidate_keys = tuple(
            (item.qualifier, UUID(item.item_id))
            for item in nominated[:candidate_k]
            if item.qualifier in {"relation", "observation"}
        )
        evidence_by_fact_stance: dict[tuple[str, UUID, str], list[RowMapping]] = {}
        totals: dict[tuple[str, UUID, str], int] = {}
        matching_totals: dict[tuple[str, UUID, str], int] = {}
        with self._fact_connection(
            deadline=database_deadline, isolation_level="REPEATABLE READ"
        ) as connection:
            confirmed_scope_ids = entity_ids
            confirmed_optional_nodes: tuple[GraphNode, ...] = ()
            if entity_ids:
                _configure_facts_context_connection(
                    connection=connection, deadline=database_deadline
                )
                current_scope_ids = _current_context_entity_ids(
                    connection=connection,
                    deployment_id=deployment_id,
                    entity_ids=entity_ids,
                )
                if not set(required_entity_ids).issubset(current_scope_ids):
                    return _unknown_context_entity(
                        grain=Grain.FACT,
                        evaluated_at=evaluation,
                        temporal_scope=_fact_temporal_scope(
                            time=selected_time, evaluated_at=evaluation
                        ),
                    )
                confirmed_scope_ids = tuple(
                    entity_id
                    for entity_id in entity_ids
                    if entity_id in current_scope_ids
                )
                confirmed_optional_nodes = tuple(
                    node
                    for entity_id, node in optional_entity_nodes.items()
                    if entity_id in current_scope_ids
                )
            confirmed_rows: list[RowMapping] = []
            visited_candidates = 0
            confirmation_batch_size = _facts_context_confirmation_batch_size(k=k)
            for batch in batched(candidate_keys, confirmation_batch_size):
                batch_rows = _confirm_facts_context(
                    connection=connection,
                    deployment_id=deployment_id,
                    candidate_keys=tuple(batch),
                    time=selected_time,
                    evaluated_at=evaluation,
                    entity_ids=confirmed_scope_ids,
                    ranking_entity_ids=required_entity_ids,
                    predicate=predicate,
                    deadline=database_deadline,
                    documents=documents,
                )
                visited_candidates += len(batch)
                confirmed_rows.extend(batch_rows)
                # Confirm one extra row so truncation stays truthful without
                # forcing the entire configured nomination pool through the deep gate.
                if len(confirmed_rows) > k:
                    break
            has_more_confirmed = len(confirmed_rows) > k
            fact_rows = tuple(confirmed_rows[:k])
            evidence_rows = (
                _facts_context_evidence(
                    connection=connection,
                    deployment_id=deployment_id,
                    fact_rows=fact_rows,
                    evidence_per_fact=evidence_per_fact,
                    deadline=database_deadline,
                    scope=gate_scope,
                    documents=documents,
                )
                if fact_rows
                else []
            )
            # A matching claim is shown through its matching occurrences, any
            # other through every occurrence the scope selects.
            occurrences: dict[UUID, list[ClaimOccurrence]] = {}
            for matching in (False, True):
                periodised_claims = tuple(
                    {
                        row["claim_id"]
                        for row in evidence_rows
                        if row["periodised"]
                        and bool(documents is not None and row["in_filter"]) is matching
                    }
                )
                if periodised_claims:
                    occurrences.update(
                        _selected_occurrences(
                            connection=connection,
                            deployment_id=deployment_id,
                            claim_ids=periodised_claims,
                            scope=gate_scope,
                            documents=documents if matching else None,
                        )
                    )
            for row in evidence_rows:
                key = (str(row["kind"]), row["fact_id"], str(row["stance"]))
                totals[key] = int(row["evidence_total"])
                if documents is not None:
                    matching_totals[key] = int(row["matching_total"])
                    if row["stance"] == "supports" and not row["in_filter"]:
                        # D156 §4.4: support is drawn from matching documents
                        # only; the lineage still counts in the totals.
                        continue
                evidence_by_fact_stance.setdefault(key, []).append(row)
            confirmed_facts = self._enrich_facts_context_facts(
                connection=connection,
                deployment_id=deployment_id,
                rows=fact_rows,
                time=selected_time,
                evaluated_at=evaluation,
                deadline=database_deadline,
                documents=documents,
            )
        facts = confirmed_facts[:k]
        selected = _select_fact_evidence(
            fact_keys=tuple((fact.kind, fact.fact_id) for fact in facts),
            evidence_by_fact_stance=evidence_by_fact_stance,
            evidence_per_fact=evidence_per_fact,
            budget=max(60, 2 * k),
        )

        returned_counts = Counter(
            (str(row["kind"]), row["fact_id"], str(row["stance"])) for row in selected
        )
        associations = tuple(
            FactEvidence.model_validate(
                {
                    "fact_kind": str(row["kind"]),
                    "fact_id": row["fact_id"],
                    "claim_id": row["claim_id"],
                    "stance": str(row["stance"]),
                    "in_documents_filter": (
                        bool(row["in_filter"]) if documents is not None else None
                    ),
                }
            )
            for row in selected
        )
        evidence_by_id: dict[UUID, EvidenceResult] = {}
        for row in selected:
            claim_id = row["claim_id"]
            values = {
                key: value
                for key, value in dict(row).items()
                if key
                not in {
                    "fact_id",
                    "kind",
                    "stance",
                    "evidence_total",
                    "stance_rank",
                    "periodised",
                    "in_filter",
                    "matching_total",
                }
            }
            shown = occurrences.get(claim_id)
            if shown:
                # D140 §8.1: a periodised claim is shown where it is in force.
                values.update(
                    {
                        "chunk_id": shown[0].chunk_id,
                        "char_start": shown[0].char_start,
                        "char_end": shown[0].char_end,
                        "evidence_spans": shown[0].evidence_spans,
                        "version_id": shown[0].version_id,
                        "representation_id": shown[0].representation_id,
                        "effective": shown[0].effective,
                        "occurrences": tuple(shown),
                    }
                )
            evidence_by_id.setdefault(claim_id, EvidenceResult.model_validate(values))
        exact_totals = tuple(
            EvidenceTotal(
                fact_kind=cast(Literal["relation", "observation"], fact.kind),
                fact_id=fact.fact_id,
                stance=stance,
                returned=returned_counts[(fact.kind, fact.fact_id, stance)],
                total=totals.get((fact.kind, fact.fact_id, stance), 0),
                in_documents_filter_total=(
                    matching_totals.get((fact.kind, fact.fact_id, stance), 0)
                    if documents is not None
                    else None
                ),
            )
            for fact in facts
            for stance in _EVIDENCE_STANCES
        )
        # Only candidates that reached PostgreSQL and failed confirmation are
        # hydration drops. Unvisited nominations are disclosed by truncation.
        dropped = visited_candidates - len(confirmed_rows)
        candidate_depth_exhausted = len(nominated) > candidate_k
        confirmation_incomplete = visited_candidates < len(candidate_keys)
        nomination_account = search_account(nominated)
        nomination_stopped = not nomination_account.termination.complete
        explanation = self._empty_explanation(
            deployment_id=deployment_id,
            documents=documents,
            empty=not facts and not nomination_stopped,
            unfiltered=f"no adjudicated facts match {query!r}",
        )
        return _envelope(
            grain=Grain.FACT,
            temporal_scope=_fact_temporal_scope(
                time=selected_time, evaluated_at=evaluation
            ),
            facts=facts,
            nodes=confirmed_optional_nodes,
            evidence=tuple(evidence_by_id.values()),
            fact_evidence=associations,
            evidence_totals=exact_totals,
            freshness=_freshness(at=evaluation),
            truncation=Truncation(
                truncated=(
                    has_more_confirmed
                    or confirmation_incomplete
                    or candidate_depth_exhausted
                    or nomination_stopped
                ),
                returned=len(facts),
                estimated_total=len(confirmed_rows),
                total_is_exact=(
                    not candidate_depth_exhausted
                    and not confirmation_incomplete
                    and not nomination_stopped
                ),
                reason=f"p1_{nomination_account.termination.value}"
                if nomination_stopped
                else None,
            ),
            dropped_by_hydration=(
                dropped + len(optional_entity_nodes) - len(confirmed_optional_nodes)
            ),
            negative=None
            if facts
            else _empty_negative(
                nomination_account,
                explanation=explanation,
                workaround="broaden the query or inspect source testimony",
            ),
        )

    @_with_surface(SurfaceCostKind.OPERATION)
    @_requires_layer(ProcessingLayer.FACTS)
    @_with_fact_snapshot
    def default_facts_context(
        self,
        *,
        deployment_id: UUID,
        graph_queries: "GraphQueries | None",
        query: str,
        entity_ids: tuple[UUID, ...] = (),
        k: int = DEFAULT_CONTEXT_K,
        candidate_k: int | None = None,
        evidence_per_fact: int = 3,
        hops: int = DEFAULT_FACTS_CONTEXT_HOPS,
        predicate: str | None = None,
        time: FactTime | None = None,
        evaluated_at: datetime | None = None,
        documents: DocumentSearchFilters | None = None,
        _database_deadline: float | None = None,
        _snapshot_connection: Connection | None = None,
    ) -> Envelope:
        """D97's facts context; evidence of an archived document is marked (D159)."""
        return self.mark_archived(
            deployment_id=deployment_id,
            envelope=self._default_facts_context(
                deployment_id=deployment_id,
                graph_queries=graph_queries,
                query=query,
                entity_ids=entity_ids,
                k=k,
                candidate_k=candidate_k,
                evidence_per_fact=evidence_per_fact,
                hops=hops,
                predicate=predicate,
                time=time,
                evaluated_at=evaluated_at,
                documents=documents,
                _database_deadline=_database_deadline,
                _snapshot_connection=_snapshot_connection,
            ),
        )

    def _default_facts_context(
        self,
        *,
        deployment_id: UUID,
        graph_queries: "GraphQueries | None",
        query: str,
        entity_ids: tuple[UUID, ...] = (),
        k: int = DEFAULT_CONTEXT_K,
        candidate_k: int | None = None,
        evidence_per_fact: int = 3,
        hops: int = DEFAULT_FACTS_CONTEXT_HOPS,
        predicate: str | None = None,
        time: FactTime | None = None,
        evaluated_at: datetime | None = None,
        documents: DocumentSearchFilters | None = None,
        _database_deadline: float | None = None,
        _snapshot_connection: Connection | None = None,
    ) -> Envelope:
        """Apply D97's default entity-neighborhood then fact-text recipe.

        Callers resolve names first and pass the complete candidate choice as
        ids. PostgreSQL validates those anchors, the live graph expands them
        with an empty predicate list by default, and fact text is then searched
        only inside the bounded anchor-plus-neighbor scope. An unavailable live
        graph is a typed boundary rather than a silent anchor-only fallback.
        Interval and history reads preserve their explicit anchor scope because
        neighborhood expansion requires a single world-time instant.

        ``documents`` (D134/D156) scopes the facts (see ``facts_context``),
        never the anchors or their graph neighborhood; its tags are checked
        before any retrieval.
        """
        _validate_facts_context_bounds(k=k, evidence_per_fact=evidence_per_fact)
        candidate_k = ContextRetrievalBudget(
            k=k, candidate_k=candidate_k
        ).candidate_depth
        _validate_default_facts_context_hops(hops=hops)
        _validate_optional_predicate(predicate=predicate)
        anchors = _validate_context_entity_ids(entity_ids=entity_ids)
        _validate_default_facts_context_anchor_count(anchors=anchors)
        documents = self._resolve_documents(
            deployment_id=deployment_id,
            documents=None if documents is None or is_empty(documents) else documents,
        )
        evaluation = evaluated_at or datetime.now(UTC)
        selected_time = time or CurrentFactTime()
        operation = self._fact_read_pool.operation() if self._fact_read_pool else None
        # Review r2 P1-2: one operation deadline, not a fresh local budget.
        database_deadline = (
            _database_deadline
            if _database_deadline is not None
            else operation.deadline
            if operation is not None
            else monotonic() + self.database_budget_seconds
        )

        def confirmed_facts(
            *,
            scoped_entity_ids: tuple[UUID, ...],
            required_entity_ids: tuple[UUID, ...] | None = None,
            optional_entity_nodes: Mapping[UUID, GraphNode] | None = None,
        ) -> Envelope:
            """Run fact confirmation inside the shared operation deadline."""
            try:
                return self.facts_context(
                    deployment_id=deployment_id,
                    query=query,
                    entity_ids=scoped_entity_ids,
                    k=k,
                    candidate_k=candidate_k,
                    evidence_per_fact=evidence_per_fact,
                    predicate=predicate,
                    time=selected_time,
                    evaluated_at=evaluation,
                    documents=documents,
                    _database_deadline=database_deadline,
                    _required_entity_ids=required_entity_ids,
                    _optional_entity_nodes=optional_entity_nodes,
                )
            except P1EntityScopeTooBroadError as error:
                return _entity_scope_too_broad(grain=Grain.FACT, explanation=str(error))
            except (  # error-contract: expected disclosed projection boundary
                P1SearchUnavailableError
            ):
                _logger.warning(
                    "The query search projection is unavailable.",
                    extra={"error_code": "search_projection_unavailable"},
                )
                return _facts_context_graph_boundary(
                    time=selected_time,
                    evaluated_at=evaluation,
                    explanation="the primary P1 fact channels are not ready",
                    workaround="retry after P1 relation and observation publication",
                )
            except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
                _report_query_read_failure(error=error)
                return _facts_context_graph_boundary(
                    time=selected_time,
                    evaluated_at=evaluation,
                    explanation=(
                        "the fact authority could not answer inside the operation budget"
                    ),
                    workaround="retry the bounded fact-context operation",
                )

        if not anchors:
            return confirmed_facts(scoped_entity_ids=())
        try:
            with self._fact_connection(deadline=database_deadline) as connection:
                _configure_facts_context_connection(
                    connection=connection, deadline=database_deadline
                )
                if not _context_entities_are_current(
                    connection=connection,
                    deployment_id=deployment_id,
                    entity_ids=anchors,
                ):
                    return _unknown_context_entity(
                        grain=Grain.FACT,
                        evaluated_at=evaluation,
                        temporal_scope=_fact_temporal_scope(
                            time=selected_time, evaluated_at=evaluation
                        ),
                    )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            _report_query_read_failure(error=error)
            return _facts_context_graph_boundary(
                time=selected_time,
                evaluated_at=evaluation,
                explanation=(
                    "the anchor authority could not answer inside the operation budget"
                ),
                workaround="retry the bounded fact-context operation",
            )
        if isinstance(selected_time, (OverlapFactTime, HistoryFactTime)):
            return confirmed_facts(scoped_entity_ids=anchors)
        if graph_queries is None:
            return _facts_context_graph_boundary(
                time=selected_time,
                evaluated_at=evaluation,
                explanation="the live PostgreSQL graph authority is not configured",
            )

        remaining = CONTEXT_ENTITY_LIMIT - len(anchors)
        graph_valid_at, graph_believed_at = _facts_context_graph_clocks(
            time=selected_time, evaluated_at=evaluation
        )
        neighbors: dict[UUID, GraphNode] = {}
        graph_answers: list[Envelope] = []
        graph_cap_applied = False
        for anchor_index, anchor in enumerate(anchors):
            if monotonic() >= database_deadline:
                return _facts_context_graph_boundary(
                    time=selected_time,
                    evaluated_at=evaluation,
                    explanation=(
                        "the live graph could not expand every anchor inside the"
                        " operation budget"
                    ),
                    workaround="retry with fewer anchor entity_ids or fewer hops",
                )
            if remaining == 0:
                graph_cap_applied = True
                break
            anchors_left = len(anchors) - anchor_index
            anchor_limit = max(1, remaining // anchors_left)
            try:
                graph = graph_queries.neighborhood(
                    entity_id=anchor,
                    hops=hops,
                    predicates=(predicate,) if predicate is not None else (),
                    valid_at=graph_valid_at,
                    believed_at=graph_believed_at,
                    limit=anchor_limit,
                    _deadline=database_deadline,
                    _connection=_snapshot_connection,
                )
            except (
                DBAPIError,
                SQLAlchemyTimeoutError,
                GraphBusyError,
                GraphHydrationError,
                TimeoutError,
            ) as error:
                _report_query_read_failure(error=error)
                return _facts_context_graph_boundary(
                    time=selected_time,
                    evaluated_at=evaluation,
                    explanation=(
                        "the live graph could not expand a current anchor inside"
                        " the operation budget"
                    ),
                    workaround="retry the bounded fact-context operation",
                )
            graph_answers.append(graph)
            if (
                graph.negative is not None
                and graph.negative.kind is not NegativeKind.KNOWN_EMPTY
            ):
                return _facts_context_graph_boundary(
                    time=selected_time,
                    evaluated_at=evaluation,
                    explanation=(
                        "the live graph could not expand a current anchor: "
                        f"{graph.negative.explanation}"
                    ),
                    freshness=graph.freshness,
                )
            for node in graph.nodes:
                if node.entity_id in anchors or node.entity_id in neighbors:
                    continue
                neighbors[node.entity_id] = node
                remaining -= 1
                if remaining == 0:
                    break
            graph_cap_applied = graph_cap_applied or bool(
                graph.truncation is not None and graph.truncation.truncated
            )

        try:
            with self._fact_connection(deadline=database_deadline) as connection:
                _configure_facts_context_connection(
                    connection=connection, deadline=database_deadline
                )
                current_neighbor_ids = _current_context_entity_ids(
                    connection=connection,
                    deployment_id=deployment_id,
                    entity_ids=tuple(neighbors),
                )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            _report_query_read_failure(error=error)
            return _facts_context_graph_boundary(
                time=selected_time,
                evaluated_at=evaluation,
                explanation=(
                    "the neighbor authority could not answer inside the operation budget"
                ),
                workaround="retry the bounded fact-context operation",
            )
        stale_neighbor_count = len(neighbors) - len(current_neighbor_ids)
        neighbors = {
            entity_id: node
            for entity_id, node in neighbors.items()
            if entity_id in current_neighbor_ids
        }
        scoped_ids = (*anchors, *neighbors)
        facts = confirmed_facts(
            scoped_entity_ids=scoped_ids,
            required_entity_ids=anchors,
            optional_entity_nodes=neighbors,
        )
        if (
            facts.negative is not None
            and facts.negative.kind is not NegativeKind.KNOWN_EMPTY
        ):
            return facts
        fact_truncation = facts.truncation
        late_stale_neighbor_count = len(neighbors) - len(facts.nodes)
        graph_estimated = max(
            0,
            sum(
                (
                    graph.truncation.estimated_total
                    if graph.truncation is not None
                    else len(graph.nodes)
                )
                for graph in graph_answers
            )
            - stale_neighbor_count
            - late_stale_neighbor_count,
        )
        fact_estimated = (
            fact_truncation.estimated_total
            if fact_truncation is not None
            else len(facts.facts)
        )
        graph_exact = (
            len(graph_answers) <= 1
            and not graph_cap_applied
            and all(
                graph.truncation is None or graph.truncation.total_is_exact
                for graph in graph_answers
            )
        )
        return facts.model_copy(
            update={
                "dropped_by_hydration": (
                    facts.dropped_by_hydration + stale_neighbor_count
                ),
                "truncation": Truncation(
                    truncated=(
                        graph_cap_applied
                        or bool(
                            fact_truncation is not None and fact_truncation.truncated
                        )
                    ),
                    returned=len(facts.facts) + len(facts.nodes),
                    estimated_total=fact_estimated + graph_estimated,
                    total_is_exact=(
                        graph_exact
                        and bool(
                            fact_truncation is None or fact_truncation.total_is_exact
                        )
                    ),
                    # review r2 P1-4: keep the fact search's stop reason
                    reason=fact_truncation.reason
                    if fact_truncation is not None
                    else None,
                ),
            }
        )

    @_with_surface(SurfaceCostKind.OPERATION)
    def claims_and_sources_context(
        self,
        *,
        deployment_id: UUID,
        query: str,
        entity_ids: tuple[UUID, ...] = (),
        k: int = DEFAULT_CONTEXT_K,
        candidate_k: int | None = None,
        evaluated_at: datetime | None = None,
        time: ReadTime | FactTime | None = None,
        layers: frozenset[ProcessingLayer] | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Claims and passages; an archived document's are marked (D159)."""
        return self.mark_archived(
            deployment_id=deployment_id,
            envelope=self._claims_and_sources_context(
                deployment_id=deployment_id,
                query=query,
                entity_ids=entity_ids,
                k=k,
                candidate_k=candidate_k,
                evaluated_at=evaluated_at,
                time=time,
                layers=layers,
                documents=documents,
            ),
        )

    def _claims_and_sources_context(
        self,
        *,
        deployment_id: UUID,
        query: str,
        entity_ids: tuple[UUID, ...] = (),
        k: int = DEFAULT_CONTEXT_K,
        candidate_k: int | None = None,
        evaluated_at: datetime | None = None,
        time: ReadTime | FactTime | None = None,
        layers: frozenset[ProcessingLayer] | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Return current claims and source passages, never facts or entities.

        ``time`` (D140 §3.1, default ``current``) selects the text in force
        for the scope in every nomination channel and at confirmation.
        ``layers`` (D143 §7.1) narrows the consulted channels — claims,
        sources or both; entity scoping needs the facts layer.
        ``documents`` (D134/D156) keeps only claims with a live occurrence in a
        matching document and chunks of matching documents, before ranking; an
        unregistered tag is ``UnknownTagError`` before retrieval.
        """
        candidate_k = ContextRetrievalBudget(
            k=k, candidate_k=candidate_k
        ).candidate_depth
        entity_ids = _validate_context_entity_ids(entity_ids=entity_ids)
        documents = None if documents is None or is_empty(documents) else documents
        admission = self.layer_admission(
            deployment_id=deployment_id,
            channels=_EVIDENCE_LAYERS,
            requested=layers,
            mandatory=_FACTS_ONLY if entity_ids else frozenset(),
        )
        return disclose_layers(
            envelope=self._claims_and_sources_context_admitted(
                deployment_id=deployment_id,
                query=query,
                entity_ids=entity_ids,
                k=k,
                candidate_k=candidate_k,
                evaluated_at=evaluated_at,
                time=time,
                channels=admission.consulted,
                documents=documents,
            ),
            admission=admission,
        )

    def _claims_and_sources_context_admitted(
        self,
        *,
        deployment_id: UUID,
        query: str,
        entity_ids: tuple[UUID, ...],
        k: int,
        candidate_k: int,
        evaluated_at: datetime | None,
        time: ReadTime | FactTime | None,
        channels: frozenset[ProcessingLayer],
        documents: DocumentSearchFilters | None,
    ) -> Envelope:
        """The operation body over the channels its layer admission allows."""
        # D142 §8.2 (review r1 P1-3/P1-4): the entity check, every channel,
        # confirmation, hydration and pending/freshness share one snapshot,
        # deadline and authority instant.
        try:
            with self._operation(evaluated_at=evaluated_at) as evaluation:
                documents = self._resolve_documents(
                    deployment_id=deployment_id, documents=documents
                )
                scope = TextScope.of(time=time, evaluated_at=evaluation)
                if entity_ids:
                    with self._read() as connection:
                        if not _context_entities_are_current(
                            connection=connection,
                            deployment_id=deployment_id,
                            entity_ids=entity_ids,
                        ):
                            return _unknown_context_entity(
                                grain=Grain.EVIDENCE,
                                evaluated_at=evaluation,
                                temporal_scope=_text_temporal_scope(scope=scope),
                            )
                return self._claims_and_sources_context_in_snapshot(
                    deployment_id=deployment_id,
                    query=query,
                    k=k,
                    candidate_k=candidate_k,
                    entity_ids=entity_ids,
                    scope=scope,
                    evaluation=evaluation,
                    nominate_in_scope=True,
                    channels=channels,
                    documents=documents,
                )
        except P1EntityScopeTooBroadError as error:
            return _entity_scope_too_broad(grain=Grain.EVIDENCE, explanation=str(error))
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            if not _deadline_expired(error):
                raise
            _report_query_read_failure(error=error)
            return _operation_deadline_boundary(grain=Grain.EVIDENCE)

    def _claims_and_sources_context_in_snapshot(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int,
        candidate_k: int,
        entity_ids: tuple[UUID, ...],
        scope: TextScope,
        evaluation: datetime,
        nominate_in_scope: bool,
        channels: frozenset[ProcessingLayer] = frozenset(
            {ProcessingLayer.SOURCES, ProcessingLayer.CLAIMS}
        ),
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """The body of ``claims_and_sources_context`` inside one P1 snapshot.

        Only the admitted ``channels`` nominate, and the D140 pending probes
        follow them (D143 §7.2 rule 4). A completed empty filtered answer
        says whether any live document matched the filter (D156 §4.5).
        """
        answer = self._claims_and_sources_context_retrieval(
            deployment_id=deployment_id,
            query=query,
            k=k,
            candidate_k=candidate_k,
            entity_ids=entity_ids,
            scope=scope,
            nominate_in_scope=nominate_in_scope,
            channels=channels,
            documents=documents,
        )
        probes: tuple[
            tuple[Literal["claim", "chunk"], Literal["semantic", "bm25"], int], ...
        ] = (
            *(
                (("claim", "semantic", candidate_k), ("claim", "bm25", candidate_k))
                if ProcessingLayer.CLAIMS in channels
                else ()
            ),
            *(
                (("chunk", "semantic", candidate_k), ("chunk", "bm25", candidate_k))
                if ProcessingLayer.SOURCES in channels
                else ()
            ),
        )
        touched = self._touched_pending(
            deployment_id=deployment_id,
            scope=scope,
            query=query,
            documents=documents,
            probes=probes,
            entity_ids=entity_ids,
        )
        scoped = self._scoped_freshness(
            deployment_id=deployment_id,
            scope=scope,
            doc_ids=(
                *(record.doc_id for record in answer.evidence),
                *(record.doc_id for record in answer.chunks),
                *(documents.doc_ids if documents is not None else ()),
                *touched,
            ),
            pending_complete=_touched_complete(touched),
        )
        update: dict[str, object] = {
            "temporal_scope": _text_temporal_scope(scope=scope),
            "freshness": answer.freshness.model_copy(
                update={"pg_live_ts": evaluation, "scope_pending": scoped.scope_pending}
            ),
        }
        negative = answer.negative
        if (
            documents is not None
            and negative is not None
            and negative.kind is NegativeKind.KNOWN_EMPTY
        ):
            update["negative"] = negative.model_copy(
                update={
                    "explanation": self._empty_explanation(
                        deployment_id=deployment_id,
                        documents=documents,
                        empty=True,
                        unfiltered=negative.explanation,
                    )
                }
            )
        return answer.model_copy(update=update)

    @_requires_layer(ProcessingLayer.FACTS)
    def lookup_relations(
        self,
        *,
        deployment_id: UUID,
        subject_entity_id: UUID | None = None,
        predicate: str | None = None,
        object_entity_id: UUID | None = None,
        valid_at: datetime | None = None,
        limit: int = DEFAULT_LOOKUP_BROWSE_LIMIT,
        cursor: str | None = None,
    ) -> Envelope:
        """Browse relations matching the (s, p, o) pattern — fact grain (S1/S3/S9).

        Filter-only browse list (D154): ``limit`` (default 50, max 200) and
        opaque ``cursor`` in; ``Envelope.next_cursor`` out. Ordered by
        ``(ingested_at DESC, relation_id DESC)``; the cursor pins the belief
        instant. Without ``valid_at``, current means both clocks: still
        believed AND the valid-time window covers now. With ``valid_at``, the
        window test moves to that instant. An existing entity with no matching
        facts is ``known_empty`` (S39).
        """
        if not 1 <= limit <= MAX_LOOKUP_BROWSE_LIMIT:
            raise ValueError(
                f"lookup limit must be between 1 and {MAX_LOOKUP_BROWSE_LIMIT}"
            )
        scope_hash = _lookup_relations_scope_hash(
            deployment_id=deployment_id,
            subject_entity_id=subject_entity_id,
            predicate=predicate,
            object_entity_id=object_entity_id,
            valid_at=valid_at,
        )
        evaluated_at, keyset = _decode_lookup_cursor(cursor, scope_hash=scope_hash)
        scoped_entity_id = subject_entity_id or object_entity_id
        with self._engine.connect() as connection:
            # Wait for stamped declarations before opening the page snapshot.
            if keyset is None:
                evaluated_at = belief_watermark(
                    connection=connection, deployment_id=deployment_id
                )
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
            with connection.begin():
                as_of = valid_at or evaluated_at
                rows = (
                    connection.execute(
                        _lookup_relations_sql(
                            has_subject=subject_entity_id is not None,
                            has_object=object_entity_id is not None,
                        ),
                        {
                            "deployment_id": deployment_id,
                            "entity_ids": [scoped_entity_id]
                            if scoped_entity_id
                            else [],
                            "predicate": predicate,
                            "object_entity_id": object_entity_id,
                            "as_of": as_of,
                            "evaluated_at": evaluated_at,
                            "cursor_at": keyset[0] if keyset else None,
                            "cursor_id": keyset[1] if keyset else None,
                            "limit": limit + 1,
                            **_lookup_scope(
                                valid_at=valid_at, evaluated_at=evaluated_at
                            ).parameters(),
                        },
                    )
                    .mappings()
                    .all()
                )
        has_more = len(rows) > limit
        rows = rows[:limit]
        facts = self._enrich_facts(
            deployment_id=deployment_id,
            facts=tuple(_fact_result(row=row, kind="relation") for row in rows),
            kind="relation",
        )
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = _encode_lookup_cursor(
                scope_hash=scope_hash,
                evaluated_at=evaluated_at,
                ingested_at=last["ingested_at"],
                fact_id=last["fact_id"],
            )
        return _envelope(
            grain=Grain.FACT,
            temporal_scope=(
                AtTemporalScope(
                    at=valid_at, evaluated_at=evaluated_at, believed_at=evaluated_at
                )
                if valid_at is not None
                else current_temporal_scope(evaluated_at=as_of)
            ),
            facts=facts,
            freshness=_freshness(),
            next_cursor=next_cursor,
            negative=None
            if facts
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="no live relations match the pattern",
                workaround=None,
            ),
        )

    @_with_surface(SurfaceCostKind.LOOKUP)
    @_requires_layer(ProcessingLayer.FACTS)
    def lookup_observations(
        self,
        *,
        deployment_id: UUID,
        entity_id: UUID,
        property_query: str | None = None,
        k: int = 10,
        limit: int = DEFAULT_LOOKUP_BROWSE_LIMIT,
        cursor: str | None = None,
        valid_at: datetime | None = None,
    ) -> Envelope:
        """Observations on one entity — current, or as-of on the valid-time
        axis (S2/S9, D43): "headcount mid-2024" is the capped slice whose
        window covers that instant.

        Without a property query this is a browse list (D154): ``limit`` /
        ``cursor`` → ``next_cursor``, ordered by ``(ingested_at DESC, id)``.
        With a property query the facts channel nominates by label similarity
        and the spine confirms live rows (D48); ranked top-``k`` always
        discloses ``truncation`` when more than ``k`` matched. ``cursor`` with
        ``property_query`` is rejected.
        """
        if property_query is not None and cursor is not None:
            raise ValueError(
                "cursor pages filter-only observation lookups; "
                "drop property_query or cursor"
            )
        dropped = 0
        truncated = False
        next_cursor = None
        if property_query is None:
            if not 1 <= limit <= MAX_LOOKUP_BROWSE_LIMIT:
                raise ValueError(
                    f"lookup limit must be between 1 and {MAX_LOOKUP_BROWSE_LIMIT}"
                )
            scope_hash = _lookup_observations_scope_hash(
                deployment_id=deployment_id, entity_id=entity_id, valid_at=valid_at
            )
            evaluated_at, keyset = _decode_lookup_cursor(cursor, scope_hash=scope_hash)
            with self._engine.connect() as connection:
                if keyset is None:
                    evaluated_at = belief_watermark(
                        connection=connection, deployment_id=deployment_id
                    )
                connection = connection.execution_options(
                    isolation_level="REPEATABLE READ"
                )
                with connection.begin():
                    as_of = valid_at or evaluated_at
                    rows = (
                        connection.execute(
                            _lookup_observations_sql(),
                            {
                                "deployment_id": deployment_id,
                                "entity_ids": [entity_id],
                                "as_of": as_of,
                                "evaluated_at": evaluated_at,
                                "cursor_at": keyset[0] if keyset else None,
                                "cursor_id": keyset[1] if keyset else None,
                                "limit": limit + 1,
                                **_lookup_scope(
                                    valid_at=valid_at, evaluated_at=evaluated_at
                                ).parameters(),
                            },
                        )
                        .mappings()
                        .all()
                    )
            has_more = len(rows) > limit
            rows = rows[:limit]
            if has_more and rows:
                last = rows[-1]
                next_cursor = _encode_lookup_cursor(
                    scope_hash=scope_hash,
                    evaluated_at=evaluated_at,
                    ingested_at=last["ingested_at"],
                    fact_id=last["fact_id"],
                )
        else:
            if not 1 <= k <= 400:
                raise ValueError("lookup k must be between 1 and 400")
            evaluated_at = datetime.now(tz=UTC)
            as_of = valid_at or evaluated_at
            # Restrict to this entity before the k+1 cut so truncated /
            # known_empty describe this entity's matches, not the corpus.
            search_scored = getattr(self._search_index, "search_facts_scored", None)
            vector = self._embed(
                query=property_query,
                call_site=SurfaceCallSite.LOOKUP_OBSERVATIONS,
                deployment_id=deployment_id,
            )
            if search_scored is not None:
                scored = search_scored(
                    deployment_id=str(deployment_id),
                    vector=vector,
                    k=k + 1,
                    kind="observation",
                    entity_ids=(str(entity_id),),
                    time=(
                        CurrentFactTime()
                        if valid_at is None
                        else AtFactTime(at=valid_at)
                    ),
                    evaluated_at=evaluated_at,
                )
                nominated = tuple(item.item_id for item in scored)
            else:
                nominated = tuple(
                    self._search_index.search_facts(
                        deployment_id=str(deployment_id),
                        vector=vector,
                        k=k + 1,
                        kind="observation",
                    )
                )
            confirmed, dropped = self._confirm_observations(
                deployment_id=deployment_id,
                entity_id=entity_id,
                observation_ids=tuple(UUID(item) for item in nominated),
                as_of=as_of,
            )
            truncated = len(nominated) > k
            rows = confirmed[:k]
        facts = self._enrich_facts(
            deployment_id=deployment_id,
            facts=tuple(_fact_result(row=row, kind="observation") for row in rows),
            kind="observation",
        )
        return _envelope(
            grain=Grain.FACT,
            temporal_scope=(
                AtTemporalScope(
                    at=valid_at, evaluated_at=evaluated_at, believed_at=evaluated_at
                )
                if valid_at is not None
                else current_temporal_scope(evaluated_at=as_of)
            ),
            facts=facts,
            freshness=_freshness(),
            dropped_by_hydration=dropped,
            truncation=_lookup_truncation(returned=len(facts), truncated=truncated),
            next_cursor=next_cursor,
            negative=None
            if facts
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="no live observations match on this entity",
                workaround=None,
            ),
        )

    @_with_surface(SurfaceCostKind.SEARCH)
    @_requires_layer(ProcessingLayer.CLAIMS)
    def search_claims(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        documents: DocumentSearchFilters | None = None,
        time: ReadTime | None = None,
    ) -> Envelope:
        """Claim search; archived documents only on request, marked (D159)."""
        return self.mark_archived(
            deployment_id=deployment_id,
            envelope=self._search_claims(
                deployment_id=deployment_id,
                query=query,
                k=k,
                channel=channel,
                documents=documents,
                time=time,
            ),
        )

    def _search_claims(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        documents: DocumentSearchFilters | None = None,
        time: ReadTime | None = None,
    ) -> Envelope:
        """Claim search — EVIDENCE grain, never a current-fact answer.

        The claims channel nominates (current-testimony-only by default);
        hydration re-reads each claim from the spine and drops what no longer
        confirms, counting the drops (D48 nominate-then-drop honesty).

        ``documents`` (D134) keeps a claim only when a live occurrence lies in
        a matching document version — applied inside the ranked statement,
        before the top-k cut, and re-checked at hydration. It decides
        inclusion only: the evidence is the claim's origin occurrence.

        ``time`` (D140 §3.4, default ``current``) selects claims inside the
        ranked statement too. A claim of a document with declared effective
        periods is returned through its occurrence in each selected version.
        """
        documents = None if documents is None or is_empty(documents) else documents
        # D142 §8.2 (review r1 P1-3/P1-4): one snapshot, deadline and instant
        # for nomination, confirmation and the pending/freshness reads.
        try:
            with self._operation(evaluated_at=None) as evaluation:
                documents = self._resolve_documents(
                    deployment_id=deployment_id, documents=documents
                )
                scope = TextScope.of(time=time, evaluated_at=evaluation)
                nominated = self._nominate_claim_ids(
                    deployment_id=deployment_id,
                    query=query,
                    k=k,
                    channel=channel,
                    call_site=SurfaceCallSite.SEARCH_CLAIMS,
                    documents=documents,
                    time=scope,
                )
                evidence, dropped, _coverage = self._confirm_claims(
                    deployment_id=deployment_id,
                    claim_ids=tuple(UUID(item) for item in nominated),
                    documents=documents,
                    scope=scope,
                )
                touched = self._touched_pending(
                    deployment_id=deployment_id,
                    scope=scope,
                    query=query,
                    documents=documents,
                    probes=(("claim", channel, k),),
                )
                freshness = self._scoped_freshness(
                    deployment_id=deployment_id,
                    scope=scope,
                    doc_ids=(
                        *(record.doc_id for record in evidence),
                        *(documents.doc_ids if documents is not None else ()),
                        *touched,
                    ),
                    pending_complete=_touched_complete(touched),
                )
                account = search_account(nominated)
                explanation = self._empty_explanation(
                    deployment_id=deployment_id,
                    documents=documents,
                    empty=not evidence and account.termination.complete,
                    unfiltered="no current-testimony claims match the query",
                )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            if not _deadline_expired(error):
                raise
            _report_query_read_failure(error=error)
            return _operation_deadline_boundary(grain=Grain.EVIDENCE)
        return _envelope(
            grain=Grain.EVIDENCE,
            temporal_scope=_text_temporal_scope(scope=scope),
            evidence=evidence,
            freshness=freshness,
            dropped_by_hydration=dropped,
            truncation=_account_truncation(account, returned=len(evidence)),
            negative=None
            if evidence
            else _empty_negative(
                account,
                explanation=explanation,
                workaround="broaden the query or inspect the source artifacts",
            ),
        )

    @_with_surface(SurfaceCostKind.LIBRARY)
    def nominate_claims(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        time: TextScope | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Rank claim IDs without returning unconfirmed claim content.

        This is the cheap, projection-only half of D48 for operation composition:
        parallel channels can fuse their candidate orderings before one
        `hydrate_claims` confirmation. Candidate UUIDs and ranks are not facts.
        """
        # D142 §8.6 (review r1 P1-7): the nomination runs under one operation
        # deadline and pinned instant even without a later confirmation.
        try:
            with self._operation(evaluated_at=None):
                nominated = self._nominate_claim_ids(
                    deployment_id=deployment_id,
                    query=query,
                    k=k,
                    channel=channel,
                    call_site=SurfaceCallSite.NOMINATE_CLAIMS,
                    documents=documents,
                    time=time,
                )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            if not _deadline_expired(error):
                raise
            _report_query_read_failure(error=error)
            return _operation_deadline_boundary(grain=Grain.EVIDENCE)
        return _nomination_envelope(
            ids=nominated, empty_explanation="no claims were nominated"
        )

    @_with_surface(SurfaceCostKind.SEARCH)
    def search_chunks(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        documents: DocumentSearchFilters | None = None,
        time: ReadTime | None = None,
    ) -> Envelope:
        """Chunk search; archived documents only on request, marked (D159)."""
        return self.mark_archived(
            deployment_id=deployment_id,
            envelope=self._search_chunks(
                deployment_id=deployment_id,
                query=query,
                k=k,
                channel=channel,
                documents=documents,
                time=time,
            ),
        )

    def _search_chunks(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        documents: DocumentSearchFilters | None = None,
        time: ReadTime | None = None,
    ) -> Envelope:
        """Search live source chunks without pretending they are claims.

        ``documents`` (D134) keeps a chunk only when its document version
        matches, inside the ranked statement before the top-k cut. ``time``
        (D140 §3.2, default ``current``) keeps a chunk only when its version
        is in force for the scope, in the same statement; every result names
        the version it came from.
        """
        documents = None if documents is None or is_empty(documents) else documents
        # D142 §8.2 (review r1 P1-3/P1-4): one snapshot, deadline and instant
        # for nomination, confirmation and the pending/freshness reads.
        try:
            with self._operation(evaluated_at=None) as evaluation:
                documents = self._resolve_documents(
                    deployment_id=deployment_id, documents=documents
                )
                scope = TextScope.of(time=time, evaluated_at=evaluation)
                nominated = self._nominate_chunk_ids(
                    deployment_id=deployment_id,
                    query=query,
                    k=k,
                    channel=channel,
                    call_site=SurfaceCallSite.SEARCH_CHUNKS,
                    documents=documents,
                    time=scope,
                )
                chunks, dropped, _coverage = self._confirm_chunks(
                    deployment_id=deployment_id,
                    chunk_ids=tuple(UUID(item) for item in nominated),
                    documents=documents,
                    scope=scope,
                )
                touched = self._touched_pending(
                    deployment_id=deployment_id,
                    scope=scope,
                    query=query,
                    documents=documents,
                    probes=(("chunk", channel, k),),
                )
                freshness = self._scoped_freshness(
                    deployment_id=deployment_id,
                    scope=scope,
                    doc_ids=(
                        *(record.doc_id for record in chunks),
                        *(documents.doc_ids if documents is not None else ()),
                        *touched,
                    ),
                    pending_complete=_touched_complete(touched),
                )
                account = search_account(nominated)
                explanation = self._empty_explanation(
                    deployment_id=deployment_id,
                    documents=documents,
                    empty=not chunks and account.termination.complete,
                    unfiltered="no live source chunks match the query",
                )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            if not _deadline_expired(error):
                raise
            _report_query_read_failure(error=error)
            return _operation_deadline_boundary(grain=Grain.EVIDENCE)
        return _envelope(
            grain=Grain.EVIDENCE,
            temporal_scope=_text_temporal_scope(scope=scope),
            chunks=chunks,
            freshness=freshness,
            dropped_by_hydration=dropped,
            truncation=_account_truncation(account, returned=len(chunks)),
            negative=None
            if chunks
            else _empty_negative(
                account,
                explanation=explanation,
                workaround="broaden the query or inspect the source artifacts",
            ),
        )

    @_with_surface(SurfaceCostKind.SEARCH)
    def mark_archived(self, *, deployment_id: UUID, envelope: Envelope) -> Envelope:
        """Mark the claims and passages of archived documents (D159).

        Only a ``documents.include_archived`` read returns them; one indexed
        lookup over the answer's documents decides.
        """
        doc_ids = {item.doc_id for item in envelope.evidence} | {
            item.doc_id for item in envelope.chunks
        }
        if not doc_ids:
            return envelope
        # Inside an operation, the operation's snapshot (D168).
        with self._read() as connection:
            archived = set(
                connection.execute(
                    _ARCHIVED_DOCUMENTS,
                    {"deployment_id": deployment_id, "doc_ids": sorted(doc_ids)},
                ).scalars()
            )
        if not archived:
            return envelope
        return envelope.model_copy(
            update={
                "evidence": tuple(
                    item.model_copy(update={"archived": True})
                    if item.doc_id in archived
                    else item
                    for item in envelope.evidence
                ),
                "chunks": tuple(
                    item.model_copy(update={"archived": True})
                    if item.doc_id in archived
                    else item
                    for item in envelope.chunks
                ),
            }
        )

    def adjacent_chunks(
        self, *, deployment_id: UUID, chunk_id: UUID, window: int = 1
    ) -> Envelope:
        """Fetch surrounding source chunks within a window around a target chunk in document order.

        The target may be a chunk of any live ready version (D140 §3.3); its
        neighbours are read from that same version and reading.
        """
        if window < ADJACENT_CHUNKS_MIN_WINDOW or window > ADJACENT_CHUNKS_MAX_WINDOW:
            raise ValueError(
                f"window must be between {ADJACENT_CHUNKS_MIN_WINDOW} and {ADJACENT_CHUNKS_MAX_WINDOW}"
            )
        with self._engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            target = (
                connection.execute(
                    _TARGET_CHUNK_COORDINATES,
                    {"deployment_id": deployment_id, "chunk_id": chunk_id},
                )
                .mappings()
                .one_or_none()
            )
            if target is None:
                return _envelope(
                    grain=Grain.EVIDENCE,
                    chunks=(),
                    freshness=_freshness(),
                    negative=Negative(
                        kind=NegativeKind.UNKNOWN_ENTITY,
                        explanation=f"chunk {chunk_id} does not exist or is not visible",
                        workaround="verify the chunk_id from a prior search result",
                    ),
                )
            rows = (
                connection.execute(
                    _ADJACENT_CHUNKS,
                    {
                        "deployment_id": deployment_id,
                        "doc_id": target["doc_id"],
                        "version_id": target["version_id"],
                        "representation_id": target["representation_id"],
                        "ordinal_start": target["ordinal"] - window,
                        "ordinal_end": target["ordinal"] + window,
                    },
                )
                .mappings()
                .all()
            )
        adjacent_ids = tuple(UUID(str(row["chunk_id"])) for row in rows)
        # An exact handle reads its neighbours even in an archived document
        # (D140 §3.3); the passages are marked archived (D159).
        chunks, dropped, _ = self._confirm_chunks(
            deployment_id=deployment_id, chunk_ids=adjacent_ids, include_archived=True
        )
        return self.mark_archived(
            deployment_id=deployment_id,
            envelope=_envelope(
                grain=Grain.EVIDENCE,
                chunks=chunks,
                freshness=_freshness(),
                dropped_by_hydration=dropped,
                negative=None
                if chunks
                else Negative(
                    kind=NegativeKind.KNOWN_EMPTY,
                    explanation=f"adjacent chunks for {chunk_id} are not currently visible in storage",
                    workaround="verify that neighboring chunks are indexed in storage",
                ),
            ),
        )

    @_with_surface(SurfaceCostKind.LIBRARY)
    def nominate_chunks(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int = 10,
        channel: Literal["semantic", "bm25"] = "semantic",
        time: TextScope | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Rank source-chunk IDs without returning unconfirmed source text.

        ``documents`` must already be resolved (tags as ids).
        """
        # D142 §8.6 (review r1 P1-7): the nomination runs under one operation
        # deadline and pinned instant even without a later confirmation.
        try:
            with self._operation(evaluated_at=None):
                nominated = self._nominate_chunk_ids(
                    deployment_id=deployment_id,
                    query=query,
                    k=k,
                    channel=channel,
                    call_site=SurfaceCallSite.NOMINATE_CHUNKS,
                    documents=documents,
                    time=time,
                )
        except (DBAPIError, SQLAlchemyTimeoutError, TimeoutError) as error:
            if not _deadline_expired(error):
                raise
            _report_query_read_failure(error=error)
            return _operation_deadline_boundary(grain=Grain.EVIDENCE)
        return _nomination_envelope(
            ids=nominated, empty_explanation="no source chunks were nominated"
        )

    def _nominate_claim_ids(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int,
        channel: Literal["semantic", "bm25"],
        call_site: SurfaceCallSite,
        documents: DocumentSearchFilters | None = None,
        time: TextScope | None = None,
    ) -> P1SearchIds:
        """Run exactly one validated P1 claim-nomination channel."""
        _validate_nomination_request(k=k, channel=channel)
        # Passed only when present, so an index without document filters or
        # time scopes is never handed an argument it does not take; the
        # PostgreSQL index applies the current scope when none is given.
        scope = _nomination_scope(documents=documents, time=time)
        if channel == "semantic":
            return self._search_index.search_claims(
                deployment_id=str(deployment_id),
                vector=self._embed(
                    query=query, call_site=call_site, deployment_id=deployment_id
                ),
                k=k,
                current_only=True,
                **scope,
            )
        return self._search_index.search_claims_lexical(
            deployment_id=str(deployment_id),
            query=query,
            k=k,
            current_only=True,
            **scope,
        )

    def _nominate_chunk_ids(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int,
        channel: Literal["semantic", "bm25"],
        call_site: SurfaceCallSite,
        documents: DocumentSearchFilters | None = None,
        time: TextScope | None = None,
    ) -> P1SearchIds:
        """Run exactly one validated P1 source-chunk nomination channel."""
        _validate_nomination_request(k=k, channel=channel)
        scope = _nomination_scope(documents=documents, time=time)
        if channel == "semantic":
            return self._search_index.search_chunks(
                deployment_id=str(deployment_id),
                vector=self._embed(
                    query=query, call_site=call_site, deployment_id=deployment_id
                ),
                k=k,
                policy_generation=self._policy_generation,
                embedder_generation=self._embedder_generation,
                **scope,
            )
        return self._search_index.search_chunks_lexical(
            deployment_id=str(deployment_id),
            query=query,
            k=k,
            policy_generation=self._policy_generation,
            embedder_generation=self._embedder_generation,
            **scope,
        )

    @_requires_layer(ProcessingLayer.FACTS)
    def hydrate_relation(self, *, deployment_id: UUID, relation_id: UUID) -> Envelope:
        """The S5 chain: relation → evidence claims → source documents.

        Composite grain: the fact, its supporting evidence-grain claims
        (origin-chunk spans and offsets against the representation they were
        cut from), and the ID-addressed document handles. Hydrate-by-ID is the
        AUDIT deepening hop: an invalidated relation is returned with its
        invalidation disclosed in `validity` (D48 re-reads and discloses —
        it does not refuse audit access); current-fact questions route
        through lookup, which filters both clocks.
        """
        with self._engine.connect() as connection:
            relation = (
                connection.execute(
                    _HYDRATE_RELATION,
                    {"deployment_id": deployment_id, "relation_id": relation_id},
                )
                .mappings()
                .one_or_none()
            )
            if relation is None:
                return _envelope(
                    grain=Grain.COMPOSITE,
                    freshness=_freshness(),
                    negative=Negative(
                        kind=NegativeKind.UNKNOWN_ENTITY,
                        explanation=f"relation {relation_id} does not exist",
                        workaround=None,
                    ),
                )
            claims = (
                connection.execute(
                    _HYDRATE_EVIDENCE_CLAIMS,
                    {"deployment_id": deployment_id, "relation_id": relation_id},
                )
                .mappings()
                .all()
            )
            sources = (
                connection.execute(
                    _HYDRATE_SOURCES,
                    {"deployment_id": deployment_id, "relation_id": relation_id},
                )
                .mappings()
                .all()
            )
        # the audit hop discloses the same S23 contradiction and D54 support
        # as a lookup — a contradicted relation is never hydrated one-sided
        facts = self._enrich_facts(
            deployment_id=deployment_id,
            facts=(_fact_result(row=relation, kind="relation"),),
            kind="relation",
        )
        return _envelope(
            grain=Grain.COMPOSITE,
            facts=facts,
            evidence=tuple(EvidenceResult.model_validate(dict(row)) for row in claims),
            sources=tuple(SourceRecord.model_validate(dict(row)) for row in sources),
            freshness=_freshness(),
        )

    def transcript(
        self,
        *,
        deployment_id: UUID,
        subject_kind: str,
        subject_id: UUID,
        limit: int = DEFAULT_TRANSCRIPT_LIMIT,
    ) -> Envelope:
        """The S8/S32/S35 audit query: any subject's decision history.

        "Why do we believe this?" as a first-class read, uniform across the
        four subjects a decision is about: a supersession-adjudicated
        `relation` or `observation`, a resolved/merged `entity` (its
        resolution decisions braided with its merges), or a compiled
        `k_page` (its compile provenance). Returned newest-last among the
        kept window; reads never trigger anything. The result is
        recent-first bounded by `limit` (default
        `DEFAULT_TRANSCRIPT_LIMIT`): when more history exists, the oldest
        rows drop and the envelope's truncation marker is set so callers
        see the cap rather than receiving everything (S18). An empty
        history is `known_empty`, not a guess; an unknown kind is a
        `boundary` naming the four that exist.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        statement = _TRANSCRIPT_BY_KIND.get(subject_kind)
        if statement is None:
            return _envelope(
                grain=Grain.COMPOSITE,
                freshness=_freshness(),
                negative=Negative(
                    kind=NegativeKind.BOUNDARY,
                    explanation=(f"no transcript for subject kind {subject_kind!r}"),
                    workaround="use one of: relation, observation, entity, k_page",
                ),
            )
        with self._engine.connect() as connection:
            rows = list(
                connection.execute(
                    statement,
                    {"deployment_id": deployment_id, "subject_id": subject_id},
                )
                .mappings()
                .all()
            )
        total = len(rows)
        truncated = total > limit
        # SQL orders oldest→newest (newest-last). Keep the most recent
        # `limit` rows so a long entity log still answers "what happened
        # lately" without flooding the reader context.
        kept = rows[-limit:] if truncated else rows
        return _envelope(
            grain=Grain.COMPOSITE,
            transcript=tuple(TranscriptEntry.model_validate(dict(row)) for row in kept),
            freshness=_freshness(),
            truncation=Truncation(
                truncated=truncated,
                returned=len(kept),
                estimated_total=total,
                total_is_exact=True,
            ),
            negative=None
            if kept
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation=f"no decision history for this {subject_kind}",
                workaround=None,
            ),
        )

    @_requires_layer(ProcessingLayer.FACTS)
    def transcript_relation(
        self, *, deployment_id: UUID, relation_id: UUID
    ) -> Envelope:
        """A relation's decision history — the `transcript` primitive, relation
        arm (kept as the named surface the HTTP API and saved queries bind to)."""
        return self.transcript(
            deployment_id=deployment_id, subject_kind="relation", subject_id=relation_id
        )

    def fuse(
        self,
        *,
        rankings: Sequence[Sequence[UUID]],
        k: int = DEFAULT_RRF_K,
        limit: int | None = None,
    ) -> Envelope:
        """RRF-merge parallel channel rankings into one order (D9/S46).

        An operator, not a spine read: the same reciprocal-rank fusion a
        assured operation applies, exposed so an agent's ad-hoc channel set fuses
        identically. The grain is EVIDENCE — a fused order is over
        nominations still to be confirmed by id-hydration (D48), never
        current-fact truth on its own. Call `hydrate_claims` on the ranked
        ids when the caller needs claim text, not only scores.
        """
        fused = reciprocal_rank_fusion(rankings=rankings, k=k)
        if limit is not None:
            if limit < 1:
                raise ValueError("fuse limit must be at least 1")
            fused = fused[:limit]
        return _envelope(
            grain=Grain.EVIDENCE,
            ranking=fused,
            freshness=_freshness(),
            negative=None
            if fused
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="no channel supplied any candidate to fuse",
                workaround=None,
            ),
        )

    def hydrate_claims(
        self,
        *,
        deployment_id: UUID,
        claim_ids: Sequence[UUID],
        ranking: Sequence[RankedItem] = (),
        limit: int | None = None,
        group_exact_text: bool = False,
        entity_ids: tuple[UUID, ...] = (),
        time: TextScope | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Confirm claim ids into evidence rows, keeping any prior ranking.

        The D48 confirmation hop for an ordered claim-id list (typically the
        output of `fuse`/`rerank`): re-reads each claim from the spine and
        drops what no longer confirms. When a ranking is supplied, scores and
        order are preserved on the envelope for the confirmed ids so a fused
        result is usable without a second tool call. A caller may apply ``limit``
        after the complete supplied candidate pool has been confirmed, so a
        rejected head candidate is deterministically replaced from the supplied
        tail. Exact normalized-text duplicates may be grouped before that cut.
        """
        if limit is not None and limit < 1:
            raise ValueError("hydrate_claims limit must be at least 1")
        ordered_ids = tuple(claim_ids)
        evidence, dropped, coverage = self._confirm_claims(
            deployment_id=deployment_id,
            claim_ids=ordered_ids,
            entity_ids=entity_ids,
            documents=documents,
            scope=time,
        )
        positions = {claim_id: index for index, claim_id in enumerate(ordered_ids)}
        if entity_ids:
            evidence = tuple(
                sorted(
                    evidence,
                    key=lambda item: (
                        -coverage.get(item.claim_id, 0),
                        positions[item.claim_id],
                        item.claim_id.bytes,
                    ),
                )
            )
        if group_exact_text:
            evidence = _group_claim_evidence(evidence=evidence)
        if limit is not None:
            evidence = evidence[:limit]
        ranking_by_id = {item.item_id: item for item in ranking}
        kept_ranking = tuple(
            ranking_by_id[record.claim_id]
            for record in evidence
            if record.claim_id in ranking_by_id
        )
        return _envelope(
            grain=Grain.EVIDENCE,
            evidence=evidence,
            ranking=kept_ranking,
            freshness=_freshness(),
            dropped_by_hydration=dropped,
            negative=None
            if evidence
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="no nominated claims confirmed at hydration",
                workaround="broaden the query or inspect the source artifacts",
            ),
        )

    def hydrate_chunks(
        self,
        *,
        deployment_id: UUID,
        chunk_ids: Sequence[UUID],
        ranking: Sequence[RankedItem] = (),
        limit: int | None = None,
        entity_ids: tuple[UUID, ...] = (),
        time: TextScope | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Confirm chunk ids into live source evidence, preserving scores.

        A caller may apply ``limit`` after the complete supplied candidate pool,
        allowing confirmed tail candidates to refill head candidates that no
        longer pass D48 without another projection read.
        """
        if limit is not None and limit < 1:
            raise ValueError("hydrate_chunks limit must be at least 1")
        ordered_ids = tuple(chunk_ids)
        chunks, dropped, coverage = self._confirm_chunks(
            deployment_id=deployment_id,
            chunk_ids=ordered_ids,
            entity_ids=entity_ids,
            documents=documents,
            scope=time,
        )
        positions = {chunk_id: index for index, chunk_id in enumerate(ordered_ids)}
        if entity_ids:
            chunks = tuple(
                sorted(
                    chunks,
                    key=lambda item: (
                        -coverage.get(item.chunk_id, 0),
                        positions[item.chunk_id],
                        item.chunk_id.bytes,
                    ),
                )
            )
        if limit is not None:
            chunks = chunks[:limit]
        ranking_by_id = {item.item_id: item for item in ranking}
        kept_ranking = tuple(
            ranking_by_id[record.chunk_id]
            for record in chunks
            if record.chunk_id in ranking_by_id
        )
        return _envelope(
            grain=Grain.EVIDENCE,
            chunks=chunks,
            ranking=kept_ranking,
            freshness=_freshness(),
            dropped_by_hydration=dropped,
            negative=None
            if chunks
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="no nominated chunks confirmed at hydration",
                workaround="broaden the query or inspect the source artifacts",
            ),
        )

    def combine_evidence(self, *, inputs: Sequence[Envelope]) -> Envelope:
        """Combine typed claims and chunks without cross-fusing their UUIDs."""
        for envelope in inputs:
            if envelope.grain is not Grain.EVIDENCE or any(
                (
                    envelope.entities,
                    envelope.facts,
                    envelope.sources,
                    envelope.transcript,
                    envelope.nodes,
                    envelope.paths,
                    envelope.edges,
                    envelope.changes,
                    envelope.aggregate is not None,
                    envelope.pages,
                )
            ):
                raise ValueError(
                    "combine_evidence accepts only evidence-grain claim/chunk envelopes"
                )
        truncations = tuple(
            envelope.truncation
            for envelope in inputs
            if envelope.truncation is not None
        )
        evidence_by_id = {
            record.claim_id: record
            for envelope in inputs
            for record in envelope.evidence
        }
        chunks_by_id = {
            record.chunk_id: record for envelope in inputs for record in envelope.chunks
        }
        evidence = tuple(evidence_by_id.values())
        chunks = tuple(chunks_by_id.values())
        truncation = None
        if truncations:
            estimated_total = sum(
                envelope.truncation.estimated_total
                if envelope.truncation is not None
                else len(envelope.evidence) + len(envelope.chunks)
                for envelope in inputs
            )
            truncation = Truncation(
                truncated=any(item.truncated for item in truncations),
                returned=len(evidence) + len(chunks),
                estimated_total=estimated_total,
                total_is_exact=all(item.total_is_exact for item in truncations),
                reason=next((item.reason for item in truncations if item.reason), None),
            )
        # review r1 P1-1: an input that stopped early or answered with a
        # boundary makes an empty union a boundary, never known_empty.
        boundary = next(
            (
                envelope.negative
                for envelope in inputs
                if envelope.negative is not None
                and envelope.negative.kind is NegativeKind.BOUNDARY
            ),
            None,
        )
        if boundary is None and any(
            (item.reason or "").startswith("p1_") for item in truncations
        ):
            boundary = Negative(
                kind=NegativeKind.BOUNDARY,
                explanation="a contributing search stopped on its work bound",
                workaround="narrow the query or add filters, then retry",
            )
        return _envelope(
            grain=Grain.EVIDENCE,
            evidence=evidence,
            chunks=chunks,
            freshness=_freshness(),
            truncation=truncation,
            dropped_by_hydration=sum(
                envelope.dropped_by_hydration for envelope in inputs
            ),
            negative=None
            if evidence or chunks
            else boundary
            or Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="no claim or source evidence confirmed",
                workaround="broaden the query or inspect the source artifacts",
            ),
        )

    def rerank(self, *, items: Sequence[RankedItem], signal: str) -> Envelope:
        """Reorder candidates by one inspectable signal (D9/S46/S48).

        `graph_distance` and `evidence_count` are the direct signals;
        `weighted_relevance` applies WP-5.6's measured normalized blend while
        preserving every contribution on the item. `cross_encoder` needs a
        configured reranker port and is off by default — asking for it, or
        for any unknown signal, is a typed `boundary`, never a silent
        identity sort.
        """
        if signal == "cross_encoder":
            return self._rerank_boundary(
                explanation=(
                    "cross-encoder reranking needs a configured reranker port"
                    " and is off by default"
                ),
                workaround=(
                    "use graph_distance, evidence_count, or weighted_relevance"
                ),
            )
        if signal == "weighted_relevance":
            ranked = rerank_by_weighted_signals(items=items)
            return _envelope(
                grain=Grain.EVIDENCE, ranking=ranked, freshness=_freshness()
            )
        ascending = _RERANK_SIGNALS.get(signal)
        if ascending is None:
            return self._rerank_boundary(
                explanation=f"no rerank signal {signal!r}",
                workaround=(
                    "use graph_distance, evidence_count, or weighted_relevance"
                ),
            )
        ranked = rerank_by_signal(items=items, signal=signal, ascending=ascending)
        return _envelope(grain=Grain.EVIDENCE, ranking=ranked, freshness=_freshness())

    def delta(
        self,
        *,
        deployment_id: UUID,
        since: datetime,
        kinds: tuple[str, ...] | None = None,
        limit: int = DEFAULT_DELTA_LIMIT,
        cursor: str | None = None,
    ) -> Envelope:
        """The change feed as a query: what changed since `since` (S13/S14/S30).

        Four timestamped change types across the evidence kinds and K pages:
        `new` (ingested after `since`), `invalidated` (retracted after it —
        source-removal retractions land here too, since they set
        `invalidated_at`), `capped` (a relation or observation whose validity
        window a supersede closed — dated by the adjudication), and
        `recompiled` (a K page rebuilt after it). `kinds` filters to a subset
        of {relation, observation, claim, page}.

        Ordered newest-first over the FULL `(at, id)` key and bounded: hitting
        `limit` sets ``Envelope.next_cursor`` (D154). Paginating means passing
        that token back (keeping the same `since`) — it resumes strictly
        before the last row seen, so a page boundary that splits rows sharing
        one timestamp never drops the tied remainder.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        feed_cursor = _decode_feed_cursor(cursor)
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _DELTA_FEED,
                    {
                        "deployment_id": deployment_id,
                        "since": since,
                        "kinds": list(kinds) if kinds else None,
                        "cursor_at": feed_cursor[0] if feed_cursor else None,
                        "cursor_id": str(feed_cursor[1]) if feed_cursor else None,
                        "fetch": limit + 1,
                    },
                )
                .mappings()
                .all()
            )
        truncated = len(rows) > limit
        kept = rows[:limit]
        changes = tuple(
            ChangeRecord(
                kind=row["kind"],
                change=row["change"],
                id=row["id"],
                label=row["label"],
                at=row["at"],
            )
            for row in kept
        )
        next_cursor = (
            _encode_feed_cursor(at=kept[-1]["at"], item_id=kept[-1]["id"])
            if truncated and kept
            else None
        )
        return _envelope(
            grain=Grain.COMPOSITE,
            changes=changes,
            freshness=_freshness(),
            truncation=Truncation(
                truncated=truncated,
                returned=len(changes),
                estimated_total=len(changes),
                total_is_exact=not truncated,
            )
            if truncated
            else None,
            next_cursor=next_cursor,
            negative=None
            if changes
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation="nothing changed in the requested window",
                workaround=None,
            ),
        )

    def pages_about(
        self,
        *,
        deployment_id: UUID,
        entity_id: UUID | None = None,
        key_kind: str | None = None,
        key_value: str | None = None,
    ) -> Envelope:
        """Which K pages exist about a subject (S31/S45): the routing index,
        read backwards.

        The rule-key inverted index built to ROUTE writes doubles as the
        reader's discovery index — mechanically, no LLM. Pass an `entity_id`
        (shorthand for the `entity` key) or an explicit `key_kind`/`key_value`
        (`predicate`, `doc_source`). Each page reports its
        compile state and a `stale` flag — inputs changed but not yet
        recompiled — so discovery never presents an out-of-date page as
        fresh. COMPILED grain: these are pre-paid syntheses, not raw facts.
        """
        if entity_id is not None:
            key_kind, key_value = "entity", str(entity_id)
        if key_kind is None or key_value is None:
            raise ValueError("pages_about needs an entity_id or a key_kind+key_value")
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _PAGES_ABOUT,
                    {
                        "deployment_id": deployment_id,
                        "key_kind": key_kind,
                        "key_value": key_value,
                    },
                )
                .mappings()
                .all()
            )
        pages = tuple(
            PageRef(
                artifact_id=row["artifact_id"],
                page_kind=row["page_kind"],
                git_path=row["git_path"],
                page_summary=row["page_summary"],
                last_compiled_at=row["last_compiled_at"],
                status=row["status"],
                stale=row["stale"],
                open_review_flags=row["open_review_flags"],
                redaction_required=row["redaction_required"],
            )
            for row in rows
        )
        return _envelope(
            grain=Grain.COMPILED,
            pages=pages,
            freshness=_freshness(),
            negative=None
            if pages
            else Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation=f"no K pages route on {key_kind}={key_value!r}",
                workaround="query the primitives directly; K synthesis is optional",
            ),
        )

    def aggregate(
        self,
        *,
        deployment_id: UUID,
        form: str,
        subject_entity_id: UUID | None = None,
        predicate: str | None = None,
        since: datetime | None = None,
        limit: int = 50,
        time: FactTime | None = None,
    ) -> Envelope:
        """An enumerated aggregate — never a general GROUP BY (retrieval §9).

        Each `form` is a bounded SQL shape with a predictable cost, because
        an unbounded ad-hoc aggregation over 10⁸ rows is a denial of service
        against the spine (the escape hatch is `scan`). The forms: `count`,
        `group_by_predicate`, `group_by_object`, `timeline` (an entity's
        facts by year), `delta_top_entities` (facts gained since T, bounded
        by the delta window — S30), and `predicate_absence` (active entities
        with no live relation of a predicate — S40, with no type filter).
        A `limit`-bounded form that hits its cap
        sets an explicit truncation marker — the bucket total is then a
        floor, never a silent "this is all there is". An unknown form is a
        typed `boundary`.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        builder = _AGGREGATE_FORMS.get(form)
        if builder is None:
            return _envelope(
                grain=Grain.FACT,
                freshness=_freshness(),
                negative=Negative(
                    kind=NegativeKind.BOUNDARY,
                    explanation=f"no enumerated aggregate {form!r}",
                    workaround=f"use one of: {', '.join(sorted(_AGGREGATE_FORMS))}",
                ),
            )
        statement, needs = builder
        selected_time = time or (
            HistoryFactTime() if form == "timeline" else CurrentFactTime()
        )
        evaluated_at = datetime.now(UTC)
        if form != "delta_top_entities":
            statement = text(_AGGREGATE_TIME_CTE + str(statement))
        parameters = {
            "deployment_id": deployment_id,
            "subject_entity_id": subject_entity_id,
            "predicate": predicate,
            "since": since,
            **_fact_time_parameters(time=selected_time, evaluated_at=evaluated_at),
            "fetch": limit + 1,  # one extra row reveals a truncation honestly
        }
        for required, value in (
            ("subject_entity_id", subject_entity_id),
            ("predicate", predicate),
            ("since", since),
        ):
            if required in needs and value is None:
                raise ValueError(f"aggregate {form!r} requires {required}")
        with self._engine.connect() as connection:
            rows = connection.execute(statement, parameters).mappings().all()
        bounded = form in _BOUNDED_AGGREGATE_FORMS
        truncated = bounded and len(rows) > limit
        buckets = tuple(
            AggregateBucket(
                key=None if row["key"] is None else str(row["key"]),
                count=row["count"],
                possible_count=row.get("possible_count", 0),
                entity_id=row.get("entity_id"),
            )
            for row in (rows[:limit] if bounded else rows)
        )
        total = sum(bucket.count for bucket in buckets)
        possible_total = sum(bucket.possible_count for bucket in buckets)
        return _envelope(
            grain=Grain.FACT,
            temporal_scope=_fact_temporal_scope(
                time=selected_time, evaluated_at=evaluated_at
            ),
            aggregate=AggregateReport(
                form=form,
                buckets=buckets,
                total=total,
                possible_total=possible_total,
                bounded_by="delta window" if form == "delta_top_entities" else None,
            ),
            freshness=_freshness(),
            truncation=Truncation(
                truncated=truncated,
                returned=len(buckets),
                estimated_total=len(buckets),
                total_is_exact=not truncated and possible_total == 0,
            )
            if bounded or possible_total
            else None,
        )

    @_with_surface(SurfaceCostKind.LIBRARY)
    def scan(
        self, *, deployment_id: UUID, kind: str, batch_size: int = DEFAULT_SCAN_BATCH
    ) -> Iterator[ScanRow]:
        """The batch surface (S53): stream a filtered export, row by row.

        A generator over the SEPARATE batch pool (`batch_engine`), using a
        server-side cursor so a full export streams in bounded memory and
        never buffers 10⁸ rows or starves the interactive pool. Same
        zero-LLM read, same grain labels; no interactive-latency promise.
        `kind` selects the export: `relation`, `observation`, or `claim`. An
        unknown kind raises rather than streaming a silent empty export.
        """
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        statement = _SCAN_EXPORTS.get(kind)
        if statement is None:
            raise ValueError(
                f"no scan export {kind!r}; use relation, observation, or claim"
            )
        connection = self._batch_engine.connect().execution_options(stream_results=True)
        try:
            result = connection.execute(statement, {"deployment_id": deployment_id})
            for partition in result.mappings().partitions(batch_size):
                for row in partition:
                    yield ScanRow(
                        kind=kind, id=row["id"], label=row["label"], at=row["at"]
                    )
        finally:
            connection.close()

    def _claims_and_sources_context_retrieval(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int = DEFAULT_CONTEXT_K,
        candidate_k: int = DEFAULT_CONTEXT_CANDIDATES,
        entity_ids: tuple[UUID, ...] = (),
        scope: TextScope | None = None,
        nominate_in_scope: bool = False,
        channels: frozenset[ProcessingLayer] = frozenset(
            {ProcessingLayer.SOURCES, ProcessingLayer.CLAIMS}
        ),
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Run the testimony hybrid, optionally ranking inside an entity scope.

        ``scope`` (D140) is applied at confirmation, and in every nomination
        channel when ``nominate_in_scope`` (otherwise the PostgreSQL index
        applies the current scope itself). ``documents`` (a resolved D134/D156
        filter) is an eligibility input of every nomination channel and is
        re-checked at confirmation, so results come only from matching
        documents (D156 §4.3).

        This deliberately mirrors the registered operation's two independent
        semantic/BM25 nominations, RRF, one confirmation per grain, and typed
        claim/chunk union. Both the public testimony operation and the saved
        query examples reuse this private implementation.
        """
        nomination_time = scope if nominate_in_scope else None

        def hydrate_claim_context() -> Envelope:
            semantic = self._nominate_claims_and_sources_claims(
                deployment_id=deployment_id,
                query=query,
                k=candidate_k,
                channel="semantic",
                entity_ids=entity_ids,
                time=nomination_time,
                documents=documents,
            )
            lexical = self._nominate_claims_and_sources_claims(
                deployment_id=deployment_id,
                query=query,
                k=candidate_k,
                channel="bm25",
                entity_ids=entity_ids,
                time=nomination_time,
                documents=documents,
            )
            fused = self.fuse(
                rankings=(
                    tuple(item.item_id for item in semantic.ranking),
                    tuple(item.item_id for item in lexical.ranking),
                ),
                k=DEFAULT_RRF_K,
            )
            return _bound_testimony_result(
                envelope=self.hydrate_claims(
                    deployment_id=deployment_id,
                    claim_ids=tuple(item.item_id for item in fused.ranking),
                    ranking=fused.ranking,
                    group_exact_text=True,
                    entity_ids=entity_ids,
                    time=scope,
                    documents=documents,
                ),
                k=k,
                nomination_exhausted=(
                    len(semantic.ranking) >= candidate_k
                    or len(lexical.ranking) >= candidate_k
                    or _nomination_stopped_early(semantic)
                    or _nomination_stopped_early(lexical)
                ),
                stop_reason=_channel_stop_reason(semantic, lexical),
            )

        def hydrate_chunk_context() -> Envelope:
            semantic = self._nominate_claims_and_sources_chunks(
                deployment_id=deployment_id,
                query=query,
                k=candidate_k,
                channel="semantic",
                entity_ids=entity_ids,
                time=nomination_time,
                documents=documents,
            )
            lexical = self._nominate_claims_and_sources_chunks(
                deployment_id=deployment_id,
                query=query,
                k=candidate_k,
                channel="bm25",
                entity_ids=entity_ids,
                time=nomination_time,
                documents=documents,
            )
            fused = self.fuse(
                rankings=(
                    tuple(item.item_id for item in semantic.ranking),
                    tuple(item.item_id for item in lexical.ranking),
                ),
                k=DEFAULT_RRF_K,
            )
            return _bound_testimony_result(
                envelope=self.hydrate_chunks(
                    deployment_id=deployment_id,
                    chunk_ids=tuple(item.item_id for item in fused.ranking),
                    ranking=fused.ranking,
                    entity_ids=entity_ids,
                    time=scope,
                    documents=documents,
                ),
                k=k,
                nomination_exhausted=(
                    len(semantic.ranking) >= candidate_k
                    or len(lexical.ranking) >= candidate_k
                    or _nomination_stopped_early(semantic)
                    or _nomination_stopped_early(lexical)
                ),
                stop_reason=_channel_stop_reason(semantic, lexical),
            )

        contexts = (
            *((hydrate_claim_context(),) if ProcessingLayer.CLAIMS in channels else ()),
            *(
                (hydrate_chunk_context(),)
                if ProcessingLayer.SOURCES in channels
                else ()
            ),
        )
        return self.combine_evidence(inputs=contexts)

    def _nominate_claims_and_sources_claims(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int,
        channel: Literal["semantic", "bm25"],
        entity_ids: tuple[UUID, ...],
        time: TextScope | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Nominate claims globally or through one normalized entity join."""
        if not entity_ids:
            return self.nominate_claims(
                deployment_id=deployment_id,
                query=query,
                k=k,
                channel=channel,
                time=time,
                documents=documents,
            )
        in_scope: dict[str, Any] = {} if time is None else {"time": time}
        if documents is not None:
            in_scope["documents"] = documents
        nomination_method = getattr(
            self._search_index, "nominate_testimony_scored", None
        )
        if callable(nomination_method):
            nominations = cast(
                "tuple[P1Nomination, ...]",
                nomination_method(
                    deployment_id=str(deployment_id),
                    grain="claim",
                    channel=channel,
                    k=k,
                    entity_ids=tuple(str(item) for item in entity_ids),
                    **in_scope,
                    **(
                        {
                            "vector": self._embed(
                                query=query,
                                call_site=SurfaceCallSite.CLAIMS_AND_SOURCES_CLAIMS,
                                deployment_id=deployment_id,
                            )
                        }
                        if channel == "semantic"
                        else {"query": query}
                    ),
                ),
            )
            return _scored_nomination_envelope(
                nominations=nominations,
                empty_explanation="no claims were nominated inside the entity scope",
            )
        method_name = (
            "search_claims_scored"
            if channel == "semantic"
            else "search_claims_lexical_scored"
        )
        method = getattr(self._search_index, method_name, None)
        if not callable(method):
            raise RuntimeError("entity-scoped testimony requires scored P1 search")
        nominations = cast(
            "tuple[P1Nomination, ...]",
            method(
                deployment_id=str(deployment_id),
                **(
                    {
                        "vector": self._embed(
                            query=query,
                            call_site=SurfaceCallSite.CLAIMS_AND_SOURCES_CLAIMS,
                            deployment_id=deployment_id,
                        )
                    }
                    if channel == "semantic"
                    else {"query": query}
                ),
                k=k,
                current_only=True,
                entity_ids=tuple(str(item) for item in entity_ids),
                **in_scope,
            ),
        )
        return _scored_nomination_envelope(
            nominations=nominations,
            empty_explanation="no claims were nominated inside the entity scope",
        )

    def _nominate_claims_and_sources_chunks(
        self,
        *,
        deployment_id: UUID,
        query: str,
        k: int,
        channel: Literal["semantic", "bm25"],
        entity_ids: tuple[UUID, ...],
        time: TextScope | None = None,
        documents: DocumentSearchFilters | None = None,
    ) -> Envelope:
        """Nominate passages globally or through one normalized entity join."""
        if not entity_ids:
            return self.nominate_chunks(
                deployment_id=deployment_id,
                query=query,
                k=k,
                channel=channel,
                time=time,
                documents=documents,
            )
        in_scope: dict[str, Any] = {} if time is None else {"time": time}
        if documents is not None:
            in_scope["documents"] = documents
        nomination_method = getattr(
            self._search_index, "nominate_testimony_scored", None
        )
        if callable(nomination_method):
            nominations = cast(
                "tuple[P1Nomination, ...]",
                nomination_method(
                    deployment_id=str(deployment_id),
                    grain="chunk",
                    channel=channel,
                    k=k,
                    entity_ids=tuple(str(item) for item in entity_ids),
                    **in_scope,
                    policy_generation=self._policy_generation,
                    embedder_generation=self._embedder_generation,
                    **(
                        {
                            "vector": self._embed(
                                query=query,
                                call_site=SurfaceCallSite.CLAIMS_AND_SOURCES_CHUNKS,
                                deployment_id=deployment_id,
                            )
                        }
                        if channel == "semantic"
                        else {"query": query}
                    ),
                ),
            )
            return _scored_nomination_envelope(
                nominations=nominations,
                empty_explanation="no passages were nominated inside the entity scope",
            )
        method_name = (
            "search_chunks_scored"
            if channel == "semantic"
            else "search_chunks_lexical_scored"
        )
        method = getattr(self._search_index, method_name, None)
        if not callable(method):
            raise RuntimeError("entity-scoped testimony requires scored P1 search")
        nominations = cast(
            "tuple[P1Nomination, ...]",
            method(
                deployment_id=str(deployment_id),
                **(
                    {
                        "vector": self._embed(
                            query=query,
                            call_site=SurfaceCallSite.CLAIMS_AND_SOURCES_CHUNKS,
                            deployment_id=deployment_id,
                        )
                    }
                    if channel == "semantic"
                    else {"query": query}
                ),
                k=k,
                policy_generation=self._policy_generation,
                embedder_generation=self._embedder_generation,
                entity_ids=tuple(str(item) for item in entity_ids),
                **in_scope,
            ),
        )
        return _scored_nomination_envelope(
            nominations=nominations,
            empty_explanation="no passages were nominated inside the entity scope",
        )

    def _nominate_facts_context(
        self,
        *,
        deployment_id: UUID,
        query: str,
        entity_ids: tuple[UUID, ...],
        ranking_entity_ids: tuple[UUID, ...],
        predicate: str | None,
        time: FactTime,
        evaluated_at: datetime,
        deadline: float,
        candidate_k: int = DEFAULT_CONTEXT_CANDIDATES,
        documents: DocumentSearchFilters | None = None,
    ) -> tuple[P1Nomination, ...]:
        """Rank candidates, deferring final fact authority to the confirm gate.

        A resolved ``documents`` filter is an eligibility input of every
        nomination (D156 §4.6), never a filter on its ranked output; like a
        predicate it takes the authority-checked ``search_facts_scored`` path,
        which applies it before each cut and scores a selective filter's few
        eligible facts exactly.
        """
        method = (
            None
            if predicate is not None or documents is not None
            else getattr(self._search_index, "nominate_facts_scored", None)
        )
        if not callable(method):
            method = getattr(self._search_index, "search_facts_scored", None)
        if not callable(method):
            raise RuntimeError("facts_context requires scored, time-filtered P1 search")
        query_vector = self._embed(
            query=query,
            call_site=SurfaceCallSite.FACTS_CONTEXT,
            deployment_id=deployment_id,
        )

        def nominate(
            *, scope: tuple[UUID, ...], ranking_scope: tuple[UUID, ...]
        ) -> tuple[P1Nomination, ...]:
            """Run the selected bounded P1 fact nomination in one entity scope."""
            arguments: dict[str, object] = {
                "deployment_id": str(deployment_id),
                "vector": query_vector,
                "k": candidate_k + 1,
                "kind": None,
                "time": time,
                "evaluated_at": evaluated_at,
                "entity_ids": tuple(str(item) for item in scope),
                "ranking_entity_ids": tuple(str(item) for item in ranking_scope),
                "deadline": deadline,
            }
            if predicate is not None:
                arguments["equality_filters"] = {"predicate": predicate}
            if documents is not None:
                arguments["documents"] = documents
            return cast("tuple[P1Nomination, ...]", method(**arguments))

        nominated = nominate(scope=entity_ids, ranking_scope=ranking_entity_ids)
        entity_method = getattr(self._search_index, "search_entities_scored", None)
        if entity_ids or not callable(entity_method):
            return nominated
        try:
            profile_entities = cast(
                "tuple[P1Nomination, ...]",
                entity_method(
                    deployment_id=str(deployment_id),
                    vector=query_vector,
                    k=FACTS_CONTEXT_PROFILE_ENTITY_K,
                    deadline=deadline,
                ),
            )
        except P1EntityScopeTooBroadError:
            raise
        except (  # error-contract: expected projection channel is unpublished
            P1SearchUnavailableError
        ):
            _logger.warning(
                "The entity profile search projection is unavailable.",
                extra={"error_code": "search_projection_unavailable"},
            )
            # Profiles are an additive recall channel. During backfill or a
            # policy cut, authoritative fact search remains fully usable.
            return nominated
        profile_ids = tuple(UUID(item.item_id) for item in profile_entities)
        if not profile_ids:
            # review r1 P1-1: an early-stopped profile channel stays disclosed
            return P1SearchResult(
                nominated,
                account=merge_accounts(
                    [search_account(nominated), search_account(profile_entities)]
                ),
            )
        profiled = nominate(scope=profile_ids, ranking_scope=profile_ids)
        return _fuse_fact_nominations(
            channels=(nominated, profiled),
            limit=candidate_k + 1,
            extra_accounts=(search_account(profile_entities),),
        )

    def _resolve_context_entity(
        self, *, deployment_id: UUID, entity: str, grain: Grain
    ) -> tuple[UUID | None, Envelope | None]:
        """Apply principle 9 to one string entity parameter.

        The resolve cascade may return no candidate, exactly one, or an ambiguity.
        Context retrieval never silently takes the first ambiguity: candidates remain in
        ``entities[]`` and the negative names the boundary.
        """
        resolved = self.resolve(deployment_id=deployment_id, name=entity)
        if not resolved.entities:
            return None, _envelope(
                grain=grain, freshness=_freshness(), negative=resolved.negative
            )
        if len(resolved.entities) > 1 or (
            resolved.truncation is not None and resolved.truncation.truncated
        ):
            names = ", ".join(
                f"{candidate.canonical_name} ({candidate.entity_id})"
                for candidate in resolved.entities
            )
            explanation = (
                f"{entity!r} is ambiguous between these candidates: {names}"
                if len(resolved.entities) > 1
                else (
                    f"{entity!r} matched more candidates than the resolve limit;"
                    f" the visible candidate is {names}"
                )
            )
            return None, _envelope(
                grain=grain,
                entities=resolved.entities,
                freshness=_freshness(),
                truncation=resolved.truncation,
                negative=Negative(
                    kind=NegativeKind.BOUNDARY,
                    explanation=explanation,
                    workaround=(
                        "retry with an unambiguous alias or resolve an entity UUID first"
                    ),
                ),
            )
        return next(iter(resolved.entities)).entity_id, None

    def _rank_bounded_claims(
        self,
        *,
        deployment_id: UUID,
        claim_ids: tuple[UUID, ...],
        query: str | None,
        k: int,
        call_site: SurfaceCallSite,
    ) -> tuple[tuple[UUID, ...], tuple[RankedItem, ...]]:
        """Optionally semantic-rank only a Postgres-bounded claim-id set."""
        if query is None:
            return claim_ids[:k], ()
        if self._claim_vector_index is None:
            raise RuntimeError(
                "bounded semantic claim reranking requires ClaimVectorLookupPort"
            )
        query_vector = self._embed(
            query=query, call_site=call_site, deployment_id=deployment_id
        )
        vectors = self._claim_vector_index.claim_vectors(
            deployment_id=str(deployment_id),
            claim_ids=tuple(str(claim_id) for claim_id in claim_ids),
        )
        scored = tuple(
            (
                claim_id,
                _cosine_similarity(
                    query_vector,
                    vectors.get(str(claim_id), tuple(0.0 for _ in query_vector)),
                ),
            )
            for claim_id in claim_ids
        )
        ordered = tuple(sorted(scored, key=lambda pair: (-pair[1], pair[0].bytes))[:k])
        return (
            tuple(claim_id for claim_id, _score in ordered),
            tuple(
                RankedItem(
                    item_id=claim_id,
                    score=score,
                    signals={"semantic_similarity": score},
                )
                for claim_id, score in ordered
            ),
        )

    def _rerank_boundary(self, *, explanation: str, workaround: str) -> Envelope:
        """A rerank request the engine cannot honor, as a typed boundary."""
        return _envelope(
            grain=Grain.EVIDENCE,
            freshness=_freshness(),
            negative=Negative(
                kind=NegativeKind.BOUNDARY,
                explanation=explanation,
                workaround=workaround,
            ),
        )

    def _enrich_facts(
        self,
        *,
        deployment_id: UUID,
        facts: tuple[FactResult, ...],
        kind: str,
        support_by_fact: dict[UUID, str] | None = None,
        connection: Connection | None = None,
    ) -> tuple[FactResult, ...]:
        """Attach the S23 contradiction block and the D54 support marker.

        For every returned fact in a live contradiction group, the OTHER
        live sides come back inline (bounded by the cap, with
        group_id/returned/total) — one-sided is never a valid
        answer. A fact under an open `support_withdrawn` review flag is
        marked `withdrawn` (flagged, not vanished). Two bounded batch reads,
        never one-per-fact.
        """
        if not facts:
            return facts
        if connection is None:
            with self._read() as own_connection:
                return self._enrich_facts(
                    connection=own_connection,
                    deployment_id=deployment_id,
                    facts=facts,
                    kind=kind,
                    support_by_fact=support_by_fact,
                )
        groups = [
            fact.contradiction_group
            for fact in facts
            if fact.contradiction_group is not None
        ]
        members_by_group: dict[UUID, list[dict[str, object]]] = {}
        withdrawn = {
            fact_id
            for fact_id, support_state in (support_by_fact or {}).items()
            if support_state == "withdrawn"
        }
        if groups:
            member_rows = [
                dict(row)
                for row in connection.execute(
                    _CONTRADICTION_MEMBERS[kind],
                    {"deployment_id": deployment_id, "groups": groups},
                )
                .mappings()
                .all()
            ]
            missing_label_ids = [
                row["fact_id"] for row in member_rows if row["label"] is None
            ]
            if missing_label_ids:
                labels_by_fact = {
                    row["fact_id"]: row["label"]
                    for row in connection.execute(
                        _CURRENT_FACT_LABELS,
                        {
                            "deployment_id": deployment_id,
                            "fact_kind": kind,
                            "fact_ids": missing_label_ids,
                        },
                    )
                    .mappings()
                    .all()
                }
                for row in member_rows:
                    if row["label"] is None:
                        row["label"] = labels_by_fact.get(row["fact_id"])
                    if row["label"] is None:
                        raise RuntimeError(
                            "current contradiction member has no authoritative label"
                        )
            for row in member_rows:
                members_by_group.setdefault(row["contradiction_group"], []).append(row)
        if support_by_fact is None:
            withdrawn = {
                row["fact_id"]
                for row in connection.execute(
                    _OPEN_SUPPORT_FLAGS,
                    {
                        "deployment_id": deployment_id,
                        "fact_kind": kind,
                        "fact_ids": [str(fact.fact_id) for fact in facts],
                    },
                )
                .mappings()
                .all()
            }
        return tuple(
            self._enrich_one(
                fact=fact,
                members=(
                    members_by_group.get(fact.contradiction_group, [])
                    if fact.contradiction_group is not None
                    else []
                ),
                withdrawn=withdrawn,
            )
            for fact in facts
        )

    def _enrich_facts_context_facts(
        self,
        *,
        connection: Connection,
        deployment_id: UUID,
        rows: tuple[RowMapping, ...],
        time: FactTime,
        evaluated_at: datetime,
        deadline: float,
        documents: DocumentSearchFilters | None = None,
    ) -> tuple[FactResult, ...]:
        """Build and enrich a mixed fact nomination under the selected scope.

        Contradiction co-members come from every document; with ``documents``
        each says whether it has live support from a matching one (D156 §4.4).
        """
        if not rows:
            return ()
        by_kind: dict[str, tuple[FactResult, ...]] = {
            kind: tuple(
                _fact_result(row=row, kind=kind) for row in rows if row["kind"] == kind
            )
            for kind in ("relation", "observation")
        }
        support_by_kind = {
            kind: {
                row["fact_id"]: str(row["support_state"])
                for row in rows
                if row["kind"] == kind
            }
            for kind in by_kind
        }
        groups = tuple(
            dict.fromkeys(
                fact.contradiction_group
                for facts in by_kind.values()
                for fact in facts
                if fact.contradiction_group is not None
            )
        )
        members_by_kind_group: dict[tuple[str, UUID], list[dict[str, object]]] = {}
        if groups:
            _configure_facts_context_connection(
                connection=connection, deadline=deadline
            )
            params = _fact_time_parameters(time=time, evaluated_at=evaluated_at)
            statement = _FACTS_CONTEXT_CONTRADICTION_MEMBERS
            if documents is not None:
                in_filter_sql, document_parameters = fact_supported_matching(
                    filters=documents,
                    fact_kind="fact.fact_kind",
                    fact_id="fact.fact_id",
                    prefix="documents_",
                )
                params.update(document_parameters)
                statement = _contradiction_members_statement(
                    in_filter_sql=in_filter_sql
                )
            member_rows = connection.execute(
                statement,
                {"deployment_id": deployment_id, "groups": list(groups), **params},
            ).mappings()
            for row in member_rows:
                key = (str(row["kind"]), row["contradiction_group"])
                members_by_kind_group.setdefault(key, []).append(dict(row))
        enriched = {
            (kind, fact.fact_id): self._enrich_one(
                fact=fact,
                members=(
                    members_by_kind_group.get((kind, fact.contradiction_group), [])
                    if fact.contradiction_group is not None
                    else []
                ),
                withdrawn={
                    fact_id
                    for fact_id, support in support_by_kind[kind].items()
                    if support == "withdrawn"
                },
            )
            for kind, facts in by_kind.items()
            for fact in facts
        }
        return tuple(enriched[(str(row["kind"]), row["fact_id"])] for row in rows)

    def _enrich_one(
        self,
        *,
        fact: FactResult,
        members: list[dict[str, object]],
        withdrawn: set[UUID],
    ) -> FactResult:
        """One fact, with its contradiction block and support marker resolved."""
        update: dict[str, object] = {}
        if fact.fact_id in withdrawn:
            update["support"] = FactSupport.WITHDRAWN
        if fact.contradiction_group is not None:
            others = [member for member in members if member["fact_id"] != fact.fact_id]
            returned = others[:CONTRADICTION_COMEMBER_CAP]
            update["contradiction"] = Contradiction(
                group_id=fact.contradiction_group,
                co_members=tuple(_co_member(member) for member in returned),
                returned=len(returned),
                total=len(others),
            )
        return fact.model_copy(update=update) if update else fact

    def _confirm_claims(
        self,
        *,
        deployment_id: UUID,
        claim_ids: tuple[UUID, ...],
        current_only: bool = True,
        entity_ids: tuple[UUID, ...] = (),
        documents: DocumentSearchFilters | None = None,
        scope: TextScope | None = None,
    ) -> tuple[tuple[EvidenceResult, ...], int, dict[UUID, int]]:
        """Confirm claim content and any entity scope in one PostgreSQL read.

        With ``documents`` (D134) each claim is re-checked for a live
        occurrence in a matching document version; the evidence is still the
        claim's origin occurrence.

        With a D140 ``scope`` each claim is re-checked against the time scope
        (§3.4): a claim of an undeclared lineage by today's currency rule and
        returned at its origin, a claim of a periodised lineage through its
        occurrences in the selected versions, which become the returned
        evidence (one per selected version, by effective start).
        """
        if not claim_ids:
            return (), 0, {}
        if entity_ids and not current_only:
            raise ValueError("entity-scoped historical claim hydration is unsupported")
        if documents is not None and not current_only:
            raise ValueError("document-filtered claim hydration is current only")
        extra: dict[str, Any] = {}
        if scope is not None:
            # With ``documents`` the time scope and the filter are re-checked
            # on the same occurrence (D156 §4.3).
            statement, document_parameters = _confirm_claims_in_scope_statement(
                current_only=current_only,
                entity_scoped=bool(entity_ids),
                documents=documents,
            )
            extra.update(scope.parameters())
            extra.update(document_parameters)
        else:
            statement = (
                _CONFIRM_CLAIMS_CURRENT_SCOPED
                if entity_ids
                else _CONFIRM_CLAIMS_CURRENT
                if current_only
                else _CONFIRM_CLAIMS_HISTORY
            )
            if documents is not None:
                # D134: the filter decides inclusion only. The claim is
                # re-checked for a live occurrence in a matching version, and
                # the evidence is its origin occurrence, as without a filter.
                occurrence_sql, document_parameters = matching_occurrence_exists(
                    filters=documents, claim="c.claim_id", prefix="documents_"
                )
                extra.update(document_parameters)
                statement = text(f"{statement.text}  AND {occurrence_sql}\n")
            if current_only:
                # D159: a source archive's claims stay current until its
                # cycle settles; they are still hidden unless asked for.
                hidden = archived_lineage_hidden(filters=documents, doc="c.doc_id")
                statement = text(f"{statement.text}  AND {hidden}\n")
        rows: list[RowMapping] = []
        occurrences: dict[UUID, list[ClaimOccurrence]] = {}
        # Multiple chunks are one answer, so they must observe one database
        # snapshot rather than mixing currency states across round trips.
        with self._consistent_read() as connection:
            for batch in batched(claim_ids, INTERACTIVE_HYDRATION_BATCH_SIZE):
                rows.extend(
                    connection.execute(
                        statement,
                        {
                            "deployment_id": deployment_id,
                            "claim_ids": list(batch),
                            "entity_ids": list(entity_ids),
                            **extra,
                        },
                    )
                    .mappings()
                    .all()
                )
            periodised = tuple(row["claim_id"] for row in rows if row.get("periodised"))
            if scope is not None and periodised:
                occurrences = _selected_occurrences(
                    connection=connection,
                    deployment_id=deployment_id,
                    claim_ids=periodised,
                    scope=scope,
                    documents=documents,
                )
        confirmed = {row["claim_id"]: row for row in rows}
        coverage = {
            claim_id: int(row.get("coverage") or 0)
            for claim_id, row in confirmed.items()
        }
        results: list[EvidenceResult] = []
        for claim_id in claim_ids:
            row = confirmed.get(claim_id)
            if row is None:
                continue
            values = {
                key: value
                for key, value in dict(row).items()
                if key not in {"coverage", "periodised"}
            }
            if row.get("periodised") and scope is not None:
                selected = occurrences.get(claim_id)
                if not selected:
                    continue  # its selected occurrence vanished after nomination
                first = selected[0]
                values.update(
                    {
                        "chunk_id": first.chunk_id,
                        "char_start": first.char_start,
                        "char_end": first.char_end,
                        "evidence_spans": first.evidence_spans,
                        "version_id": first.version_id,
                        "representation_id": first.representation_id,
                        "effective": first.effective,
                        "occurrences": tuple(selected),
                    }
                )
            results.append(EvidenceResult.model_validate(values))
        return tuple(results), len(claim_ids) - len(results), coverage

    def _confirm_chunks(
        self,
        *,
        deployment_id: UUID,
        chunk_ids: tuple[UUID, ...],
        entity_ids: tuple[UUID, ...] = (),
        documents: DocumentSearchFilters | None = None,
        scope: TextScope | None = None,
        include_archived: bool = False,
    ) -> tuple[tuple[ChunkEvidenceResult, ...], int, dict[UUID, int]]:
        """Confirm chunk content and any entity scope, then hydrate P1 bodies.

        A chunk of any live ready version confirms when it lies in that
        version's current reading (D140 §3.3); a D140 ``scope`` additionally
        requires its version to be in force for the scope. With ``documents``
        (D134) the document filter is re-checked at confirmation, so metadata
        that changed after nomination drops the chunk (counted in
        ``dropped_by_hydration``) instead of returning it.
        """
        if not chunk_ids:
            return (), 0, {}
        statement = _CONFIRM_CHUNKS_SCOPED if entity_ids else _CONFIRM_CHUNKS
        extra: dict[str, Any] = {}
        # D159: an archived document's passage confirms only on request (the
        # documents filter decides when there is one).
        predicates: list[str] = (
            []
            if include_archived
            else [archived_lineage_hidden(filters=None, doc="ch.doc_id")]
        )
        if documents is not None:
            version_sql, document_parameters = live_version_matches(
                filters=documents, version="ch.version_id", prefix="documents_"
            )
            predicates = [version_sql]
            extra.update(document_parameters)
        if scope is not None:
            predicates.append(version_selected(version="ch.version_id"))
            extra.update(scope.parameters())
        if predicates:
            statement = text(
                statement.text + "".join(f"  AND {item}\n" for item in predicates)
            )
        rows: list[RowMapping] = []
        effective: dict[UUID, tuple[EffectiveInterval, ...]] = {}
        with self._consistent_read() as connection:
            for batch in batched(chunk_ids, INTERACTIVE_HYDRATION_BATCH_SIZE):
                rows.extend(
                    connection.execute(
                        statement,
                        {
                            "deployment_id": deployment_id,
                            "chunk_ids": list(batch),
                            "entity_ids": list(entity_ids),
                            **extra,
                        },
                    )
                    .mappings()
                    .all()
                )
            effective = _effective_by_version(
                connection=connection,
                deployment_id=deployment_id,
                doc_ids=tuple({row["doc_id"] for row in rows}),
            )
        confirmed = {row["chunk_id"]: row for row in rows}
        coverage = {
            chunk_id: int(row.get("coverage") or 0)
            for chunk_id, row in confirmed.items()
        }
        texts = self._search_index.chunk_texts(
            deployment_id=str(deployment_id),
            chunk_ids=tuple(str(item) for item in confirmed),
            policy_generation=self._policy_generation,
            embedder_generation=self._embedder_generation,
        )
        results: list[ChunkEvidenceResult] = []
        for chunk_id in chunk_ids:
            row = confirmed.get(chunk_id)
            projected = texts.get(str(chunk_id))
            if row is None or projected is None:
                continue
            location_header = row.get("location_header") or row.get("context_prefix")
            chunk_text = projected.indexed_text
            if projected.section_role != row["section_role"]:
                continue
            results.append(
                ChunkEvidenceResult(
                    chunk_id=chunk_id,
                    doc_id=row["doc_id"],
                    version_id=row["version_id"],
                    representation_id=row["representation_id"],
                    chunk_text=chunk_text,
                    context_prefix=location_header,
                    char_start=row["char_start"],
                    char_end=row["char_end"],
                    section_role=row["section_role"],
                    document_title=row["document_title"],
                    source_kind=row["source_kind"],
                    source_modified_at=row["source_modified_at"],
                    published_at=row["published_at"],
                    effective=effective.get(row["version_id"], ()),
                    served_version=bool(row["served_version"]),
                )
            )
        return tuple(results), len(chunk_ids) - len(results), coverage

    def _confirm_observations(
        self,
        *,
        deployment_id: UUID,
        entity_id: UUID,
        observation_ids: tuple[UUID, ...],
        as_of: datetime,
    ) -> tuple[tuple[dict[str, object], ...], int]:
        """The D48 confirmation hop for observation nominations."""
        if not observation_ids:
            return (), 0
        rows: list[RowMapping] = []
        with self._consistent_read() as connection:
            for batch in batched(observation_ids, INTERACTIVE_HYDRATION_BATCH_SIZE):
                rows.extend(
                    connection.execute(
                        _CONFIRM_OBSERVATIONS,
                        {
                            "deployment_id": deployment_id,
                            "entity_id": entity_id,
                            "observation_ids": list(batch),
                            "as_of": as_of,
                            # "at" the confirmed instant; for a current
                            # lookup that instant is the evaluation instant.
                            # Ranked confirmation reads current belief through
                            # the projection (same as a first browse page).
                            **_lookup_scope(
                                valid_at=as_of, evaluated_at=as_of, pinned_belief=False
                            ).parameters(),
                        },
                    )
                    .mappings()
                    .all()
                )
        confirmed = {row["fact_id"]: dict(row) for row in rows}
        results = tuple(
            confirmed[observation_id]
            for observation_id in observation_ids
            if observation_id in confirmed
        )
        return results, len(observation_ids) - len(results)

    def _embedding_resolve_hits(
        self, *, deployment_id: UUID, name: str
    ) -> tuple[tuple[_ResolveHit, ...], bool, str | None] | Envelope:
        """Return T3 profile neighbors, or a terminal negative when none qualify.

        The semantic channel embeds the query string and ranks current entity
        profiles. A score at or below the write-path reject band is not a
        candidate. Several scores above it stay ranked candidates; this path
        never calls the adjudicator. An unpublished entity channel is a
        boundary, because the tier did not run.
        """
        search_entities = getattr(self._search_index, "search_entities_scored", None)
        if not callable(search_entities):
            return _embedding_channel_boundary()
        channel_ready = getattr(self._search_index, "entity_semantic_ready", None)
        if callable(channel_ready) and not channel_ready(
            deployment_id=str(deployment_id)
        ):
            return _embedding_channel_boundary()
        try:
            nominations = cast(
                "tuple[P1Nomination, ...]",
                search_entities(
                    deployment_id=str(deployment_id),
                    vector=self._embed(
                        query=name,
                        call_site=SurfaceCallSite.RESOLVE_ENTITY,
                        deployment_id=deployment_id,
                    ),
                    k=QUERY_RESOLVE_CANDIDATE_LIMIT + 1,
                ),
            )
        except (  # error-contract: expected disclosed projection boundary
            P1SearchUnavailableError
        ):
            _logger.warning(
                "The query search projection is unavailable.",
                extra={"error_code": "search_projection_unavailable"},
            )
            return _embedding_channel_boundary()
        account = search_account(nominations)
        stop_reason = (
            None if account.termination.complete else f"p1_{account.termination.value}"
        )
        # The channel returns this window in descending score order. Once the
        # tail is at or below the reject band, every later neighbor is too, so
        # a below-band row does not hide an above-band candidate past the cap.
        kept = tuple(
            nomination
            for nomination in nominations
            if nomination.score > QUERY_RESOLVE_T3_FLOOR
        )
        truncated = len(kept) > QUERY_RESOLVE_CANDIDATE_LIMIT
        kept = kept[:QUERY_RESOLVE_CANDIDATE_LIMIT]
        if not kept:
            return _resolve_miss(name=name, account=account)
        score_by_id = {UUID(item.item_id): item.score for item in kept}
        with self._read() as connection:
            rows = (
                connection.execute(
                    _CONFIRM_CONTEXT_ENTITIES,
                    {"deployment_id": deployment_id, "entity_ids": list(score_by_id)},
                )
                .mappings()
                .all()
            )
        hits = tuple(
            _ResolveHit(
                entity_id=row["entity_id"],
                canonical_name=row["canonical_name"],
                tier="T3",
                score=score_by_id[row["entity_id"]],
            )
            for row in rows
            if row["entity_id"] in score_by_id
        )
        if not hits:
            return _resolve_miss(name=name, account=account)
        return hits, truncated, stop_reason

    def _embed(
        self, *, query: str, call_site: SurfaceCallSite, deployment_id: UUID
    ) -> tuple[float, ...]:
        """Embed identical text once per engine/deployment in this request."""
        scope = current_surface_scope()
        if scope is None:
            return self._embed_uncached(
                query=query, call_site=call_site, deployment_id=deployment_id
            )
        key = (self, deployment_id, self._embedding_model, query, P1_VECTOR_DIMENSIONS)
        with scope.work.embedding_lock:
            if key not in scope.work.embedding_vectors:
                scope.work.embedding_vectors[key] = self._embed_uncached(
                    query=query, call_site=call_site, deployment_id=deployment_id
                )
            return scope.work.embedding_vectors[key]

    def _embed_uncached(
        self, *, query: str, call_site: SurfaceCallSite, deployment_id: UUID
    ) -> tuple[float, ...]:
        """Make and meter one provider call; failures never enter the cache."""
        try:
            response = self._model_provider.embed(
                request=EmbeddingRequest(
                    model=self._embedding_model,
                    texts=(query,),
                    dimensions=P1_VECTOR_DIMENSIONS,
                )
            )
        except ProviderCallError as error:
            if error.usage is not None and self._surface_cost is not None:
                self._surface_cost.record(
                    usage=error.usage,
                    outcome=SurfaceCostOutcome.PROVIDER_ERROR,
                    call_site=call_site,
                    deployment_id=deployment_id,
                )
            raise
        if self._surface_cost is not None:
            self._surface_cost.record(
                usage=response.usage,
                outcome=SurfaceCostOutcome.OK,
                call_site=call_site,
                deployment_id=deployment_id,
            )
        return response.vectors[0]


def _lookup_scope(
    *, valid_at: datetime | None, evaluated_at: datetime, pinned_belief: bool = True
) -> TextScope:
    """The §8.1 gate scope of a lookup: ``at`` its valid instant, else current.

    Browse pages always pin ``believed_at`` to the evaluation clock (page one
    pins the DB ``now()``; later pages reuse the cursor) so the as-of evidence
    gate is the same predicate on every page (D154). Ranked confirmation keeps
    ``pinned_belief=False`` and reads current belief through the projection.
    """
    return TextScope.of(
        time=None if valid_at is None else AtFactTime(at=valid_at),
        evaluated_at=evaluated_at,
        believed_at=evaluated_at if pinned_belief else None,
    )


def _nomination_scope(
    *, documents: DocumentSearchFilters | None, time: TextScope | None
) -> dict[str, Any]:
    """The optional nomination arguments, present only when they restrict."""
    scope: dict[str, Any] = {}
    if documents is not None:
        scope["documents"] = documents
    if time is not None:
        scope["time"] = time
    return scope


def _validate_nomination_request(*, k: int, channel: str) -> None:
    """Reject unbounded or misspelled projection-search requests."""
    if not 1 <= k <= 400:
        raise ValueError("nomination k must be between 1 and 400")
    if channel not in {"semantic", "bm25"}:
        raise ValueError(
            f"unknown retrieval channel {channel!r}; use 'semantic' or 'bm25'"
        )


def _validate_batch_b_k(*, k: int) -> None:
    """Enforce the bounded legacy query helpers' shared result limit."""
    if not 1 <= k <= 50:
        raise ValueError("k must be between 1 and 50")


def _validate_facts_context_bounds(*, k: int, evidence_per_fact: int) -> None:
    """Enforce the fact-context result and per-stance evidence bounds."""
    if not 1 <= k <= MAX_CONTEXT_K:
        raise ValueError(f"facts_context k must be between 1 and {MAX_CONTEXT_K}")
    if not 1 <= evidence_per_fact <= 5:
        raise ValueError("evidence_per_fact must be between 1 and 5")


def _validate_default_facts_context_hops(*, hops: int) -> None:
    """Keep the ordinary neighborhood recipe inside its measured depth."""
    if not 1 <= hops <= 2:
        raise ValueError("facts_context hops must be between 1 and 2")


def _validate_default_facts_context_anchor_count(*, anchors: tuple[UUID, ...]) -> None:
    """Reserve one combined-scope slot for the required graph neighborhood."""
    if len(anchors) >= CONTEXT_ENTITY_LIMIT:
        raise ValueError("default facts_context accepts at most 19 anchor entity_ids")


def _validate_optional_predicate(*, predicate: str | None) -> None:
    """Accept every stored predicate spelling while rejecting empty filters."""
    if predicate is not None and not 1 <= len(predicate) <= 200:
        raise ValueError("predicate must contain between 1 and 200 characters")


def _fuse_fact_nominations(
    *,
    channels: tuple[tuple[P1Nomination, ...], ...],
    limit: int,
    extra_accounts: tuple[P1SearchAccount, ...] = (),
) -> P1SearchResult:
    """Fuse fact coordinates without confusing relation/observation UUIDs.

    The fused result carries every contributing search's account (D142 §8.6).
    """
    scores: dict[tuple[str, str], float] = {}
    for channel in channels:
        seen: set[tuple[str, str]] = set()
        for item in channel:
            if item.qualifier not in {"relation", "observation"}:
                continue
            key = (item.qualifier, item.item_id)
            if key in seen:
                continue
            seen.add(key)
            scores[key] = scores.get(key, 0.0) + 1.0 / (DEFAULT_RRF_K + item.rank)
    ranked = sorted(scores.items(), key=lambda item: (-item[1], *item[0]))[:limit]
    return P1SearchResult(
        (
            P1Nomination(
                item_id=key[1], rank=rank, score=score, channel="rrf", qualifier=key[0]
            )
            for rank, (key, score) in enumerate(ranked, start=1)
        ),
        account=merge_accounts(
            [*(search_account(channel) for channel in channels), *extra_accounts]
        ),
    )


def _facts_context_confirmation_batch_size(*, k: int) -> int:
    """Bound each confirmation batch while allowing a truncation sentinel."""
    return min(
        FACTS_CONTEXT_CONFIRMATION_BATCH_SIZE,
        max(FACTS_CONTEXT_CONFIRMATION_MIN_BATCH_SIZE, k + 1),
    )


def _nomination_stopped_early(envelope: Envelope) -> bool:
    """Whether a nomination channel stopped on a D142 bound (§8.6 propagation)."""
    truncation = envelope.truncation
    return (
        truncation is not None
        and truncation.truncated
        and (truncation.reason or "").startswith("p1_")
    )


def _channel_stop_reason(*channels: Envelope) -> str | None:
    """The first D142 stop reason among nomination channels (§8.6)."""
    for channel in channels:
        if _nomination_stopped_early(channel) and channel.truncation is not None:
            return channel.truncation.reason
    return None


def _bound_testimony_result(
    *,
    envelope: Envelope,
    k: int,
    nomination_exhausted: bool,
    stop_reason: str | None = None,
) -> Envelope:
    """Apply one testimony list's public cap with an explicit D49 marker."""
    if envelope.evidence and envelope.chunks:
        raise ValueError("one testimony result cannot mix claims and chunks")
    records = envelope.evidence or envelope.chunks
    selected = records[:k]
    selected_ids = {
        record.claim_id if isinstance(record, EvidenceResult) else record.chunk_id
        for record in selected
    }
    return envelope.model_copy(
        update={
            "evidence": selected if envelope.evidence else (),
            "chunks": selected if envelope.chunks else (),
            "ranking": tuple(
                item for item in envelope.ranking if item.item_id in selected_ids
            ),
            "truncation": Truncation(
                truncated=len(records) > k or nomination_exhausted,
                returned=len(selected),
                estimated_total=len(records),
                total_is_exact=not nomination_exhausted,
                reason=stop_reason,
            ),
            # review r1 P1-1: never known_empty after a channel stopped early
            "negative": envelope.negative
            if records or stop_reason is None
            else Negative(
                kind=NegativeKind.BOUNDARY,
                explanation=(
                    "a nomination channel stopped on its work bound"
                    f" ({stop_reason}) before any candidate confirmed"
                ),
                workaround="narrow the query or add filters, then retry",
            ),
        }
    )


def _validate_context_entity_ids(*, entity_ids: tuple[UUID, ...]) -> tuple[UUID, ...]:
    """Validate the optional closed survivor-anchor list before retrieval."""
    if len(entity_ids) > CONTEXT_ENTITY_LIMIT:
        raise ValueError(f"entity_ids accepts at most {CONTEXT_ENTITY_LIMIT} UUIDs")
    if len(set(entity_ids)) != len(entity_ids):
        raise ValueError("entity_ids must contain unique UUIDs")
    return entity_ids


def _context_entities_are_current(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> bool:
    """Confirm every supplied ID as a current survivor in this deployment."""
    return _current_context_entity_ids(
        connection=connection, deployment_id=deployment_id, entity_ids=entity_ids
    ) == set(entity_ids)


def _current_context_entity_ids(
    *, connection: Connection, deployment_id: UUID, entity_ids: tuple[UUID, ...]
) -> set[UUID]:
    """Return the subset that still names current survivors in this deployment."""
    if not entity_ids:
        return set()
    confirmed = connection.execute(
        _CONFIRM_CONTEXT_ENTITIES,
        {"deployment_id": deployment_id, "entity_ids": list(entity_ids)},
    ).mappings()
    return {row["entity_id"] for row in confirmed}


def _fact_time_parameters(
    *, time: FactTime, evaluated_at: datetime
) -> dict[str, object]:
    """Render the discriminated time selector into fixed SQL parameters.

    The same selector is the D140 §8.1 evidence-gate scope, so its window
    parameters ride along.
    """
    return {
        "time_mode": time.mode,
        "evaluated_at": evaluated_at,
        "at": time.at if isinstance(time, AtFactTime) else None,
        "from": time.from_ if isinstance(time, OverlapFactTime) else None,
        "to": time.to if isinstance(time, OverlapFactTime) else None,
        **TextScope.of(time=time, evaluated_at=evaluated_at).parameters(),
    }


def _confirm_facts_context(
    *,
    connection: Connection,
    deployment_id: UUID,
    candidate_keys: tuple[tuple[str, UUID], ...],
    time: FactTime,
    evaluated_at: datetime,
    entity_ids: tuple[UUID, ...],
    ranking_entity_ids: tuple[UUID, ...],
    predicate: str | None,
    deadline: float,
    documents: DocumentSearchFilters | None = None,
) -> tuple[RowMapping, ...]:
    """Re-confirm exact nominated identities, time, anchors and filter by fact kind.

    ``documents`` (resolved) is re-checked as the D156 §4.3 fact eligibility:
    live support from a matching document on an occurrence in scope.
    """
    if not candidate_keys:
        return ()
    nomination_rank = {key: rank for rank, key in enumerate(candidate_keys, start=1)}
    confirmed: list[RowMapping] = []
    for fact_kind in ("relation", "observation"):
        fact_ids = [fact_id for kind, fact_id in candidate_keys if kind == fact_kind]
        if not fact_ids:
            continue
        statement = _CONFIRM_FACTS_CONTEXT_BY_KIND[fact_kind]
        document_parameters: dict[str, Any] = {}
        if documents is not None:
            supported_sql, document_parameters = fact_supported_matching(
                filters=documents,
                fact_kind=f"'{fact_kind}'",
                fact_id="fact.fact_id",
                prefix="documents_",
            )
            statement = _confirm_facts_context_statement(
                fact_kind=fact_kind, documents_sql=f"\n      AND {supported_sql}"
            )
        _configure_facts_context_connection(connection=connection, deadline=deadline)
        rows = connection.execute(
            statement,
            {
                "deployment_id": deployment_id,
                "fact_ids": fact_ids,
                "entity_ids": list(entity_ids),
                "ranking_entity_ids": list(ranking_entity_ids),
                "predicate": predicate,
                **_fact_time_parameters(time=time, evaluated_at=evaluated_at),
                **document_parameters,
            },
        ).mappings()
        confirmed.extend(rows)
    return tuple(
        sorted(
            confirmed,
            key=lambda row: (
                -int(row["coverage"]),
                nomination_rank[(str(row["kind"]), row["fact_id"])],
                str(row["kind"]),
                str(row["fact_id"]),
            ),
        )
    )


def _facts_context_evidence(
    *,
    connection: Connection,
    deployment_id: UUID,
    fact_rows: tuple[RowMapping, ...],
    evidence_per_fact: int,
    deadline: float,
    scope: TextScope,
    documents: DocumentSearchFilters | None = None,
) -> Sequence[RowMapping]:
    """Read representative in-scope D54 evidence within the operation budget.

    With ``documents`` every row says whether its lineage matches the filter
    and how many lineages of its stance match (D156 §4.4).
    """
    _configure_facts_context_connection(connection=connection, deadline=deadline)
    statement = _CURRENT_FACT_EVIDENCE
    document_parameters: dict[str, Any] = {}
    if documents is not None:
        in_filter_sql, document_parameters = matching_occurrence_exists(
            filters=documents,
            claim="evidence.claim_id",
            prefix="documents_",
            in_scope="evidence",
        )
        statement = _fact_evidence_statement(in_filter_sql=in_filter_sql)
    return (
        connection.execute(
            statement,
            {
                "deployment_id": deployment_id,
                "fact_ids": [row["fact_id"] for row in fact_rows],
                "fact_kinds": [row["kind"] for row in fact_rows],
                "per_stance_limit": evidence_per_fact,
                **scope.parameters(),
                **document_parameters,
            },
        )
        .mappings()
        .all()
    )


def _configure_facts_context_connection(
    *, connection: Connection, deadline: float, now: float | None = None
) -> None:
    """Apply planner controls and the remaining whole-operation time budget."""
    remaining = deadline - (monotonic() if now is None else now)
    if remaining <= 0:
        raise TimeoutError("facts_context exhausted its PostgreSQL operation budget")
    timeout_ms = max(1, math.floor(remaining * 1_000))
    connection.exec_driver_sql(
        f"SET LOCAL statement_timeout = '{timeout_ms}ms'"  # noqa: S608
    )
    connection.exec_driver_sql(
        f"SET LOCAL transaction_timeout = '{timeout_ms}ms'"  # noqa: S608
    )
    connection.exec_driver_sql("SET LOCAL jit = off")
    connection.exec_driver_sql("SET LOCAL max_parallel_workers_per_gather = 0")


def _fact_temporal_scope(*, time: FactTime, evaluated_at: datetime):
    """Build the exact D87 temporal-scope variant for one fact response."""
    if isinstance(time, CurrentFactTime):
        return CurrentTemporalScope(evaluated_at=evaluated_at, believed_at=evaluated_at)
    if isinstance(time, AtFactTime):
        return AtTemporalScope(
            at=time.at, evaluated_at=evaluated_at, believed_at=evaluated_at
        )
    if isinstance(time, OverlapFactTime):
        return OverlapTemporalScope.model_validate(
            {
                "from": time.from_,
                "to": time.to,
                "evaluated_at": evaluated_at,
                "believed_at": evaluated_at,
            }
        )
    return HistoryTemporalScope(evaluated_at=evaluated_at, believed_at=evaluated_at)


def _facts_context_graph_clocks(
    *, time: FactTime, evaluated_at: datetime
) -> tuple[datetime | None, datetime | None]:
    """Select paired operation-entry clocks for live graph traversal."""
    if isinstance(time, AtFactTime):
        return time.at, evaluated_at
    if isinstance(time, CurrentFactTime):
        return evaluated_at, evaluated_at
    raise ValueError("overlap and history fact scopes have no single graph instant")


def _facts_context_graph_boundary(
    *,
    time: FactTime,
    evaluated_at: datetime,
    explanation: str,
    freshness: Freshness | None = None,
    workaround: str = "restore live graph access or use direct lookup/search primitives",
) -> Envelope:
    """Expose an unavailable graph dependency without widening fact scope."""
    return _envelope(
        grain=Grain.FACT,
        temporal_scope=_fact_temporal_scope(time=time, evaluated_at=evaluated_at),
        freshness=freshness or _freshness(at=evaluated_at),
        negative=Negative(
            kind=NegativeKind.BOUNDARY, explanation=explanation, workaround=workaround
        ),
    )


def _unknown_context_entity(
    *, grain: Grain, evaluated_at: datetime, temporal_scope: object | None = None
) -> Envelope:
    """Return the same opaque negative for absent, retired, forgotten, or foreign IDs."""
    return _envelope(
        grain=grain,
        temporal_scope=temporal_scope
        or current_temporal_scope(evaluated_at=evaluated_at),
        freshness=_freshness(at=evaluated_at),
        negative=Negative(
            kind=NegativeKind.UNKNOWN_ENTITY,
            explanation="one or more entity IDs are not current survivor identities",
            workaround="call resolve_entity and retry with returned entity IDs",
        ),
    )


def _account_truncation(
    account: P1SearchAccount, *, returned: int
) -> Truncation | None:
    """Disclose a filled top-k or early-stopped search (D142 §8.6 / D154)."""
    if account.termination is P1Termination.EXHAUSTED:
        return None
    return Truncation(
        truncated=True,
        returned=returned,
        estimated_total=max(returned, account.confirmed),
        total_is_exact=False,
        reason=f"p1_{account.termination.value}",
    )


def _empty_negative(
    account: P1SearchAccount, *, explanation: str, workaround: str | None
) -> Negative:
    """``known_empty`` only after every contributing search proved exhaustion."""
    if account.termination.complete:
        return Negative(
            kind=NegativeKind.KNOWN_EMPTY,
            explanation=explanation,
            workaround=workaround,
        )
    return Negative(
        kind=NegativeKind.BOUNDARY,
        explanation=(
            "the search stopped on its work bound"
            f" ({account.termination.value}) before finding a match"
        ),
        workaround="narrow the query or add filters, then retry",
    )


def _report_query_read_failure(*, error: Exception) -> None:
    """Report a consumed query failure without including caller or database text."""
    exception_type = type(error).__name__
    if isinstance(error, GraphBusyError):
        _logger.warning(
            "The live graph has no free query slot.",
            extra={
                "error_code": "graph_capacity_exhausted",
                "exception_type": exception_type,
            },
        )
    elif isinstance(error, GraphHydrationError):
        _logger.error(
            "The live graph result did not match its rows.",
            extra={
                "error_code": "graph_hydration_mismatch",
                "exception_type": exception_type,
            },
        )
    elif _deadline_expired(error):
        _logger.warning(
            "The query reached its database time budget.",
            extra={
                "error_code": "query_budget_exceeded",
                "exception_type": exception_type,
            },
        )
    else:
        _logger.error(
            "The query database operation failed.",
            extra={
                "error_code": "query_database_failed",
                "exception_type": exception_type,
            },
        )


def _deadline_expired(error: Exception) -> bool:
    """Whether a read failed on the operation budget, not on a defect."""
    if isinstance(error, DBAPIError):
        # 57014 query_canceled (statement_timeout); 25P04 transaction_timeout,
        # which supersedes an equal statement timeout (review r2 P1-3).
        return getattr(error.orig, "sqlstate", None) in {"57014", "25P04"}
    return True


def _entity_scope_too_broad(*, grain: Grain, explanation: str) -> Envelope:
    """The typed boundary for an entity scope beyond the work budget (§8.4)."""
    return _envelope(
        grain=grain,
        freshness=_freshness(),
        truncation=Truncation(
            truncated=True,
            returned=0,
            estimated_total=0,
            total_is_exact=False,
            reason="entity_scope_too_broad",
        ),
        negative=Negative(
            kind=NegativeKind.BOUNDARY,
            explanation=explanation,
            workaround="anchor on fewer or more specific entities, or add filters",
        ),
    )


def _operation_deadline_boundary(*, grain: Grain) -> Envelope:
    """The operation ran out of its database budget (D142 §8.6)."""
    return _envelope(
        grain=grain,
        freshness=_freshness(),
        truncation=Truncation(
            truncated=True,
            returned=0,
            estimated_total=0,
            total_is_exact=False,
            reason="p1_deadline",
        ),
        negative=Negative(
            kind=NegativeKind.BOUNDARY,
            explanation="the operation could not finish inside its database budget",
            workaround="narrow the query or add filters, then retry",
        ),
    )


def _scored_nomination_envelope(
    *, nominations: tuple[P1Nomination, ...], empty_explanation: str
) -> Envelope:
    """Convert scored P1 nominations to the engine's ranking envelope.

    D142 §8.6: a search that stopped on a bound is disclosed as truncated and
    an empty result is ``known_empty`` only when the search was complete.
    """
    ranking = tuple(
        RankedItem(
            item_id=UUID(item.item_id),
            score=item.score,
            signals={"source_rank": float(item.rank)},
        )
        for item in nominations
    )
    account = search_account(nominations)
    complete = account.termination.complete
    truncation = (
        None
        if complete
        else Truncation(
            truncated=True,
            returned=len(ranking),
            estimated_total=max(len(ranking), account.confirmed),
            total_is_exact=False,
            reason=f"p1_{account.termination.value}",
        )
    )
    negative = None
    if not ranking:
        negative = (
            Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation=empty_explanation,
                workaround="broaden the query or remove entity anchors",
            )
            if complete
            else Negative(
                kind=NegativeKind.BOUNDARY,
                explanation=(
                    "the search stopped on its work bound"
                    f" ({account.termination.value}) before finding a match"
                ),
                workaround="narrow the query or add filters, then retry",
            )
        )
    return _envelope(
        grain=Grain.EVIDENCE,
        temporal_scope=current_temporal_scope(),
        ranking=ranking,
        freshness=_freshness(),
        truncation=truncation,
        negative=negative,
    )


def _select_fact_evidence(
    *,
    fact_keys: Sequence[tuple[str, UUID]],
    evidence_by_fact_stance: dict[tuple[str, UUID, str], list[RowMapping]],
    evidence_per_fact: int,
    budget: int,
) -> tuple[RowMapping, ...]:
    """Allocate two-stance evidence fairly within the hard envelope budget.

    Each rank round visits every returned fact and both stances before taking
    another claim from any fact. Because the budget is at least twice k,
    the first round always gives every backed fact at least one association;
    when both stances exist it also exposes both before adding depth.
    """
    selected: list[RowMapping] = []
    for rank in range(evidence_per_fact):
        for fact_kind, fact_id in fact_keys:
            for stance in _EVIDENCE_STANCES:
                candidates = evidence_by_fact_stance.get(
                    (fact_kind, fact_id, stance), []
                )
                if rank < len(candidates):
                    selected.append(candidates[rank])
                    if len(selected) == budget:
                        return tuple(selected)
    return tuple(selected)


def _bounded_truncation(*, returned: int, total: int, k: int) -> Truncation:
    """Disclose an exact list total and whether its public k cap elided rows."""
    return Truncation(
        truncated=total > k,
        returned=returned,
        estimated_total=total,
        total_is_exact=True,
    )


def _normalize_hybrid_text(*, value: str) -> str:
    """Batch E's operation-versioned exact-text grouping normalizer.

    The transformation order is binding: NFKC, casefold, whitespace-run
    collapse, then removal of leading and trailing Unicode punctuation. It
    deliberately performs no stemming, lemmatization, or semantic matching.
    """
    normalized = unicodedata.normalize("NFKC", value).casefold()
    collapsed = " ".join(normalized.split())
    start = 0
    end = len(collapsed)
    while start < end and unicodedata.category(collapsed[start]).startswith("P"):
        start += 1
    while end > start and unicodedata.category(collapsed[end - 1]).startswith("P"):
        end -= 1
    return collapsed[start:end]


def _group_claim_evidence(
    *, evidence: Sequence[EvidenceResult]
) -> tuple[EvidenceResult, ...]:
    """Group repeated testimony only when text, both clocks and attribution agree."""
    grouped: dict[tuple[object, ...], list[EvidenceResult]] = {}
    for record in evidence:
        key = (
            _normalize_hybrid_text(value=record.claim_text),
            record.asserted_at,
            record.claim_valid_from,
            record.claim_valid_until,
            record.claim_valid_precision,
            record.claim_valid_kind,
            record.is_attributed,
            record.is_current_testimony,
        )
        grouped.setdefault(key, []).append(record)
    return tuple(
        members[0].model_copy(
            update={
                "corroboration_count": len({member.doc_id for member in members}),
                "grouped_claim_ids": tuple(member.claim_id for member in members),
            }
        )
        for members in grouped.values()
    )


def _cosine_similarity(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Cosine similarity for one bounded query/candidate vector pair."""
    if len(a) != len(b):
        raise ValueError("claim vector dimension differs from the query embedding")
    a_norm = math.sqrt(sum(value * value for value in a))
    b_norm = math.sqrt(sum(value * value for value in b))
    if a_norm == 0 or b_norm == 0:
        return 0.0
    return sum(left * right for left, right in zip(a, b, strict=True)) / (
        a_norm * b_norm
    )


def _nomination_envelope(*, ids: Sequence[str], empty_explanation: str) -> Envelope:
    """Represent ordered projection IDs without claiming they are hydrated.

    D142 §8.6: an early-stopped search is disclosed as truncated, and an empty
    one is ``known_empty`` only when the search was complete.
    """
    ranking = tuple(
        RankedItem(
            item_id=UUID(item),
            score=1.0 / position,
            signals={"source_rank": float(position)},
        )
        for position, item in enumerate(ids, start=1)
    )
    account = search_account(ids)
    complete = account.termination.complete
    negative = None
    if not ranking:
        negative = (
            Negative(
                kind=NegativeKind.KNOWN_EMPTY,
                explanation=empty_explanation,
                workaround="broaden the query or inspect the source artifacts",
            )
            if complete
            else Negative(
                kind=NegativeKind.BOUNDARY,
                explanation=(
                    "the search stopped on its work bound"
                    f" ({account.termination.value}) before finding a match"
                ),
                workaround="narrow the query or add filters, then retry",
            )
        )
    return _envelope(
        grain=Grain.EVIDENCE,
        ranking=ranking,
        freshness=_freshness(),
        truncation=None
        if complete
        else Truncation(
            truncated=True,
            returned=len(ranking),
            estimated_total=max(len(ranking), account.confirmed),
            total_is_exact=False,
            reason=f"p1_{account.termination.value}",
        ),
        negative=negative,
    )


def _envelope(**values: object) -> Envelope:
    """Build an envelope, supplying the ordinary current scope when unstated."""
    values.setdefault("temporal_scope", current_temporal_scope())
    return Envelope.model_validate(values)


def _freshness(
    *, at: datetime | None = None, scope_pending: ScopePending | None = None
) -> Freshness:
    """The skeleton's freshness stamps: PG is live; P1 is written inline.

    The `believed_at` horizons are null (unbounded): Postgres holds full
    belief history, and under D69 the live history view keeps every relation whose
    endpoints stay emitted. A channel that grows a real finite horizon fills
    these in, and `believed_at_boundary` turns a query before it into a typed
    boundary.
    """
    return Freshness(pg_live_ts=at or datetime.now(tz=UTC), scope_pending=scope_pending)


def believed_at_boundary(
    *, believed_at: datetime | None, horizon: datetime | None
) -> Negative | None:
    """A typed boundary when a `believed_at` query predates a channel horizon.

    Belief history is not infinite on every channel: if a channel reports a
    finite `believed_at` horizon and the caller asks for an instant before
    it, that is a stated capability limit (retrieval §3) — a `boundary` that
    names the fallback, never a silently truncated answer. Null horizon
    (unbounded) never triggers it.
    """
    if believed_at is None or horizon is None or believed_at >= horizon:
        return None
    return Negative(
        kind=NegativeKind.BOUNDARY,
        explanation=(
            f"believed_at {believed_at.isoformat()} is before this channel's"
            f" retention horizon {horizon.isoformat()}"
        ),
        workaround="query a later instant, or read Postgres belief history",
    )


def _fact_result(*, row, kind: str) -> FactResult:  # noqa: ANN001
    """Build one fact-grain record from a hydrated spine row."""
    mapping = dict(row)
    return FactResult(
        fact_id=row["fact_id"],
        kind=kind,
        label=row["label"],
        evidence_count=row["evidence_count"],
        contradiction_group=mapping.get("contradiction_group"),
        support=FactSupport(mapping.get("support_state", FactSupport.CURRENT.value)),
        temporal_match=(
            TemporalMatch.CONFIRMED
            if FactWindow(
                valid_from=row["valid_from"],
                valid_until=row["valid_until"],
                valid_precision=row["valid_precision"],
            ).is_complete
            else TemporalMatch.POSSIBLE
        ),
        validity=Validity(
            valid_from=row["valid_from"],
            valid_until=row["valid_until"],
            valid_precision=row["valid_precision"],
            ingested_at=row["ingested_at"],
            invalidated_at=mapping.get("invalidated_at"),
        ),
    )


def _co_member(row: dict[str, object]) -> CoMember:
    """Build one contradiction co-member record from a live spine row.

    ``in_filter`` is present only under a ``documents`` filter (D156 §4.4).
    """
    return CoMember(
        fact_id=row["fact_id"],  # type: ignore[arg-type]
        label=row["label"],  # type: ignore[arg-type]
        evidence_count=row["evidence_count"],  # type: ignore[arg-type]
        in_documents_filter=row.get("in_filter"),  # type: ignore[arg-type]
        validity=Validity(
            valid_from=row["valid_from"],  # type: ignore[arg-type]
            valid_until=row["valid_until"],  # type: ignore[arg-type]
            valid_precision=row["valid_precision"],  # type: ignore[arg-type]
            ingested_at=row["ingested_at"],  # type: ignore[arg-type]
            invalidated_at=row["invalidated_at"],  # type: ignore[arg-type]
        ),
    )


_DOCUMENTS_ABOUT = text(
    """
    WITH mentioned AS (
        SELECT d.doc_id, d.title, d.source_kind, r.markdown_uri,
               count(DISTINCT m.mention_id) AS mention_count,
               min(m.created_at) AS first_mentioned_at,
               max(m.created_at) AS last_mentioned_at
        FROM resolution_decisions rd
        JOIN mentions m
          ON m.deployment_id = rd.deployment_id
         AND m.mention_id = rd.mention_id
        JOIN documents d
          ON d.deployment_id = m.deployment_id
         AND d.doc_id = m.doc_id
        LEFT JOIN document_versions v
          ON v.deployment_id = d.deployment_id
         AND v.version_id = d.current_version_id
        LEFT JOIN document_representations r
          ON r.deployment_id = v.deployment_id
         AND r.representation_id = v.current_representation_id
        WHERE rd.deployment_id = :deployment_id
          AND rd.entity_id = :entity_id
          AND rd.superseded_by IS NULL
          AND d.deleted_at IS NULL
          AND d.archived_at IS NULL
        GROUP BY d.doc_id, d.title, d.source_kind, r.markdown_uri
    )
    SELECT mentioned.*, count(*) OVER () AS total_count
    FROM mentioned
    ORDER BY mention_count DESC, last_mentioned_at DESC, doc_id
    LIMIT :limit
    """
)

_CLAIMS_ABOUT_CANDIDATES = text(
    """
    WITH matched AS (
        SELECT c.claim_id, max(c.asserted_at) AS asserted_at,
               max(c.ingested_at) AS ingested_at
        FROM resolution_decisions rd
        JOIN mentions m
          ON m.deployment_id = rd.deployment_id
         AND m.mention_id = rd.mention_id
        JOIN chunk_claims cc
          ON cc.deployment_id = m.deployment_id
         AND cc.chunk_id = m.chunk_id
        JOIN claims c
          ON c.deployment_id = cc.deployment_id
         AND c.claim_id = cc.claim_id
        LEFT JOIN documents d
          ON d.deployment_id = c.deployment_id
         AND d.doc_id = c.doc_id
        WHERE rd.deployment_id = :deployment_id
          AND rd.entity_id = :entity_id
          AND rd.superseded_by IS NULL
          AND c.is_current_testimony
          AND (d.doc_id IS NULL OR d.deleted_at IS NULL)
        GROUP BY c.claim_id
    )
    SELECT claim_id, count(*) OVER () AS total_count
    FROM matched
    ORDER BY asserted_at DESC NULLS LAST, ingested_at DESC, claim_id
    LIMIT :candidate_limit
    """
)

_CLAIMS_AS_OF_CANDIDATES = text(
    """
    SELECT c.claim_id, count(*) OVER () AS total_count
    FROM claims c
    LEFT JOIN documents d
      ON d.deployment_id = c.deployment_id
     AND d.doc_id = c.doc_id
    WHERE c.deployment_id = :deployment_id
      AND c.claim_valid_precision <> 'unknown'
      -- D107 §5: half-open canonical overlap with the caller's window, whose
      -- inclusive `to` arrives as an exclusive `to_exclusive` (to + 1 µs).
      AND claim_canonical_start(c.claim_valid_from, c.claim_valid_precision)
            < :to_exclusive
      AND (claim_canonical_end(c.claim_valid_from, c.claim_valid_until,
                               c.claim_valid_precision) IS NULL
           OR claim_canonical_end(c.claim_valid_from, c.claim_valid_until,
                                  c.claim_valid_precision) > :from)
      AND (d.doc_id IS NULL OR d.deleted_at IS NULL)
    ORDER BY c.claim_valid_from DESC, c.claim_id
    LIMIT :candidate_limit
    """
)

_UNSTAMPED_CLAIM_COUNT = text(
    """
    SELECT count(*)
    FROM claims
    WHERE deployment_id = :deployment_id
      AND claim_valid_precision = 'unknown'
    """
)

_CHUNK_NEIGHBORS = text(
    """
    WITH focal AS (
        SELECT ch.doc_id, ch.version_id, ch.representation_id, ch.ordinal
        FROM chunks ch
        JOIN documents d
          ON d.deployment_id = ch.deployment_id AND d.doc_id = ch.doc_id
        JOIN document_versions v
          ON v.deployment_id = ch.deployment_id AND v.version_id = ch.version_id
        JOIN document_representations r
          ON r.deployment_id = ch.deployment_id
         AND r.representation_id = ch.representation_id
        WHERE ch.deployment_id = :deployment_id
          AND ch.chunk_id = :chunk_id
          AND d.deleted_at IS NULL
          AND d.current_version_id = ch.version_id
          AND v.current_representation_id = ch.representation_id
          AND v.status = 'ready'
          AND v.deleted_at IS NULL
          AND r.status = 'ready'
    )
    SELECT ch.chunk_id, ch.ordinal
    FROM focal
    JOIN chunks ch
      ON ch.deployment_id = :deployment_id
     AND ch.doc_id = focal.doc_id
     AND ch.version_id = focal.version_id
     AND ch.representation_id = focal.representation_id
     AND ch.ordinal BETWEEN focal.ordinal - :radius AND focal.ordinal + :radius
    ORDER BY ch.ordinal, ch.chunk_id
    """
)


def _embedding_channel_boundary() -> Envelope:
    """The embedding tier was required and the semantic channel cannot answer."""
    return _envelope(
        grain=Grain.FACT,
        freshness=_freshness(),
        negative=Negative(
            kind=NegativeKind.BOUNDARY,
            explanation=(
                "entity embedding resolution is not published for this deployment"
            ),
            workaround="check spelling, or search claims and chunks",
        ),
    )


def _resolve_miss(*, name: str, account: P1SearchAccount) -> Envelope:
    """``unknown_entity`` only after the ANN tier proved it found nothing.

    An early-stopped T3 search answers a boundary with its reason instead
    (D142 §8.6, review r2 P1-4).
    """
    if account.termination.complete:
        return _unknown_entity(name=name)
    return _envelope(
        grain=Grain.FACT,
        freshness=_freshness(),
        truncation=_account_truncation(account, returned=0),
        negative=_empty_negative(
            account,
            explanation=f"nothing resolves for {name!r}",
            workaround="check spelling, try search over claims or chunks",
        ),
    )


def _unknown_entity(*, name: str) -> Envelope:
    """The typed miss after every available non-LLM tier has run."""
    return _envelope(
        grain=Grain.FACT,
        freshness=_freshness(),
        negative=Negative(
            kind=NegativeKind.UNKNOWN_ENTITY,
            explanation=f"nothing resolves for {name!r}",
            workaround="check spelling, try search over claims or chunks",
        ),
    )


def _lookup_truncation(*, returned: int, truncated: bool) -> Truncation | None:
    """Disclose that a fact lookup's `k` cap left matching rows out."""
    if not truncated:
        return None
    return Truncation(
        truncated=True,
        returned=returned,
        estimated_total=returned + 1,
        total_is_exact=False,
        reason="lookup_k_limit",
    )


def _resolve_truncation(*, returned: int, truncated: bool) -> Truncation | None:
    """Disclose a blocking cap without inventing an exact remainder."""
    if not truncated:
        return None
    return Truncation(
        truncated=True,
        returned=returned,
        estimated_total=returned + 1,
        total_is_exact=False,
        reason="resolve_candidate_limit",
    )


def _string_resolve_hits(
    *, connection: Connection, deployment_id: UUID, lemma: str
) -> tuple[tuple[_ResolveHit, ...], bool]:
    """Exact alias hits, or the write path's trigram/phonetic block when none.

    Exact hits are not capped: same-name ambiguity must stay visible (S51).
    The fuzzy block reuses the write-path floor and width, against current
    survivor aliases only, and reports when that width hid further blockers.
    Trigram hits outrank phonetic hits for the same survivor, so a name that
    reaches both tiers is returned once, as T1.
    """
    exact = (
        connection.execute(
            _RESOLVE_T0, {"deployment_id": deployment_id, "lemma": lemma}
        )
        .mappings()
        .all()
    )
    if exact:
        return (
            tuple(
                _ResolveHit(
                    entity_id=row["entity_id"],
                    canonical_name=row["canonical_name"],
                    tier="T0",
                    score=1.0,
                )
                for row in exact
            ),
            False,
        )
    connection.execute(
        _SET_TRGM_THRESHOLD, {"floor": format(QUERY_RESOLVE_TRIGRAM_FLOOR, "f")}
    )
    blocked = (
        connection.execute(
            _RESOLVE_T1_T2,
            {
                "deployment_id": deployment_id,
                "lemma": lemma,
                "floor": QUERY_RESOLVE_TRIGRAM_FLOOR,
                "limit": QUERY_RESOLVE_CANDIDATE_LIMIT + 1,
            },
        )
        .mappings()
        .all()
    )
    truncated = len(blocked) > QUERY_RESOLVE_CANDIDATE_LIMIT
    return (
        tuple(
            _ResolveHit(
                entity_id=row["entity_id"],
                canonical_name=row["canonical_name"],
                tier=row["tier"],
                score=float(row["trigram_score"]),
            )
            for row in blocked[:QUERY_RESOLVE_CANDIDATE_LIMIT]
        ),
        truncated,
    )


def _context_hit_counts(
    *,
    connection: Connection,
    deployment_id: UUID,
    candidate_ids: tuple[UUID, ...],
    context_entity_ids: tuple[UUID, ...],
) -> dict[UUID, int]:
    """Count distinct current neighbors among the caller's focal entities."""
    if not candidate_ids or not context_entity_ids:
        return {}
    return {
        row["candidate_id"]: int(row["context_hits"])
        for row in connection.execute(
            _RESOLVE_CONTEXT_HITS,
            {
                "deployment_id": deployment_id,
                "candidate_ids": list(candidate_ids),
                "context_entity_ids": list(context_entity_ids),
            },
        ).mappings()
    }


_RESOLVE_T0_SQL = """
    WITH candidates AS MATERIALIZED (
        SELECT DISTINCT alias.entity_id
        FROM memory_v1.entity_aliases_current AS alias
        WHERE alias.deployment_id = :deployment_id
          AND alias.normalized_lemma = :lemma
    )
    SELECT entity.entity_id, entity.canonical_name
    FROM candidates
    CROSS JOIN LATERAL (
        SELECT entity.entity_id, entity.canonical_name
        FROM memory_v1.entities_current AS entity
        WHERE entity.deployment_id = :deployment_id
          AND entity.entity_id = candidates.entity_id
        OFFSET 0
    ) AS entity
    """

_RESOLVE_T0 = text(_RESOLVE_T0_SQL)

_SET_TRGM_THRESHOLD = text(
    "SELECT set_config('pg_trgm.similarity_threshold', :floor, true)"
)

_RESOLVE_T1_T2_SQL = """
    WITH t1 AS (
        SELECT DISTINCT ON (alias.entity_id)
               alias.entity_id,
               similarity(alias.normalized_lemma, :lemma) AS score
        FROM memory_v1.entity_aliases_current AS alias
        WHERE alias.deployment_id = :deployment_id
          AND alias.normalized_lemma % :lemma
          AND similarity(alias.normalized_lemma, :lemma) >= :floor
        ORDER BY alias.entity_id,
                 similarity(alias.normalized_lemma, :lemma) DESC
    ),
    t2 AS (
        SELECT DISTINCT alias.entity_id
        FROM memory_v1.entity_aliases_current AS alias
        LEFT JOIN t1 ON t1.entity_id = alias.entity_id
        WHERE alias.deployment_id = :deployment_id
          AND daitch_mokotoff(alias.normalized_lemma)
              && daitch_mokotoff(:lemma)
          AND t1.entity_id IS NULL
    ),
    blocked AS MATERIALIZED (
        SELECT t1.entity_id, t1.score, 'T1'::text AS tier
        FROM t1
        UNION ALL
        SELECT t2.entity_id, 0.0::double precision, 'T2'::text
        FROM t2
    )
    SELECT entity.entity_id, entity.canonical_name,
           blocked.score AS trigram_score,
           blocked.tier
    FROM blocked
    CROSS JOIN LATERAL (
        SELECT entity.entity_id, entity.canonical_name, entity.normalized_name
        FROM memory_v1.entities_current AS entity
        WHERE entity.deployment_id = :deployment_id
          AND entity.entity_id = blocked.entity_id
        OFFSET 0
    ) AS entity
    ORDER BY blocked.score DESC,
             similarity(entity.normalized_name, :lemma) DESC,
             entity.entity_id
    LIMIT :limit
    """

_RESOLVE_T1_T2 = text(_RESOLVE_T1_T2_SQL)

_CONFIRM_CONTEXT_ENTITIES = text(
    """
    SELECT entity_id, canonical_name
    FROM memory_v1.entities_current
    WHERE deployment_id = :deployment_id
      AND entity_id = ANY(:entity_ids)
    """
)

_RESOLVE_CONTEXT_HITS = text(
    """
    SELECT candidate_id, count(DISTINCT context_entity_id) AS context_hits
    FROM (
        SELECT edge.subject_entity_id AS candidate_id,
               edge.object_entity_id AS context_entity_id
        FROM memory_v1.graph_edges_current AS edge
        WHERE deployment_id = :deployment_id
          AND edge.subject_entity_id = ANY(:candidate_ids)
          AND edge.object_entity_id = ANY(:context_entity_ids)
        UNION ALL
        SELECT edge.object_entity_id AS candidate_id,
               edge.subject_entity_id AS context_entity_id
        FROM memory_v1.graph_edges_current AS edge
        WHERE deployment_id = :deployment_id
          AND edge.object_entity_id = ANY(:candidate_ids)
          AND edge.subject_entity_id = ANY(:context_entity_ids)
    ) adjacent
    GROUP BY candidate_id
    """
)


_ARCHIVED_DOCUMENTS = text(
    """
    SELECT doc_id FROM documents
    WHERE deployment_id = :deployment_id
      AND doc_id = ANY(CAST(:doc_ids AS uuid[]))
      AND archived_at IS NOT NULL
    """
)


def _lookup_belief_predicate(*, fact_kind: str, fact_id: str) -> str:
    """One as-of belief/ingest predicate for every browse-lookup page (D154).

    Page one pins ``evaluated_at`` from the database clock; later pages reuse
    the cursor. Rows ingested after that instant stay out; rows closed after it
    stay in. Belief at the instant comes from the fact's close and reopen
    events (D159), so a reopen after page one cannot move a fact into a later
    page. There is no first-page-only ``invalidated_at IS NULL`` branch.
    """
    return (
        "ingested_at <= :evaluated_at"
        " AND (invalidated_at IS NULL OR invalidated_at > :evaluated_at)"
        " AND rememberstack_graph_internal.fact_believed_at("
        f"'{fact_kind}', {fact_id}, :evaluated_at)"
    )


def _lookup_matches_survivor(
    *,
    endpoint: Literal["subject", "object"],
    parameter: Literal["entity_id", "object_entity_id"],
) -> str:
    """Check the current survivor of an endpoint on an already selected fact."""
    return f"""
    EXISTS (
        SELECT 1 FROM public.v_memory_entity_survivor AS survivor
        WHERE survivor.deployment_id = fact.deployment_id
          AND survivor.entity_id = fact.{endpoint}_entity_id
          AND survivor.survivor_entity_id = :{parameter}
        OFFSET 0
    )
    """


def _lookup_browse_sql(
    *,
    rows: str,
    fact_kind: Literal["relation", "observation"],
    endpoint: Literal["subject", "object"] | None,
) -> TextClause:
    """Keep filtered browse driven by the endpoint index, even on a generic plan."""
    order = "ORDER BY ingested_at DESC, fact_id DESC"
    if endpoint is None:
        eligible = fact_in_scope(
            fact_kind=fact_kind, fact_id=f"fact.{fact_kind}_id", pinned_belief=True
        )
        return text(f"{rows} AND {eligible} {order} LIMIT :limit")

    # Sort the indexed candidates before checking the expensive evidence gate.
    # The outer limit can stop when enough eligible facts have been found.
    eligible = fact_in_scope(
        fact_kind=fact_kind, fact_id="matched.fact_id", pinned_belief=True
    )
    return text(
        f"""
    WITH RECURSIVE {SURVIVOR_SCOPE_BODY}
    SELECT matched.* FROM (
        SELECT candidate.* FROM scoped_entities AS member
        CROSS JOIN LATERAL (
            {rows}
            AND fact.{endpoint}_entity_id = member.entity_id
            OFFSET 0
        ) AS candidate
        {order}
        OFFSET 0
    ) AS matched
    WHERE {eligible}
    {order}
    LIMIT :limit
    """  # noqa: S608 -- only engine-owned SQL fragments are interpolated
    )


def _lookup_relations_sql(*, has_subject: bool, has_object: bool) -> TextClause:
    """Browse-relations statement; every page uses the as-of evidence gate."""
    check_object = ""
    if has_subject and has_object:
        check_object = " AND " + _lookup_matches_survivor(
            endpoint="object", parameter="object_entity_id"
        )
    return _lookup_browse_sql(
        fact_kind="relation",
        endpoint="subject" if has_subject else "object" if has_object else None,
        rows=f"""
    SELECT relation_id AS fact_id,
           coalesce(fact_label, predicate) AS label,
           evidence_count, valid_from, valid_until, valid_precision, ingested_at, invalidated_at,
           contradiction_group
    FROM relations AS fact
    WHERE deployment_id = :deployment_id
      AND {_lookup_belief_predicate(fact_kind="relation", fact_id="relation_id")}
      AND (valid_from IS NULL OR valid_from <= :as_of)
      AND (valid_until IS NULL OR valid_until > :as_of)
      AND (CAST(:predicate AS text) IS NULL OR predicate = :predicate)
      {check_object}
      AND (
            CAST(:cursor_at AS timestamptz) IS NULL
            OR ingested_at < :cursor_at
            OR (ingested_at = :cursor_at AND relation_id < CAST(:cursor_id AS uuid))
          )
    """,  # noqa: S608 -- only engine-owned SQL fragments are interpolated
    )


def _lookup_observations_sql() -> TextClause:
    """Browse-observations statement; every page uses the as-of evidence gate."""
    return _lookup_browse_sql(
        fact_kind="observation",
        endpoint="subject",
        rows=f"""
    SELECT observation_id AS fact_id, statement AS label,
           evidence_count, valid_from, valid_until, valid_precision, ingested_at, invalidated_at,
           contradiction_group
    FROM observations AS fact
    WHERE deployment_id = :deployment_id
      AND {_lookup_belief_predicate(fact_kind="observation", fact_id="observation_id")}
      AND (valid_from IS NULL OR valid_from <= :as_of)
      AND (valid_until IS NULL OR valid_until > :as_of)
      AND (
            CAST(:cursor_at AS timestamptz) IS NULL
            OR ingested_at < :cursor_at
            OR (ingested_at = :cursor_at AND observation_id < CAST(:cursor_id AS uuid))
          )
    """,  # noqa: S608 -- only engine-owned SQL fragments are interpolated
    )


_FACTS_CONTEXT_TIME_PREDICATE = """
      AND fact.ingested_at <= :evaluated_at
      AND fact.invalidated_at IS NULL
      AND (
        (:time_mode = 'current'
          AND (fact.valid_from IS NULL OR fact.valid_from <= :evaluated_at)
          AND (fact.valid_until IS NULL OR fact.valid_until > :evaluated_at))
        OR (:time_mode = 'at'
          AND (fact.valid_from IS NULL OR fact.valid_from <= CAST(:at AS timestamptz))
          AND (fact.valid_until IS NULL OR fact.valid_until > CAST(:at AS timestamptz)))
        OR (:time_mode = 'overlap'
          AND (fact.valid_from IS NULL OR fact.valid_from <= CAST(:to AS timestamptz))
          AND (fact.valid_until IS NULL OR fact.valid_until > CAST(:from AS timestamptz)))
        OR (:time_mode = 'history'
          AND (fact.valid_from IS NULL OR fact.valid_from <= :evaluated_at))
      )
"""

_FACTS_CONTEXT_ENTITY_PREDICATE = """
      AND (
        cardinality(CAST(:entity_ids AS uuid[])) = 0
        OR fact.subject_entity_id = ANY(CAST(:entity_ids AS uuid[]))
        OR fact.object_entity_id = ANY(CAST(:entity_ids AS uuid[]))
      )
"""

_FACTS_CONTEXT_COVERAGE = """
      (SELECT count(DISTINCT anchor)::integer
       FROM unnest(CAST(:ranking_entity_ids AS uuid[])) AS requested(anchor)
       WHERE requested.anchor = fact.subject_entity_id
          OR requested.anchor = fact.object_entity_id)
"""


def _confirm_facts_context_statement(
    *, fact_kind: Literal["relation", "observation"], documents_sql: str = ""
) -> TextClause:
    """Build one fixed-kind public-authority confirmation statement.

    ``documents_sql`` is the D156 §4.3 eligibility clause of a ``documents``
    filter, re-checked here as every selector is.
    """
    eligibility = fact_eligibility_ctes(
        candidates_sql=(
            f"SELECT '{fact_kind}'::text AS fact_kind, fact_id FROM requested"
        )
    )
    return text(
        f"""
    WITH requested AS MATERIALIZED (
        SELECT fact_id, nomination_rank
        FROM unnest(CAST(:fact_ids AS uuid[]))
             WITH ORDINALITY AS nominated(fact_id, nomination_rank)
    ), {eligibility}
    SELECT requested.nomination_rank, '{fact_kind}'::text AS kind, fact.fact_id,
           coalesce(fact.fact_label, fact.statement, fact.predicate) AS label,
           fact.evidence_count_current AS evidence_count,
           fact.valid_from, fact.valid_until, fact.valid_precision, fact.ingested_at,
           fact.invalidated_at, fact.contradiction_group,
           fact.support_state_current AS support_state,
           {_FACTS_CONTEXT_COVERAGE} AS coverage
    FROM requested
    JOIN eligible_facts AS fact ON fact.fact_id = requested.fact_id
    WHERE (CAST(:predicate AS text) IS NULL
           OR (fact.fact_kind = 'relation' AND fact.predicate = :predicate))
      {_FACTS_CONTEXT_TIME_PREDICATE} {_FACTS_CONTEXT_ENTITY_PREDICATE}
      AND {fact_in_scope(fact_kind=fact_kind, fact_id="fact.fact_id")}{documents_sql}
    ORDER BY coverage DESC, requested.nomination_rank, kind, fact.fact_id
    """  # noqa: S608 -- interpolated fragments are module constants
    )


_CONFIRM_FACTS_CONTEXT_BY_KIND: dict[Literal["relation", "observation"], TextClause] = {
    fact_kind: _confirm_facts_context_statement(fact_kind=fact_kind)
    for fact_kind in ("relation", "observation")
}

_CONTRADICTION_CANDIDATES = " UNION ALL ".join(
    f"SELECT '{kind}'::text AS fact_kind, indexed.{identifier} AS fact_id"
    f" FROM {table} indexed WHERE indexed.deployment_id = :deployment_id"
    " AND indexed.contradiction_group = ANY(CAST(:groups AS uuid[]))"
    + _FACTS_CONTEXT_TIME_PREDICATE.replace("fact.", "indexed.")
    for table, kind, identifier in (
        ("relations", "relation", "relation_id"),
        ("observations", "observation", "observation_id"),
    )
)


def _contradiction_members_statement(*, in_filter_sql: str | None) -> TextClause:
    """The contradiction co-members of the selected facts' groups, from everywhere.

    With ``in_filter_sql`` (a ``documents`` filter's fact eligibility) each
    member also says whether it has live support from a matching document;
    members are returned either way (D156 §4.4).
    """
    in_filter = "" if in_filter_sql is None else f", {in_filter_sql} AS in_filter"
    return text(
        f"""
    WITH {fact_eligibility_ctes(candidates_sql=_CONTRADICTION_CANDIDATES)}
    SELECT fact.fact_kind AS kind, fact.contradiction_group, fact.fact_id,
           coalesce(fact.fact_label, fact.statement, fact.predicate) AS label,
           fact.evidence_count_current AS evidence_count,
           fact.valid_from, fact.valid_until, fact.valid_precision, fact.ingested_at,
           fact.invalidated_at, fact.support_state_current AS support_state{in_filter}
    FROM eligible_facts AS fact
    WHERE fact.deployment_id = :deployment_id
      AND fact.contradiction_group = ANY(CAST(:groups AS uuid[]))
      {_FACTS_CONTEXT_TIME_PREDICATE}
      AND {fact_in_scope_by_kind(kind="fact.fact_kind", fact_id="fact.fact_id")}
    ORDER BY fact.contradiction_group, fact.ingested_at, fact.fact_kind, fact.fact_id
    """  # noqa: S608 -- interpolated fragments are module constants
    )


_FACTS_CONTEXT_CONTRADICTION_MEMBERS = _contradiction_members_statement(
    in_filter_sql=None
)


def _fact_evidence_statement(*, in_filter_sql: str | None) -> TextClause:
    """Representative in-scope D54 evidence per (fact, stance, lineage).

    D140 §8.1: only evidence claims in scope for the read are shown, so each
    lineage's representative is chosen among its in-scope claims; a claim of
    a periodised lineage is then shown through its in-scope occurrence.

    With ``in_filter_sql`` (a ``documents`` filter's matching-occurrence test
    for ``evidence.claim_id``, D156 §4.4) a lineage matches when one of its
    claims does; its representative is a matching claim when it has one,
    matching lineages rank first in each stance, and each row carries
    ``in_filter`` and the stance's matching-lineage count ``matching_total``
    beside the deployment-wide ``evidence_total``. Without it the statement
    is exactly the unfiltered one.
    """
    filtered = in_filter_sql is not None
    match_join = (
        f" CROSS JOIN LATERAL (SELECT {in_filter_sql} AS in_filter) AS filter_match"
        if filtered
        else ""
    )
    match_first = "filter_match.in_filter DESC, " if filtered else ""
    lineage_match = (
        ",\n               bool_or(filter_match.in_filter) AS in_filter"
        if filtered
        else ""
    )
    matching_total = (
        "count(*) FILTER (WHERE lineage.in_filter) OVER ("
        " PARTITION BY lineage.kind, lineage.fact_id, lineage.stance"
        ")::bigint AS matching_total, lineage.in_filter,"
        if filtered
        else ""
    )
    lineage_first = "lineage.in_filter DESC, " if filtered else ""
    match_columns = ", in_filter, matching_total" if filtered else ""
    return text(
        f"""
    WITH requested AS (
        SELECT fact_id, kind, nomination_rank
        FROM unnest(
            CAST(:fact_ids AS uuid[]), CAST(:fact_kinds AS text[])
        ) WITH ORDINALITY AS confirmed(fact_id, kind, nomination_rank)
    ), lineage AS MATERIALIZED (
        -- Confirmation already proved these fact identities through
        -- memory_v1.facts_visible_history in this REPEATABLE READ snapshot.
        -- Hydrate their D54 lineage from the private authority helper so this
        -- step does not expand the complete fact-visibility tree a second time.
        SELECT requested.fact_id, requested.kind, requested.nomination_rank,
               evidence.stance, evidence.doc_id,
               (array_agg(evidence.claim_id
                          ORDER BY {match_first}evidence.asserted_at DESC NULLS LAST,
                                   evidence.claim_id))[1] AS representative_claim_id,
               max(evidence.asserted_at) AS asserted_to{lineage_match}
        FROM requested
        JOIN v_memory_fact_claim_live AS evidence
          ON evidence.deployment_id = :deployment_id
         AND evidence.fact_kind = requested.kind
         AND evidence.fact_id = requested.fact_id{match_join}
        WHERE {claim_in_scope(claim="evidence.claim_id")}
        GROUP BY requested.fact_id, requested.kind, requested.nomination_rank,
                 evidence.stance, evidence.doc_id, evidence.source_kind,
                 evidence.source_handle
    ), representative AS MATERIALIZED (
        SELECT lineage.fact_id, lineage.kind,
               lineage.nomination_rank, lineage.stance,
               count(*) OVER (
                   PARTITION BY lineage.kind, lineage.fact_id, lineage.stance
               )::bigint AS evidence_total, {matching_total}
               row_number() OVER (
                   PARTITION BY lineage.kind, lineage.fact_id, lineage.stance
                   ORDER BY {lineage_first}lineage.asserted_to DESC NULLS LAST,
                            lineage.doc_id, lineage.representative_claim_id
               ) AS stance_rank,
               claim.claim_id, claim.doc_id, claim.chunk_id, claim.claim_text,
               claim.source_span, claim.char_start, claim.char_end,
               COALESCE(occ.evidence_spans, '[]'::jsonb) AS evidence_spans,
               claim.is_attributed, true AS is_current_testimony,
               claim.asserted_at, claim.claim_valid_from,
               claim.claim_valid_until,
               claim.claim_valid_precision::text AS claim_valid_precision,
               claim.claim_valid_kind::text AS claim_valid_kind,
               claim.ingested_at AS evidence_ingested_at,
               document.title AS document_title, document.source_kind,
               {lineage_periodised(doc="claim.doc_id")} AS periodised
        FROM lineage
        -- v_memory_fact_claim_live proved the claim live (by its origin, or for
        -- a periodised lineage by a carrying version, D140 §3.4); only its
        -- immutable fields are read here, so a deleted origin cannot hide it
        JOIN claims AS claim
          ON claim.deployment_id = :deployment_id
         AND claim.claim_id = lineage.representative_claim_id
         AND claim.doc_id = lineage.doc_id
        JOIN memory_v1.documents_live AS document
          ON document.deployment_id = claim.deployment_id
         AND document.doc_id = claim.doc_id
        LEFT JOIN LATERAL (
            SELECT cc.evidence_spans
            FROM chunk_claims cc
            WHERE cc.deployment_id = claim.deployment_id
              AND cc.claim_id = claim.claim_id
              AND cc.chunk_id = claim.chunk_id
            ORDER BY cc.created_at, cc.derivation_kind NULLS FIRST
            LIMIT 1
        ) AS occ ON true
    )
    SELECT fact_id, kind, stance, evidence_total, stance_rank,
           claim_id, doc_id, chunk_id, claim_text, source_span,
           char_start, char_end, evidence_spans, is_attributed, is_current_testimony,
           asserted_at, claim_valid_from, claim_valid_until,
           claim_valid_precision, claim_valid_kind, document_title, source_kind,
           periodised{match_columns}
    FROM representative
    WHERE stance_rank <= :per_stance_limit
    ORDER BY nomination_rank,
             CASE stance WHEN 'supports' THEN 0 ELSE 1 END,
             stance_rank, claim_id
    """  # noqa: S608 -- interpolated fragments are module constants
    )


_CURRENT_FACT_EVIDENCE = _fact_evidence_statement(in_filter_sql=None)


_CONFIRM_OBSERVATIONS = text(
    f"""
    SELECT confirmed.* FROM unnest(CAST(:observation_ids AS uuid[])) AS nominated(id)
    CROSS JOIN LATERAL (
        SELECT observation_id AS fact_id, statement AS label,
               evidence_count, valid_from, valid_until, valid_precision, ingested_at, invalidated_at,
               contradiction_group
        FROM observations AS fact
        WHERE deployment_id = :deployment_id
          AND observation_id = nominated.id
          AND {_lookup_matches_survivor(endpoint="subject", parameter="entity_id")}
          AND invalidated_at IS NULL
          AND (valid_from IS NULL OR valid_from <= :as_of)
          AND (valid_until IS NULL OR valid_until > :as_of)
          AND {fact_in_scope(fact_kind="observation", fact_id="fact.observation_id")}
        OFFSET 0
    ) AS confirmed
    """  # noqa: S608 -- interpolated fragment is a module constant
)

_CONFIRM_CLAIMS_CURRENT = text(
    """
    SELECT c.claim_id, c.doc_id, c.chunk_id, c.claim_text, c.source_span,
           c.char_start, c.char_end,
           COALESCE(occ.evidence_spans, '[]'::jsonb) AS evidence_spans,
           c.is_attributed,
           TRUE AS is_current_testimony,
           c.asserted_at, c.claim_valid_from, c.claim_valid_until,
           c.claim_valid_precision, c.claim_valid_kind,
           d.title AS document_title, d.source_kind
    FROM memory_v1.claims_live c
    JOIN memory_v1.documents_live d
      ON d.deployment_id = c.deployment_id AND d.doc_id = c.doc_id
    LEFT JOIN LATERAL (
        SELECT cc.evidence_spans
        FROM chunk_claims cc
        WHERE cc.deployment_id = c.deployment_id
          AND cc.claim_id = c.claim_id
          AND cc.chunk_id = c.chunk_id
        ORDER BY cc.created_at, cc.derivation_kind NULLS FIRST
        LIMIT 1
    ) AS occ ON true
    WHERE c.deployment_id = :deployment_id
      AND c.claim_id = ANY(:claim_ids)
    """
)

_CONFIRM_CLAIMS_CURRENT_SCOPED = text(
    f"""
    WITH RECURSIVE {candidate_mention_coverage_ctes(grain="claim", candidate_parameter="claim_ids")}
    SELECT c.claim_id, c.doc_id, c.chunk_id, c.claim_text, c.source_span,
           c.char_start, c.char_end,
           COALESCE(occ.evidence_spans, '[]'::jsonb) AS evidence_spans,
           c.is_attributed,
           TRUE AS is_current_testimony,
           c.asserted_at, c.claim_valid_from, c.claim_valid_until,
           c.claim_valid_precision, c.claim_valid_kind,
           d.title AS document_title, d.source_kind, scope.coverage
    FROM memory_v1.claims_live c
    JOIN memory_v1.documents_live d
      ON d.deployment_id = c.deployment_id AND d.doc_id = c.doc_id
    LEFT JOIN LATERAL (
        SELECT cc.evidence_spans
        FROM chunk_claims cc
        WHERE cc.deployment_id = c.deployment_id
          AND cc.claim_id = c.claim_id
          AND cc.chunk_id = c.chunk_id
        ORDER BY cc.created_at, cc.derivation_kind NULLS FIRST
        LIMIT 1
    ) AS occ ON true
    JOIN scope_coverage AS scope ON scope.item_id = c.claim_id
    WHERE c.deployment_id = :deployment_id
      AND c.claim_id = ANY(:claim_ids)
    """  # noqa: S608 -- internal eligibility builder
)

_CONFIRM_CLAIMS_HISTORY = text(
    """
    SELECT c.claim_id, c.doc_id, c.chunk_id, c.claim_text, c.source_span,
           c.char_start, c.char_end,
           COALESCE(occ.evidence_spans, '[]'::jsonb) AS evidence_spans,
           c.is_attributed, c.is_current_testimony,
           c.asserted_at, c.claim_valid_from, c.claim_valid_until,
           c.claim_valid_precision, c.claim_valid_kind,
           d.title AS document_title, d.source_kind
    FROM memory_v1.claims_visible_history c
    JOIN memory_v1.documents_live d
      ON d.deployment_id = c.deployment_id AND d.doc_id = c.doc_id
    LEFT JOIN LATERAL (
        SELECT cc.evidence_spans
        FROM chunk_claims cc
        WHERE cc.claim_id = c.claim_id
          AND cc.deployment_id = c.deployment_id
          AND cc.chunk_id = c.chunk_id
        ORDER BY cc.created_at, cc.derivation_kind NULLS FIRST
        LIMIT 1
    ) AS occ ON true
    WHERE c.deployment_id = :deployment_id
      AND c.claim_id = ANY(:claim_ids)
    """
)

_CONFIRM_CHUNK_COLUMNS = """
    SELECT ch.chunk_id, ch.doc_id, ch.version_id, ch.representation_id,
           ch.char_start, ch.char_end, NULL::text AS context_prefix,
           ch.location_header,
           ch.policy_generation, ch.embedding_input_policy_version,
           s.role::text AS section_role,
           d.title AS document_title, d.source_kind,
           v.source_modified_at, v.published_at,
           (ch.version_id = d.current_version_id) AS served_version"""

# D140 §3.3: a chunk of any live ready version confirms in its version's
# current reading; the version's own clocks describe it. For a served-version
# chunk every column equals the former chunks_live/documents_live read.
_CONFIRM_CHUNK_SOURCES = """
    FROM memory_v1.chunks_all_versions_live ch
    JOIN memory_v1.document_versions_visible v
      ON v.deployment_id = ch.deployment_id AND v.version_id = ch.version_id
    JOIN memory_v1.documents_live d
      ON d.deployment_id = ch.deployment_id AND d.doc_id = ch.doc_id
    LEFT JOIN document_sections s
      ON s.deployment_id = ch.deployment_id AND s.section_id = ch.section_id"""

_CONFIRM_CHUNKS = text(
    f"""{_CONFIRM_CHUNK_COLUMNS}{_CONFIRM_CHUNK_SOURCES}
    WHERE ch.deployment_id = :deployment_id
      AND ch.chunk_id = ANY(:chunk_ids)
    """  # noqa: S608 -- interpolated fragments are module constants
)

_CONFIRM_CHUNKS_SCOPED = text(
    f"""WITH RECURSIVE {candidate_mention_coverage_ctes(grain="chunk", candidate_parameter="chunk_ids")}
    {_CONFIRM_CHUNK_COLUMNS}, scope.coverage{_CONFIRM_CHUNK_SOURCES}
    JOIN scope_coverage AS scope ON scope.item_id = ch.chunk_id
    WHERE ch.deployment_id = :deployment_id
      AND ch.chunk_id = ANY(:chunk_ids)
    """  # noqa: S608 -- interpolated fragments are module constants
)

# D140 §3.3: adjacency is read inside the target chunk's own version and
# reading, which may be any live ready version, never mixing versions.
_TARGET_CHUNK_COORDINATES = text(
    """
    SELECT doc_id, version_id, representation_id, ordinal
    FROM memory_v1.chunks_all_versions_live
    WHERE deployment_id = :deployment_id AND chunk_id = :chunk_id
    """
)

_ADJACENT_CHUNKS = text(
    """
    SELECT chunk_id
    FROM memory_v1.chunks_all_versions_live
    WHERE deployment_id = :deployment_id
      AND doc_id = :doc_id
      AND version_id = :version_id
      AND representation_id = :representation_id
      AND ordinal >= :ordinal_start
      AND ordinal <= :ordinal_end
    ORDER BY ordinal ASC
    """
)


def _confirm_claims_in_scope_statement(
    *,
    current_only: bool,
    entity_scoped: bool,
    documents: DocumentSearchFilters | None = None,
) -> tuple[TextClause, dict[str, Any]]:
    """Confirm claims under a D140 time scope (§3.4), with any D134/D156 filter.

    The claim is read from the base table, so a claim of a periodised lineage
    confirms through an occurrence in a selected version even when its origin
    version was deleted. Undeclared lineages keep today's rule: membership of
    the live (current-testimony) claim relation. With ``documents`` the
    selected occurrence must also lie in a matching version (D156 §4.3).
    """
    published = (
        "memory_v1.claims_live" if current_only else "memory_v1.claims_visible_history"
    )
    current_testimony = (
        f"EXISTS (SELECT 1 FROM {published} AS published"
        " WHERE published.deployment_id = c.deployment_id"
        " AND published.claim_id = c.claim_id)"
    )
    parameters: dict[str, Any] = {}
    if documents is None:
        selected = claim_selected(
            claim="c.claim_id", doc="c.doc_id", current_testimony=current_testimony
        )
    else:
        selected, parameters = claim_selected_matching(
            filters=documents,
            claim="c.claim_id",
            doc="c.doc_id",
            current_testimony=current_testimony,
            prefix="documents_",
        )
    if current_only:
        # D159: a source archive's claims stay current until its cycle
        # settles; they are still hidden unless asked for.
        hidden = archived_lineage_hidden(filters=documents, doc="c.doc_id")
        selected = f"({selected}) AND {hidden}"
    coverage_column = ", scope.coverage" if entity_scoped else ""
    coverage_ctes = (
        "WITH RECURSIVE "
        + candidate_mention_coverage_ctes(
            grain="claim", candidate_parameter="claim_ids"
        )
        if entity_scoped
        else ""
    )
    coverage_join = (
        " JOIN scope_coverage AS scope ON scope.item_id = c.claim_id"
        if entity_scoped
        else ""
    )
    return text(
        f"""
    {coverage_ctes}
    SELECT c.claim_id, c.doc_id, c.chunk_id, c.claim_text, c.source_span,
           c.char_start, c.char_end,
           COALESCE(occ.evidence_spans, '[]'::jsonb) AS evidence_spans,
           c.is_attributed,
           {"TRUE" if current_only else "c.is_current_testimony"} AS is_current_testimony,
           c.asserted_at, c.claim_valid_from, c.claim_valid_until,
           c.claim_valid_precision::text AS claim_valid_precision,
           c.claim_valid_kind::text AS claim_valid_kind,
           d.title AS document_title, d.source_kind,
           {lineage_periodised(doc="c.doc_id")} AS periodised{coverage_column}
    FROM claims c
    JOIN memory_v1.documents_live d
      ON d.deployment_id = c.deployment_id AND d.doc_id = c.doc_id
    LEFT JOIN LATERAL (
        SELECT cc.evidence_spans
        FROM chunk_claims cc
        WHERE cc.deployment_id = c.deployment_id
          AND cc.claim_id = c.claim_id
          AND cc.chunk_id = c.chunk_id
        ORDER BY cc.created_at, cc.derivation_kind NULLS FIRST
        LIMIT 1
    ) AS occ ON true{coverage_join}
    WHERE c.deployment_id = :deployment_id
      AND c.claim_id = ANY(:claim_ids)
      {"AND c.is_current_testimony" if current_only else ""}
      AND {selected}
    """  # noqa: S608 -- interpolated fragments are module constants
    ), parameters


# One occurrence per (claim, selected version): the earliest attachment in
# that version's current reading.
_SELECTED_OCCURRENCES = f"""
    SELECT DISTINCT ON (cc.claim_id, ch.version_id)
           cc.claim_id, ch.chunk_id, ch.doc_id, ch.version_id,
           ch.representation_id, ch.char_start, ch.char_end,
           cc.evidence_spans, cc.source_locators, v.version_no,
           (ch.version_id = d.current_version_id) AS served_version
    FROM chunk_claims cc
    JOIN chunks ch
      ON ch.deployment_id = cc.deployment_id AND ch.chunk_id = cc.chunk_id
    JOIN document_versions v
      ON v.deployment_id = ch.deployment_id
     AND v.version_id = ch.version_id
     AND v.current_representation_id = ch.representation_id
    JOIN documents d
      ON d.deployment_id = ch.deployment_id AND d.doc_id = ch.doc_id
    WHERE cc.deployment_id = :deployment_id
      AND cc.claim_id = ANY(CAST(:claim_ids AS uuid[]))
      AND {version_selected(version="ch.version_id")}
      {{documents}}
    ORDER BY cc.claim_id, ch.version_id, cc.created_at,
             cc.derivation_kind NULLS FIRST, ch.chunk_id
"""  # noqa: S608 -- interpolated fragment is a module constant

_EFFECTIVE_INTERVALS = text(
    """
    SELECT i.version_id, i.effective_from, i.effective_until, i.until_declared
    FROM memory_v1.effective_intervals(
        CAST(:deployment_id AS uuid), CAST(:doc_ids AS uuid[]),
        coalesce(CAST(:believed_at AS timestamptz), 'infinity'::timestamptz)
    ) AS i
    ORDER BY i.version_id, i.effective_from
    """
)

_SCOPE_PENDING = text(
    f"""
    SELECT DISTINCT s.doc_id
    FROM document_version_scope s
    WHERE s.deployment_id = :deployment_id
      AND s.doc_id = ANY(CAST(:doc_ids AS uuid[]))
      AND NOT s.selectable
      AND s.in_force && {WINDOW_SQL}
      -- D159: an archived lineage is never pending for a read
      AND NOT EXISTS (SELECT 1 FROM documents archived
                      WHERE archived.doc_id = s.doc_id
                        AND archived.archived_at IS NOT NULL)
    ORDER BY s.doc_id
    """  # noqa: S608 -- interpolated fragment is a module constant
)


def _selected_occurrences(
    *,
    connection: Connection,
    deployment_id: UUID,
    claim_ids: tuple[UUID, ...],
    scope: TextScope,
    documents: DocumentSearchFilters | None = None,
) -> dict[UUID, list[ClaimOccurrence]]:
    """Each claim's occurrences in the versions the scope selects, by effective start.

    With ``documents`` only occurrences in matching versions are returned: a
    filtered testimony read shows what matching documents said (D156 §4.4).
    """
    document_sql = ""
    document_parameters: dict[str, Any] = {}
    if documents is not None:
        version_sql, document_parameters = live_version_matches(
            filters=documents, version="ch.version_id", prefix="documents_"
        )
        document_sql = f"AND {version_sql}"
    rows = (
        connection.execute(
            text(_SELECTED_OCCURRENCES.format(documents=document_sql)),
            {
                "deployment_id": deployment_id,
                "claim_ids": [str(claim_id) for claim_id in claim_ids],
                **scope.parameters(),
                **document_parameters,
            },
        )
        .mappings()
        .all()
    )
    effective = _effective_by_version(
        connection=connection,
        deployment_id=deployment_id,
        doc_ids=tuple({row["doc_id"] for row in rows}),
        believed_at=scope.believed_at,
    )
    ordered: dict[UUID, list[tuple[tuple[object, ...], ClaimOccurrence]]] = {}
    for row in rows:
        intervals = effective.get(row["version_id"], ())
        spans = tuple(
            EvidenceSpan.model_validate(span) for span in (row["evidence_spans"] or [])
        )
        occurrence = ClaimOccurrence(
            chunk_id=row["chunk_id"],
            version_id=row["version_id"],
            representation_id=row["representation_id"],
            char_start=(
                min(span.char_start for span in spans) if spans else row["char_start"]
            ),
            char_end=max(span.char_end for span in spans) if spans else row["char_end"],
            evidence_spans=spans,
            source_locators=row["source_locators"],
            effective=intervals,
            served_version=bool(row["served_version"]),
        )
        start = min(
            (item.from_ for item in intervals if item.from_ is not None), default=None
        )
        key = (
            start is not None,
            start or datetime.min.replace(tzinfo=UTC),
            int(row["version_no"]),
        )
        ordered.setdefault(row["claim_id"], []).append((key, occurrence))
    return {
        claim_id: [item for _, item in sorted(pairs, key=lambda pair: pair[0])]
        for claim_id, pairs in ordered.items()
    }


def _effective_by_version(
    *,
    connection: Connection,
    deployment_id: UUID,
    doc_ids: tuple[UUID, ...],
    believed_at: datetime | None = None,
) -> dict[UUID, tuple[EffectiveInterval, ...]]:
    """The declared in-force intervals of every version of the given lineages."""
    if not doc_ids:
        return {}
    by_version: dict[UUID, list[EffectiveInterval]] = {}
    for row in connection.execute(
        _EFFECTIVE_INTERVALS,
        {
            "deployment_id": deployment_id,
            "doc_ids": [str(doc_id) for doc_id in doc_ids],
            "believed_at": believed_at,
        },
    ).mappings():
        by_version.setdefault(row["version_id"], []).append(
            EffectiveInterval.model_validate(
                {
                    "from": row["effective_from"],
                    "until": row["effective_until"],
                    "until_declared": row["until_declared"],
                }
            )
        )
    return {version_id: tuple(items) for version_id, items in by_version.items()}


SCOPE_PENDING_PROBE_LINEAGES: Final = 200
"""Most pending lineages one §3.7 probe considers (a starting point to measure)."""

_PENDING_IN_FORCE = text(
    f"""
    SELECT DISTINCT s.doc_id
    FROM document_version_scope s
    WHERE s.deployment_id = :deployment_id
      AND NOT s.selectable
      AND s.in_force && {WINDOW_SQL}
      AND (CAST(:pending_doc_ids AS uuid[]) IS NULL
           OR s.doc_id = ANY(CAST(:pending_doc_ids AS uuid[])))
      -- D159: an archived lineage is never pending for a read
      AND NOT EXISTS (SELECT 1 FROM documents archived
                      WHERE archived.doc_id = s.doc_id
                        AND archived.archived_at IS NOT NULL)
    ORDER BY s.doc_id
    LIMIT :limit
    """  # noqa: S608 -- interpolated fragment is a module constant
)

_PENDING_CLAIM_DOCS = text(
    """
    SELECT DISTINCT doc_id FROM claims
    WHERE deployment_id = :deployment_id
      AND claim_id = ANY(CAST(:ids AS uuid[]))
    """
)

_PENDING_ITEM_DOCS = text(
    """
    SELECT DISTINCT doc_id FROM chunks
    WHERE deployment_id = :deployment_id
      AND chunk_id = ANY(CAST(:ids AS uuid[]))
    """
)


def _scope_pending(
    *,
    connection: Connection,
    deployment_id: UUID,
    scope: TextScope,
    doc_ids: Sequence[UUID],
    complete: bool = True,
) -> ScopePending | None:
    """Touched lineages whose in-force version for the scope is not ready (§3.7)."""
    touched = tuple(dict.fromkeys(doc_ids))
    if not touched:
        return None if complete else ScopePending(doc_ids=(), count=0, complete=False)
    pending = tuple(
        connection.execute(
            _SCOPE_PENDING,
            {
                "deployment_id": deployment_id,
                "doc_ids": [str(doc_id) for doc_id in touched],
                **scope.parameters(),
            },
        ).scalars()
    )
    if not pending:
        return None if complete else ScopePending(doc_ids=(), count=0, complete=False)
    return ScopePending(
        doc_ids=pending[:SCOPE_PENDING_MAX_DOC_IDS],
        count=len(pending),
        complete=complete,
    )


def _text_temporal_scope(*, scope: TextScope) -> object:
    """The D87 temporal-scope variant a text read applied."""
    believed = scope.believed_at or scope.evaluated_at
    if scope.mode == "at" and scope.at is not None:
        return AtTemporalScope(
            at=scope.at, evaluated_at=scope.evaluated_at, believed_at=believed
        )
    if scope.mode == "overlap":
        return OverlapTemporalScope.model_validate(
            {
                "from": scope.range_start,
                "to": scope.range_end,
                "evaluated_at": scope.evaluated_at,
                "believed_at": believed,
            }
        )
    if scope.mode == "history":
        return HistoryTemporalScope(
            evaluated_at=scope.evaluated_at, believed_at=believed
        )
    return CurrentTemporalScope(evaluated_at=scope.evaluated_at, believed_at=believed)


_HYDRATE_RELATION = text(
    """
    SELECT relation_id AS fact_id,
           coalesce(fact_label, predicate) AS label,
           evidence_count, valid_from, valid_until, valid_precision, ingested_at, invalidated_at,
           contradiction_group
    FROM relations
    WHERE deployment_id = :deployment_id AND relation_id = :relation_id
    """
)

_HYDRATE_EVIDENCE_CLAIMS = text(
    """
    SELECT c.claim_id, c.doc_id, c.chunk_id, c.claim_text, c.source_span,
           c.char_start, c.char_end,
           COALESCE(occ.evidence_spans, '[]'::jsonb) AS evidence_spans,
           c.is_attributed, c.is_current_testimony,
           c.asserted_at, c.claim_valid_from, c.claim_valid_until,
           c.claim_valid_precision::text, c.claim_valid_kind::text,
           d.title AS document_title, d.source_kind
    FROM relation_evidence e
    JOIN claims c ON c.deployment_id = e.deployment_id
                 AND c.claim_id = e.claim_id
                 AND c.doc_id = e.doc_id
    LEFT JOIN documents d
      ON d.deployment_id = c.deployment_id AND d.doc_id = c.doc_id
    LEFT JOIN LATERAL (
        SELECT cc.evidence_spans
        FROM chunk_claims cc
        WHERE cc.claim_id = c.claim_id
          AND cc.deployment_id = c.deployment_id
          AND cc.chunk_id = c.chunk_id
        ORDER BY cc.created_at, cc.derivation_kind NULLS FIRST
        LIMIT 1
    ) AS occ ON true
    WHERE e.deployment_id = :deployment_id
      AND e.relation_id = :relation_id
      AND e.stance = 'supports'
      AND c.is_current_testimony
      AND (d.doc_id IS NULL OR d.deleted_at IS NULL)
    ORDER BY c.ingested_at, c.claim_id
    """
)

_HYDRATE_SOURCES = text(
    """
    SELECT DISTINCT d.doc_id, d.title, d.source_kind, r.markdown_uri
    FROM relation_evidence e
    JOIN claims c ON c.deployment_id = e.deployment_id
                 AND c.claim_id = e.claim_id
                 AND c.doc_id = e.doc_id
    JOIN chunks ch ON ch.deployment_id = c.deployment_id
                  AND ch.chunk_id = c.chunk_id
    JOIN documents d ON d.deployment_id = e.deployment_id
                    AND d.doc_id = e.doc_id
    LEFT JOIN document_representations r
           ON r.deployment_id = ch.deployment_id
          AND r.representation_id = ch.representation_id
    WHERE e.deployment_id = :deployment_id
      AND e.relation_id = :relation_id
      AND e.stance = 'supports'
      AND c.is_current_testimony
      AND d.deleted_at IS NULL
    """
)

_RELATION_TRANSCRIPT = text(
    """
    -- related_id is always the OTHER relation in the pair, whichever side of
    -- the adjudication the subject sits on (never the subject itself)
    SELECT 'relation' AS subject_kind,
           outcome::text AS outcome, method::text AS method, confidence,
           CASE WHEN relation_id = :subject_id THEN related_relation_id
                ELSE relation_id END AS related_id,
           decided_by::text AS decided_by, decided_at, features
    FROM relation_adjudications
    WHERE deployment_id = :deployment_id
      AND (relation_id = :subject_id OR related_relation_id = :subject_id)
    ORDER BY decided_at, adjudication_id
    """
)

_OBSERVATION_TRANSCRIPT = text(
    """
    SELECT 'observation' AS subject_kind,
           outcome::text AS outcome, method::text AS method, confidence,
           CASE WHEN observation_id = :subject_id THEN related_observation_id
                ELSE observation_id END AS related_id,
           decided_by::text AS decided_by, decided_at, features
    FROM observation_adjudications
    WHERE deployment_id = :deployment_id
      AND (observation_id = :subject_id OR related_observation_id = :subject_id)
    ORDER BY decided_at, adjudication_id
    """
)

_ENTITY_TRANSCRIPT = text(
    """
    -- an entity's decision history braids two append-only logs: how each of
    -- its mentions resolved (resolution_decisions) and every merge it took
    -- part in (merge_events), newest-last across both. related_id is the
    -- COUNTERPART entity of a merge (never the subject); a reversed merge is
    -- an unmerge. The per-arm primary key breaks decided_at ties so the
    -- recent-first truncation boundary is deterministic under batch inserts.
    SELECT subject_kind, outcome, method, confidence, related_id,
           decided_by, decided_at, features
    FROM (
        SELECT 'entity' AS subject_kind,
               CASE WHEN is_new_entity THEN 'new_entity' ELSE 'linked' END
                   AS outcome,
               method::text AS method, confidence,
               mention_id AS related_id, decided_by::text AS decided_by,
               decided_at, features, decision_id AS event_id
        FROM resolution_decisions
        WHERE deployment_id = :deployment_id AND entity_id = :subject_id
        UNION ALL
        SELECT 'entity' AS subject_kind,
               CASE WHEN reversed_by IS NOT NULL THEN 'unmerge' ELSE 'merge' END
                   AS outcome,
               'merge_event' AS method, NULL::real AS confidence,
               CASE WHEN survivor_id = :subject_id THEN absorbed_id
                    ELSE survivor_id END AS related_id,
               decided_by::text AS decided_by, decided_at,
               evidence AS features, merge_id AS event_id
        FROM merge_events
        WHERE deployment_id = :deployment_id
          AND (survivor_id = :subject_id OR absorbed_id = :subject_id)
    ) braided
    ORDER BY decided_at, event_id
    """
)

_KPAGE_TRANSCRIPT = text(
    """
    -- a K page's provenance is its compile history: each recompilation, what
    -- it cited, and the writer that produced it (S35)
    SELECT 'k_page' AS subject_kind,
           'compiled' AS outcome, writer_version AS method,
           NULL::real AS confidence, artifact_id AS related_id,
           'writer'::text AS decided_by, compiled_at AS decided_at,
           jsonb_build_object('cited', cited_count, 'uncited', uncited_count,
               'evidence_added', evidence_added,
               'evidence_removed', evidence_removed) AS features
    FROM knowledge_compilations
    WHERE deployment_id = :deployment_id AND artifact_id = :subject_id
    ORDER BY compiled_at, compilation_id
    """
)

_TRANSCRIPT_BY_KIND = {
    "relation": _RELATION_TRANSCRIPT,
    "observation": _OBSERVATION_TRANSCRIPT,
    "entity": _ENTITY_TRANSCRIPT,
    "k_page": _KPAGE_TRANSCRIPT,
}


_DELTA_FEED = text(
    """
    -- the change feed: one timestamped row per change, unioned across the
    -- evidence kinds and K pages, filtered by :since and an optional :kinds
    -- subset. Every branch dates its change on a real column, so a follow-up
    -- delta resumes deterministically from the oldest `at` returned.
    WITH feed AS (
        SELECT 'relation' AS kind, 'new' AS change, relation_id AS id,
               coalesce(fact_label, predicate) AS label, ingested_at AS at
        FROM relations
        WHERE deployment_id = :deployment_id AND ingested_at > :since
        UNION ALL
        SELECT 'relation', 'invalidated', relation_id,
               coalesce(fact_label, predicate), invalidated_at
        FROM relations
        WHERE deployment_id = :deployment_id AND invalidated_at > :since
        UNION ALL
        -- a supersede caps the OLD relation's window (ra.relation_id), dated
        -- by the adjudication that closed it
        SELECT 'relation', 'capped', r.relation_id,
               coalesce(r.fact_label, r.predicate), ra.decided_at
        FROM relation_adjudications ra
        JOIN relations r ON r.deployment_id = ra.deployment_id
                        AND r.relation_id = ra.relation_id
        WHERE ra.deployment_id = :deployment_id
          AND ra.outcome = 'supersede' AND ra.decided_at > :since
        UNION ALL
        SELECT 'observation', 'new', observation_id, statement, ingested_at
        FROM observations
        WHERE deployment_id = :deployment_id AND ingested_at > :since
        UNION ALL
        SELECT 'observation', 'invalidated', observation_id, statement,
               invalidated_at
        FROM observations
        WHERE deployment_id = :deployment_id AND invalidated_at > :since
        UNION ALL
        -- an observation supersede caps the OLD observation's window, dated
        -- by the adjudication (symmetric with the relation cap above)
        SELECT 'observation', 'capped', o.observation_id, o.statement,
               oa.decided_at
        FROM observation_adjudications oa
        JOIN observations o ON o.deployment_id = oa.deployment_id
                           AND o.observation_id = oa.observation_id
        WHERE oa.deployment_id = :deployment_id
          AND oa.outcome = 'supersede' AND oa.decided_at > :since
        UNION ALL
        SELECT 'claim', 'new', claim_id, left(claim_text, 80), ingested_at
        FROM claims
        WHERE deployment_id = :deployment_id AND ingested_at > :since
        UNION ALL
        SELECT 'page', 'recompiled', artifact_id, NULL, compiled_at
        FROM knowledge_compilations
        WHERE deployment_id = :deployment_id AND compiled_at > :since
    )
    SELECT kind, change, id, label, at
    FROM feed
    WHERE (CAST(:kinds AS text[]) IS NULL OR kind = ANY(:kinds))
      -- resume strictly before the cursor over the FULL (at, id) order, so a
      -- page boundary that splits rows sharing a timestamp never drops the
      -- tied remainder
      AND (
          CAST(:cursor_at AS timestamptz) IS NULL
          OR at < :cursor_at
          OR (at = :cursor_at AND id < CAST(:cursor_id AS uuid))
      )
    ORDER BY at DESC, id DESC
    LIMIT :fetch
    """
)

_PAGES_ABOUT = text(
    """
    -- the rule-key inverted index read backwards: which artifacts route on
    -- (:key_kind, :key_value). One row per artifact (a page may hold several
    -- matching rules), each carrying its compile state and a stale flag —
    -- a page whose refresh is still queued has not caught up to its inputs.
    SELECT * FROM (
        SELECT DISTINCT ON (a.artifact_id)
               a.artifact_id, a.page_kind::text AS page_kind, a.git_path,
               a.page_summary, a.last_compiled_at, a.status::text AS status,
               (a.page_kind = 'compiled' AND (
                 a.status::text = 'stale' OR EXISTS (
                    SELECT 1 FROM knowledge_refresh_queue q
                    WHERE q.deployment_id = a.deployment_id
                      AND q.artifact_id = a.artifact_id
                      AND q.processed_at IS NULL
               ))) AS stale,
               CASE WHEN a.page_kind = 'authored' THEN (
                 SELECT count(*) FROM knowledge_refresh_queue q
                 WHERE q.deployment_id = a.deployment_id
                   AND q.artifact_id = a.artifact_id
                   AND q.trigger = 'authored_review'
                   AND q.processed_at IS NULL
               ) ELSE 0 END AS open_review_flags,
               CASE WHEN a.page_kind = 'authored' THEN COALESCE((
                 SELECT bool_or(
                   COALESCE((q.payload ->> 'redaction_required')::boolean, false)
                 )
                 FROM knowledge_refresh_queue q
                 WHERE q.deployment_id = a.deployment_id
                   AND q.artifact_id = a.artifact_id
                   AND q.trigger = 'authored_review'
                   AND q.processed_at IS NULL
               ), false) ELSE false END AS redaction_required
        FROM knowledge_rule_keys rk
        JOIN knowledge_page_rules pr ON pr.deployment_id = rk.deployment_id
                                    AND pr.rule_id = rk.rule_id
        JOIN knowledge_artifacts a ON a.deployment_id = pr.deployment_id
                                  AND a.artifact_id = pr.artifact_id
        WHERE rk.deployment_id = :deployment_id
          AND rk.key_kind = CAST(:key_kind AS rule_key_kind)
          AND rk.key_value = :key_value
          AND pr.status = 'active'  -- a deprecated rule no longer routes
          AND a.status::text <> 'tombstoned'
        ORDER BY a.artifact_id
    ) page
    ORDER BY page.last_compiled_at DESC NULLS LAST, page.artifact_id
    """
)

_AGGREGATE_TIME_CTE = (
    "WITH "
    + ", ".join(
        f"""eligible_{table} AS (
        SELECT fact.*,
            (valid_from IS NOT NULL AND (valid_until IS NOT NULL OR valid_precision='open')) AS confirmed
        FROM {table} fact
        WHERE deployment_id=:deployment_id AND invalidated_at IS NULL
          AND ingested_at<=:evaluated_at
          AND (valid_from IS NULL OR valid_from <= CASE :time_mode
              WHEN 'at' THEN CAST(:at AS timestamptz)
              WHEN 'overlap' THEN CAST(:to AS timestamptz)
              ELSE :evaluated_at END)
          AND (:time_mode='history' OR valid_until IS NULL
              OR valid_until > CASE :time_mode
                  WHEN 'at' THEN CAST(:at AS timestamptz)
                  WHEN 'overlap' THEN CAST(:from AS timestamptz)
                  ELSE :evaluated_at END)
    )"""
        for table in ("relations", "observations")
    )
    + " "
)
"""Count accepted matches and disclose incomplete candidates in the same snapshot."""

_AGG_COUNT = text(
    """
    SELECT NULL::text AS key, count(*) FILTER (WHERE confirmed) AS count,
           count(*) FILTER (WHERE NOT confirmed) AS possible_count, NULL::uuid AS entity_id
    FROM eligible_relations
    WHERE deployment_id = :deployment_id AND invalidated_at IS NULL
      AND (CAST(:subject_entity_id AS uuid) IS NULL
           OR subject_entity_id = :subject_entity_id)
      AND (CAST(:predicate AS text) IS NULL OR predicate = :predicate)
    """
)

_AGG_GROUP_BY_PREDICATE = text(
    """
    SELECT predicate AS key, count(*) FILTER (WHERE confirmed) AS count,
           count(*) FILTER (WHERE NOT confirmed) AS possible_count, NULL::uuid AS entity_id
    FROM eligible_relations
    WHERE deployment_id = :deployment_id AND invalidated_at IS NULL
      AND subject_entity_id = :subject_entity_id
    GROUP BY predicate
    ORDER BY count DESC, predicate
    LIMIT :fetch
    """
)

_AGG_GROUP_BY_OBJECT = text(
    """
    SELECT e.canonical_name AS key, count(*) FILTER (WHERE confirmed) AS count,
           count(*) FILTER (WHERE NOT confirmed) AS possible_count,
           r.object_entity_id AS entity_id
    FROM eligible_relations r
    JOIN entities e ON e.deployment_id = r.deployment_id
                   AND e.entity_id = r.object_entity_id
    WHERE r.deployment_id = :deployment_id AND r.invalidated_at IS NULL
      AND r.subject_entity_id = :subject_entity_id
      AND (CAST(:predicate AS text) IS NULL OR r.predicate = :predicate)
    GROUP BY e.canonical_name, r.object_entity_id
    ORDER BY count DESC, e.canonical_name
    LIMIT :fetch
    """
)

_AGG_TIMELINE = text(
    """
    -- an entity's facts by year — relations it is either end of AND the
    -- observations about it, so the timeline is the whole fact evolution,
    -- not just relations
    SELECT to_char(date_trunc('year', ts), 'YYYY') AS key,
           count(*) FILTER (WHERE confirmed) AS count,
           count(*) FILTER (WHERE NOT confirmed) AS possible_count, NULL::uuid AS entity_id
    FROM (
        SELECT valid_from AS ts, confirmed
        FROM eligible_relations
        WHERE deployment_id = :deployment_id AND invalidated_at IS NULL
          AND (subject_entity_id = :subject_entity_id
               OR object_entity_id = :subject_entity_id)
        UNION ALL
        SELECT valid_from AS ts, confirmed
        FROM eligible_observations
        WHERE deployment_id = :deployment_id AND invalidated_at IS NULL
          AND subject_entity_id = :subject_entity_id
    ) facts
    GROUP BY 1
    ORDER BY 1
    """
)

_AGG_DELTA_TOP_ENTITIES = text(
    """
    -- facts gained since T, grouped by the subject entity, bounded by the
    -- delta window (S30): a leaderboard of what moved, over relations AND
    -- observations, not a full-history scan
    SELECT e.canonical_name AS key, sum(gained.cnt) AS count,
           gained.entity_id AS entity_id
    FROM (
        SELECT subject_entity_id AS entity_id, count(*) AS cnt
        FROM relations
        WHERE deployment_id = :deployment_id AND ingested_at > :since
        GROUP BY subject_entity_id
        UNION ALL
        SELECT subject_entity_id AS entity_id, count(*) AS cnt
        FROM observations
        WHERE deployment_id = :deployment_id AND ingested_at > :since
        GROUP BY subject_entity_id
    ) gained
    JOIN entities e ON e.deployment_id = :deployment_id
                   AND e.entity_id = gained.entity_id
    GROUP BY e.canonical_name, gained.entity_id
    ORDER BY count DESC, e.canonical_name
    LIMIT :fetch
    """
)

_AGG_PREDICATE_ABSENCE = text(
    """
    SELECT e.canonical_name AS key,
           CASE WHEN possible.present THEN 0 ELSE 1 END AS count,
           CASE WHEN possible.present THEN 1 ELSE 0 END AS possible_count,
           e.entity_id AS entity_id
    FROM entities e
    CROSS JOIN LATERAL (
        SELECT EXISTS (SELECT 1 FROM eligible_relations r
            WHERE r.subject_entity_id=e.entity_id AND r.predicate=:predicate
              AND NOT r.confirmed) AS present
    ) possible
    WHERE e.deployment_id=:deployment_id AND e.status='active'
      AND NOT EXISTS (SELECT 1 FROM eligible_relations r
          WHERE r.subject_entity_id=e.entity_id AND r.predicate=:predicate
            AND r.confirmed)
    ORDER BY e.canonical_name, e.entity_id
    LIMIT :fetch
    """
)

_AGGREGATE_FORMS: dict[str, tuple[TextClause, frozenset[str]]] = {
    "count": (_AGG_COUNT, frozenset()),
    "group_by_predicate": (_AGG_GROUP_BY_PREDICATE, frozenset({"subject_entity_id"})),
    "group_by_object": (_AGG_GROUP_BY_OBJECT, frozenset({"subject_entity_id"})),
    "timeline": (_AGG_TIMELINE, frozenset({"subject_entity_id"})),
    "delta_top_entities": (_AGG_DELTA_TOP_ENTITIES, frozenset({"since"})),
    "predicate_absence": (_AGG_PREDICATE_ABSENCE, frozenset({"predicate"})),
}

_SCAN_EXPORTS = {
    "relation": text(
        """
        SELECT relation_id AS id, coalesce(fact_label, predicate) AS label,
               ingested_at AS at
        FROM relations
        WHERE deployment_id = :deployment_id
        ORDER BY ingested_at, relation_id
        """
    ),
    "observation": text(
        """
        SELECT observation_id AS id, statement AS label, ingested_at AS at
        FROM observations
        WHERE deployment_id = :deployment_id
        ORDER BY ingested_at, observation_id
        """
    ),
    "claim": text(
        """
        SELECT claim_id AS id, left(claim_text, 120) AS label,
               ingested_at AS at
        FROM claims
        WHERE deployment_id = :deployment_id
        ORDER BY ingested_at, claim_id
        """
    ),
}


_CONTRADICTION_MEMBERS_RELATIONS = text(
    """
    SELECT member.contradiction_group, member.fact_id,
           member.fact_label AS label,
           member.evidence_count,
           member.valid_from, member.valid_until, fact.valid_precision, member.ingested_at,
           NULL::timestamptz AS invalidated_at, member.support_state
    FROM memory_v1.contradiction_members_current AS member
    JOIN memory_v1.facts_visible_history AS fact
      ON fact.deployment_id=member.deployment_id AND fact.fact_kind=member.fact_kind AND fact.fact_id=member.fact_id
    WHERE member.deployment_id = :deployment_id
      AND member.fact_kind = 'relation'
      AND member.contradiction_group = ANY(CAST(:groups AS uuid[]))
    ORDER BY member.contradiction_group, member.ingested_at, member.fact_id
    """
)

_CONTRADICTION_MEMBERS_OBSERVATIONS = text(
    """
    SELECT member.contradiction_group, member.fact_id,
           member.fact_label AS label,
           member.evidence_count,
           member.valid_from, member.valid_until, fact.valid_precision, member.ingested_at,
           NULL::timestamptz AS invalidated_at, member.support_state
    FROM memory_v1.contradiction_members_current AS member
    JOIN memory_v1.facts_visible_history AS fact
      ON fact.deployment_id=member.deployment_id AND fact.fact_kind=member.fact_kind AND fact.fact_id=member.fact_id
    WHERE member.deployment_id = :deployment_id
      AND member.fact_kind = 'observation'
      AND member.contradiction_group = ANY(CAST(:groups AS uuid[]))
    ORDER BY member.contradiction_group, member.ingested_at, member.fact_id
    """
)

_CONTRADICTION_MEMBERS = {
    "relation": _CONTRADICTION_MEMBERS_RELATIONS,
    "observation": _CONTRADICTION_MEMBERS_OBSERVATIONS,
}

_CURRENT_FACT_LABELS = text(
    """
    SELECT fact.fact_id,
           coalesce(fact.fact_label, fact.statement, fact.predicate) AS label
    FROM memory_v1.facts_current AS fact
    WHERE fact.deployment_id = :deployment_id
      AND fact.fact_kind = :fact_kind
      AND fact.fact_id = ANY(CAST(:fact_ids AS uuid[]))
    ORDER BY fact.fact_id
    """
)

_OPEN_SUPPORT_FLAGS = text(
    f"""
    -- a fact under an OPEN support_withdrawn review carries support=withdrawn
    -- in the envelope (D54: flagged, not vanished). "Open" is pending OR
    -- deferred — an 'uncertain' verdict defers but leaves the flag standing,
    -- matching review._SELECT_OPEN_FLAG and the lifecycle reconciler; a
    -- review on an archived document's claim is moot (D159).
    SELECT (q.candidate ->> 'fact_id')::uuid AS fact_id
    FROM review_queue q
    WHERE q.deployment_id = :deployment_id
      AND q.item_kind = 'support_withdrawn'
      AND q.status IN ('pending', 'deferred')
      AND q.candidate ->> 'fact_kind' = :fact_kind
      AND (q.candidate ->> 'fact_id') = ANY(:fact_ids)
      AND NOT {REVIEW_MOOT_SQL}
    """
)


class _Touched(tuple[UUID, ...]):
    """Touched pending lineages plus whether every probe was complete (§8.6)."""

    complete: bool

    def __new__(cls, ids: Iterable[UUID], *, complete: bool) -> "_Touched":
        """Build from the lineages found and the probes' completeness."""
        result = super().__new__(cls, tuple(ids))
        result.complete = complete
        return result


def _touched_complete(touched: Sequence[UUID]) -> bool:
    """Whether a pending probe ran to completion (plain tuples: yes)."""
    return bool(getattr(touched, "complete", True))
