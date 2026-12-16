"""Machine-verifiable readiness for the ordinary self-host pipeline.

The work ledger remains authoritative. This read model checks exact pipeline
generations, current P1 configuration, live PostgreSQL graph catalog/query
health, and the optional P3 publication boundary. It never executes work.
"""

from collections.abc import Mapping
from datetime import datetime
import time
from typing import Literal
from uuid import UUID
from uuid import uuid4

from sqlalchemy import bindparam
from sqlalchemy import text
from sqlalchemy import Uuid
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from rememberstack.core import chunker_version as packing_generation
from rememberstack.core import ChunkerParams
from rememberstack.core.corpus_export import CorpusPolicy
from rememberstack.core.corpus_export import DEFAULT_CORPUS_POLICY
from rememberstack.core.corpus_export import published_corpus_revision
from rememberstack.model import CapabilityReadiness
from rememberstack.model import PipelineReadinessReport
from rememberstack.model import PipelineStage
from rememberstack.model import PipelineStageReadiness
from rememberstack.model import ReadinessRequirements
from rememberstack.model import VersionPipelineReadiness
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.processing_layers import processing_stage_layer
from rememberstack.spine.corpus_export import served_corpus_documents_on
from rememberstack.spine.graph_catalog import graph_catalog_problems
from rememberstack.spine.pending_processing_quotes import pending_processing_quotes_on
from rememberstack.spine.postgres_graph_sql import CURRENT_NEIGHBORHOOD_GUARD
from rememberstack.spine.postgres_graph_sql import CURRENT_NEIGHBORHOOD_ONE_HOP
from rememberstack.spine.postgres_graph_sql import HISTORY_NEIGHBORHOOD_GUARD
from rememberstack.spine.postgres_graph_sql import HISTORY_NEIGHBORHOOD_ONE_HOP
from rememberstack.spine.processing_layers import layer_configuration_on
from rememberstack.spine.provider_cost import managed_projection_statuses_on

_FACTS_PREREQUISITES = {
    PipelineStage.STRUCTURE: PipelineStage.CONVERT,
    PipelineStage.CHUNK: PipelineStage.STRUCTURE,
    PipelineStage.EMBED_CHUNK: PipelineStage.CHUNK,
    PipelineStage.EXTRACT_CLAIMS: PipelineStage.EMBED_CHUNK,
    PipelineStage.GROUND_CLAIMS: PipelineStage.EXTRACT_CLAIMS,
    PipelineStage.NORMALIZE_RELATIONS: PipelineStage.GROUND_CLAIMS,
    PipelineStage.ADJUDICATE_OBSERVATIONS: PipelineStage.NORMALIZE_RELATIONS,
    PipelineStage.ADJUDICATE_SUPERSESSION: PipelineStage.ADJUDICATE_OBSERVATIONS,
    PipelineStage.EMBED_CLAIM: PipelineStage.ADJUDICATE_OBSERVATIONS,
    PipelineStage.RECONCILE: PipelineStage.ADJUDICATE_SUPERSESSION,
    PipelineStage.LABEL_RELATION: PipelineStage.RECONCILE,
}
_CLAIMS_PREREQUISITES = {
    **_FACTS_PREREQUISITES,
    PipelineStage.EMBED_CLAIM: PipelineStage.GROUND_CLAIMS,
    PipelineStage.RECONCILE: PipelineStage.GROUND_CLAIMS,
}


def _with_dead_letter_blockers(
    *, stages: list[PipelineStageReadiness], facts_expected: bool
) -> tuple[PipelineStageReadiness, ...]:
    """Name the terminal ancestor of each unscheduled stage on its own branch."""
    prerequisites = _FACTS_PREREQUISITES if facts_expected else _CLAIMS_PREREQUISITES
    by_stage = {PipelineStage(item.stage): item for item in stages}
    result: list[PipelineStageReadiness] = []
    for item in stages:
        stage = PipelineStage(item.stage)
        while (
            item.status == "missing"
            or (item.status == "succeeded" and item.finished_at is None)
        ) and (upstream_stage := prerequisites.get(stage)) is not None:
            upstream = by_stage.get(upstream_stage)
            if upstream is None:
                break
            if upstream.status == "dead_letter":
                item = item.model_copy(
                    update={"status": "missing", "blocked_by": upstream.stage}
                )
                break
            if upstream.status != "missing" and not (
                upstream.status == "succeeded" and upstream.finished_at is None
            ):
                break
            stage = upstream_stage
        result.append(item)
    return tuple(result)


class PipelineReadinessCatalog:
    """Read exact per-version stage and aggregate-projection completion."""

    def __init__(
        self,
        *,
        engine: Engine,
        expected_components: Mapping[PipelineStage, str],
        corpus_policy: CorpusPolicy = DEFAULT_CORPUS_POLICY,
        model_bindings: Mapping[str, str] | None = None,
        build_revision: str = "",
    ) -> None:
        """Bind the spine and the component generations this process serves."""
        self._engine = engine
        self._expected = tuple(expected_components.items())
        self._corpus_policy = corpus_policy
        self._model_bindings = dict(model_bindings or {})
        self._build_revision = build_revision
        self._graph_catalog_verified_at: float | None = None
        self._graph_catalog_cache_seconds = 30.0

    def normalization_failed_on(
        self, *, connection: Connection, version_id: UUID
    ) -> bool:
        """Recheck a normalization failure with the claim attempts locked."""
        components = dict(self._expected)
        parameters = {
            "version_ids": (version_id,),
            "normalize_version": components[PipelineStage.NORMALIZE_RELATIONS],
            "chunker_version": packing_generation(params=ChunkerParams()),
            "extractor_version": components[PipelineStage.EXTRACT_CLAIMS],
        }
        # A concurrent fan-out may already own several attempts. Skip this
        # readiness pass rather than wait while holding locks it may need.
        if not connection.execute(_LOCK_NORMALIZE_CLAIMS, parameters).scalar_one():
            return False
        row = (
            connection.execute(_NORMALIZE_CLAIM_STATUS, parameters)
            .mappings()
            .one_or_none()
        )
        return row is not None and row["status"] == "dead_letter"

    def inspect(
        self,
        *,
        version_ids: tuple[UUID, ...],
        require: ReadinessRequirements,
        layers: frozenset[ProcessingLayer] | None = None,
        discharged_as_skipped: bool = True,
        include_blockers: bool = False,
        include_pending_quote: bool = False,
        include_processing: bool = False,
    ) -> PipelineReadinessReport:
        """Return readiness without mutating or waiting for the pipeline.

        D143: the expected stages are those of ``layers`` — by default the
        layers the deployment serves now; a managed receipt passes the layers
        of the profile the version was measured under. With every layer
        expected the report is exactly the pre-D143 one. Serving readiness
        reads a discharged layer's stages as ``skipped``; a receipt passes
        ``discharged_as_skipped=False`` so only stages that really ran count.

        ``include_blockers`` adds dead-letter diagnostics and checks that
        grounding finished before marking zero-claim normalization succeeded.
        """
        from rememberstack.workers.reconcile import RECONCILE_CLAIMS_VERSION

        version_ids = tuple(dict.fromkeys(version_ids))
        if not version_ids:
            raise ValueError("pipeline readiness requires at least one version_id")
        expected_components = dict(self._expected)
        extract_version = expected_components.get(PipelineStage.EXTRACT_CLAIMS)
        ground_version = expected_components.get(PipelineStage.GROUND_CLAIMS)
        normalize_version = expected_components.get(PipelineStage.NORMALIZE_RELATIONS)
        obs_flush_version = expected_components.get(
            PipelineStage.ADJUDICATE_OBSERVATIONS
        )
        # Packing generation on chunk rows includes params (D58); the CHUNK
        # processing_state component_version is the bare algorithm pin. Use the
        # default pack params for the active grid filter (compose/selfhost default).
        chunk_version = packing_generation(params=ChunkerParams())
        with self._engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            checked_at = connection.execute(
                text("SELECT statement_timestamp()")
            ).scalar_one()
            # D159: a forgotten version answers exactly as an unknown one.
            forgotten = set(
                connection.execute(
                    _FORGOTTEN_VERSIONS, {"version_ids": list(version_ids)}
                ).scalars()
            )
            lookup_ids = tuple(v for v in version_ids if v not in forgotten)
            pending_quotes = (
                pending_processing_quotes_on(
                    connection=connection, version_ids=lookup_ids
                )
                if include_pending_quote
                else {}
            )
            rows = (
                connection.execute(_VERSION_WORK, {"version_ids": lookup_ids})
                .mappings()
                .all()
            )
            extract_rows = []
            for stage, component_version in self._expected:
                if stage not in (
                    PipelineStage.EXTRACT_CLAIMS,
                    PipelineStage.GROUND_CLAIMS,
                ):
                    continue
                extract_rows.extend(
                    connection.execute(
                        _EXTRACT_CHUNK_STATUS,
                        {
                            "version_ids": lookup_ids,
                            "extractor_version": component_version,
                            "chunker_version": chunk_version,
                            "extraction_stage": stage.value,
                        },
                    )
                    .mappings()
                    .all()
                )
            normalize_rows = ()
            if (
                normalize_version is not None
                and chunk_version is not None
                and extract_version is not None
            ):
                normalize_rows = (
                    connection.execute(
                        _NORMALIZE_CLAIM_STATUS,
                        {
                            "version_ids": lookup_ids,
                            "normalize_version": normalize_version,
                            "chunker_version": chunk_version,
                            "extractor_version": extract_version,
                        },
                    )
                    .mappings()
                    .all()
                )
            obs_flush_rows = ()
            if obs_flush_version is not None and normalize_version is not None:
                obs_flush_rows = (
                    connection.execute(
                        _ENTITY_OBS_FLUSH_STATUS,
                        {
                            "version_ids": lookup_ids,
                            "obs_flush_version": obs_flush_version,
                            "normalizer_version": normalize_version,
                        },
                    )
                    .mappings()
                    .all()
                )
            configuration = layer_configuration_on(connection=connection)
            expected_layers = configuration.served if layers is None else layers
            version_targets = (
                {
                    UUID(str(row["version_id"])): row
                    for row in connection.execute(
                        _VERSION_PROCESSING_TARGETS, {"version_ids": lookup_ids}
                    ).mappings()
                }
                if lookup_ids
                else {}
            )
            projection_statuses = (
                managed_projection_statuses_on(
                    connection=connection, version_ids=lookup_ids
                )
                if ProcessingLayer.FACTS in expected_layers
                else {}
            )
            awaiting_admission = {
                (row["version_id"], ProcessingLayer(row["layer"]))
                for row in connection.execute(
                    _GAPS_AWAITING_ADMISSION, {"version_ids": lookup_ids}
                ).mappings()
            }
            discharged = {
                (UUID(str(row["version_id"])), ProcessingLayer(str(row["layer"])))
                for row in connection.execute(
                    _DISCHARGED_GAPS, {"version_ids": lookup_ids}
                ).mappings()
            }
            claims_reconcile_rows = (
                ()
                if ProcessingLayer.FACTS in expected_layers
                else connection.execute(
                    _CLAIMS_RECONCILE_WORK,
                    {
                        "version_ids": lookup_ids,
                        "claims_version": RECONCILE_CLAIMS_VERSION,
                    },
                )
                .mappings()
                .all()
            )
            p1_ready = bool(connection.execute(_P1_READY).scalar_one())
            document_binding_generation = connection.execute(
                _DOCUMENT_BINDING_GENERATION
            ).scalar_one()
            verify_graph_catalog = (
                self._graph_catalog_verified_at is None
                or time.monotonic() - self._graph_catalog_verified_at
                >= self._graph_catalog_cache_seconds
            )
            p3_ready, p3_reason, p3_revision = _corpus_readiness_on(
                connection=connection,
                version_ids=version_ids,
                policy=self._corpus_policy,
            )
            live_graph_ready, live_graph_reason = _live_graph_status(
                connection=connection,
                checked_at=checked_at,
                verify_catalog=verify_graph_catalog,
            )
            if live_graph_ready and verify_graph_catalog:
                self._graph_catalog_verified_at = time.monotonic()
        by_key = {
            (
                UUID(str(row["target_id"])),
                PipelineStage(str(row["stage"])),
                str(row["component_version"]),
            ): row
            for row in rows
        }
        # Chunk-grain extract (D84): the derived status REPLACES a version-level
        # row, exactly as D88 normalize does below. The version-level
        # extract_claims row is the fan-out coordinator — under D84 it succeeds
        # once it has enqueued one job per chunk, which says nothing about
        # whether those jobs ran. Preferring it whenever it read `succeeded`
        # (the previous behaviour) let coordinator success mask a chunk-derived
        # `missing`, which is the same false-ready this aggregate exists to
        # prevent. Coordinator alone is not extract-complete.
        for row in extract_rows:
            key = (
                UUID(str(row["target_id"])),
                PipelineStage(str(row["stage"])),
                str(row["component_version"]),
            )
            by_key[key] = row
        # Claim-grain normalize (D88): derived status replaces version-level
        # coordinator success (coordinator alone is not normalize-complete).
        for row in normalize_rows:
            key = (
                UUID(str(row["target_id"])),
                PipelineStage.NORMALIZE_RELATIONS,
                str(row["component_version"]),
            )
            by_key[key] = row
        # D90: entity-unit obs flush status replaces version-level coordinator.
        for row in obs_flush_rows:
            key = (
                UUID(str(row["target_id"])),
                PipelineStage.ADJUDICATE_OBSERVATIONS,
                str(row["component_version"]),
            )
            by_key[key] = row
        claims_reconciles = {
            UUID(str(row["target_id"])): row for row in claims_reconcile_rows
        }
        versions: list[VersionPipelineReadiness] = []
        for version_id in version_ids:
            target_info = version_targets.get(version_id)
            processing = (
                target_info["processing"]
                if include_processing and target_info is not None
                else None
            )
            if layers is not None:
                version_layers = layers
            elif target_info is not None and target_info["processing"] == "files_only":
                version_layers = frozenset()
            elif (
                target_info is not None
                and target_info["processing"] == "sources"
                and not bool(target_info["has_active_upgrade"])
            ):
                version_layers = frozenset({ProcessingLayer.SOURCES})
            else:
                version_layers = expected_layers
            if (
                layers is None
                and target_info is not None
                and target_info["processing"] == "files_only"
            ):
                versions.append(
                    VersionPipelineReadiness(
                        version_id=version_id,
                        ready=target_info["version_status"] == "ready",
                        stages=(),
                        processing=processing,
                        pending_processing_quote=None,
                    )
                )
                continue
            version_facts_expected = ProcessingLayer.FACTS in version_layers
            stage_rows: list[PipelineStageReadiness] = []
            for stage, configured_version in self._expected:
                layer = processing_stage_layer(
                    stage=stage, facts_expected=version_facts_expected
                )
                if layer not in version_layers:
                    continue
                component_version = configured_version
                row = by_key.get((version_id, stage, component_version))
                if (
                    include_blockers
                    and stage is PipelineStage.NORMALIZE_RELATIONS
                    and row is not None
                    and row.get("no_claims")
                    and ground_version is not None
                ):
                    # Zero claims only completes normalize after grounding
                    # had a chance to produce them.
                    ground = by_key.get(
                        (version_id, PipelineStage.GROUND_CLAIMS, ground_version)
                    )
                    if (
                        ground is None
                        or ground["status"] != "succeeded"
                        or ground["finished_at"] is None
                    ):
                        row = None
                if stage is PipelineStage.RECONCILE and layer is ProcessingLayer.CLAIMS:
                    # Facts not expected: a succeeded full reconcile from before
                    # the switch satisfies the claims reconcile (D143 §4.5).
                    claims_row = claims_reconciles.get(version_id)
                    if row is None or row["status"] != "succeeded":
                        row = claims_row
                        component_version = RECONCILE_CLAIMS_VERSION
                status = "missing" if row is None else str(row["status"])
                finished_at = None if row is None else row["finished_at"]
                defer_reason = None if row is None else row["defer_reason"]
                if (
                    status in {"missing", "pending"}
                    and (version_id, layer) in awaiting_admission
                ):
                    status = "pending"
                    defer_reason = "admission"
                if stage is PipelineStage.LABEL_RELATION:
                    projection = projection_statuses.get(version_id)
                    if projection is not None and status in {"succeeded", "skipped"}:
                        status = str(projection["status"])
                        projection_finished_at = projection["finished_at"]
                        if status == "pending":
                            finished_at = None
                        elif (
                            finished_at is not None
                            and projection_finished_at is not None
                        ):
                            finished_at = max(finished_at, projection_finished_at)
                if (
                    discharged_as_skipped
                    and status != "succeeded"
                    and (version_id, layer) in discharged
                ):
                    # D143 §5.3: a superseded living version the layer will
                    # never process (its gap was discharged).
                    status = "skipped"
                    finished_at = checked_at
                stage_rows.append(
                    PipelineStageReadiness.model_validate(
                        {
                            "stage": stage.value,
                            "component_version": component_version,
                            "status": status,
                            "finished_at": finished_at,
                            "defer_reason": defer_reason,
                        }
                    )
                )
            stages = (
                _with_dead_letter_blockers(
                    stages=stage_rows, facts_expected=version_facts_expected
                )
                if include_blockers
                else tuple(stage_rows)
            )
            versions.append(
                VersionPipelineReadiness(
                    version_id=version_id,
                    ready=all(
                        item.status in {"succeeded", "skipped"}
                        and item.finished_at is not None
                        for item in stages
                    ),
                    stages=stages,
                    processing=processing,
                    pending_processing_quote=pending_quotes.get(version_id),
                )
            )
        versions_ready = all(version.ready for version in versions)
        report_dead_letter = include_blockers and any(
            stage.status == "dead_letter"
            for version in versions
            for stage in version.stages
        )
        capabilities: dict[
            Literal["pipeline", "p1", "live_graph", "p3"], CapabilityReadiness
        ] = {
            "pipeline": CapabilityReadiness(
                required=require.pipeline,
                ready=versions_ready,
                checked_at=checked_at,
                reason=(
                    "ready"
                    if versions_ready
                    else "stage_dead_lettered"
                    if report_dead_letter
                    else "stage_incomplete"
                ),
            ),
            "p1": CapabilityReadiness(
                required=require.p1,
                ready=p1_ready,
                checked_at=checked_at,
                reason="ready" if p1_ready else "search_channel_incomplete",
            ),
            "live_graph": CapabilityReadiness(
                required=require.live_graph,
                ready=live_graph_ready,
                checked_at=checked_at,
                reason=live_graph_reason,
            ),
            "p3": CapabilityReadiness(
                required=require.p3,
                ready=p3_ready,
                checked_at=checked_at,
                reason=p3_reason,
                version=p3_revision,
            ),
        }
        ready = all(
            not capability.required or capability.ready
            for capability in capabilities.values()
        )
        return PipelineReadinessReport(
            ready=ready,
            versions=tuple(versions),
            capabilities=capabilities,
            document_binding_generation=document_binding_generation,
            model_bindings=self._model_bindings,
            build_revision=self._build_revision,
        )


def _corpus_readiness_on(
    *, connection: Connection, version_ids: tuple[UUID, ...], policy: CorpusPolicy
) -> tuple[bool, str, str | None]:
    """Per-selection success markers; unrelated publication proves nothing."""
    version_documents = dict(
        connection.execute(
            text("""SELECT version_id, doc_id FROM document_versions
        WHERE version_id = ANY(CAST(:ids AS uuid[])) AND deleted_at IS NULL"""),
            {"ids": list(version_ids)},
        )
        .tuples()
        .all()
    )
    # Readiness accepts 1,000 versions. Keep this a bounded batch rather than
    # two round trips per version, within the same consistent authority cut.
    documents = served_corpus_documents_on(
        connection=connection, doc_ids=tuple(set(version_documents.values()))
    )
    revisions: list[str] = []
    for version_id in version_ids:
        doc_id = version_documents.get(version_id)
        document = documents.get(doc_id) if doc_id is not None else None
        if document is None:
            return False, "corpus_publication_incomplete", None
        if document.version_id != version_id:
            return False, "p3_version_not_served", None
        revision = published_corpus_revision(
            document, version_id=version_id, policy=policy
        )
        if revision is None:
            return False, "corpus_publication_incomplete", None
        revisions.append(revision)
    return True, "ready", revisions[0] if len(revisions) == 1 else None


_FORGOTTEN_VERSIONS = text(
    """
    SELECT DISTINCT v FROM forgets, unnest(version_ids) v
    WHERE version_ids && CAST(:version_ids AS uuid[])
    """
)

_VERSION_WORK = text(
    """
    SELECT target_id, stage::text AS stage, component_version,
           status::text AS status, finished_at, defer_reason::text AS defer_reason
    FROM processing_state
    WHERE target_kind = 'document_version'
      AND target_id IN :version_ids
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

_VERSION_PROCESSING_TARGETS = text(
    """
    SELECT v.version_id, v.processing, v.status::text AS version_status,
           EXISTS (
             SELECT 1 FROM managed_ingest_measurements u
             LEFT JOIN managed_ingest_outcomes uo ON uo.measurement_id = u.measurement_id
             WHERE u.upgrade_version_id = v.version_id
               AND u.measurement_scope = 'layer_upgrade'
               AND u.delivery_state IN ('pending', 'parked', 'accepted')
               AND uo.measurement_id IS NULL
           ) AS has_active_upgrade
    FROM document_versions v
    JOIN documents d ON d.doc_id = v.doc_id
    WHERE v.version_id IN :version_ids
      AND v.deleted_at IS NULL
      AND d.deleted_at IS NULL
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

_GAPS_AWAITING_ADMISSION = text("""
    SELECT gap.version_id, gap.layer FROM processing_layer_gaps gap
    JOIN managed_ingest_measurements measurement
      ON measurement.version_id = gap.version_id
     AND measurement.measurement_scope = 'ingest'
    WHERE gap.version_id IN :version_ids
      AND gap.entered_at IS NULL AND gap.discharged_at IS NULL
      AND measurement.provider_cost_tariffs IS NOT NULL
      AND (measurement.processing_profile_id LIKE '%-sources-v1'
           OR (gap.layer='facts' AND measurement.processing_profile_id LIKE '%-claims-v1'))
      AND NOT EXISTS (
        SELECT 1 FROM managed_ingest_measurements upgrade
        LEFT JOIN managed_ingest_outcomes upgrade_outcome
          ON upgrade_outcome.measurement_id = upgrade.measurement_id
        WHERE upgrade.upgrade_version_id = gap.version_id
          AND upgrade.measurement_scope = 'layer_upgrade'
          AND upgrade.delivery_state = 'accepted'
          AND upgrade.provider_cost_closed_at IS NULL
          AND upgrade_outcome.measurement_id IS NULL
          AND COALESCE(
                CAST(upgrade.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz),
                '-infinity'
              ) > statement_timestamp()
      )
""").bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

_DISCHARGED_GAPS = text(
    """
    SELECT version_id, layer
    FROM processing_layer_gaps
    WHERE version_id IN :version_ids
      AND discharged_at IS NOT NULL
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

_CLAIMS_RECONCILE_WORK = text(
    """
    SELECT target_id, stage::text AS stage, component_version,
           status::text AS status, finished_at, defer_reason::text AS defer_reason
    FROM processing_state
    WHERE target_kind = 'document_version'
      AND target_id IN :version_ids
      AND stage = 'reconcile'
      AND component_version = :claims_version
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

_P1_READY = text(
    """
    SELECT count(*) = 7 AND coalesce(bool_and(ready), false)
    FROM p1_search_channels
    WHERE (target, channel) IN (
        ('chunks', 'semantic'),
        ('claims', 'semantic'),
        ('relations', 'semantic'),
        ('observations', 'semantic'),
        ('entities', 'semantic'),
        ('chunks', 'bm25'),
        ('claims', 'bm25')
      )
    """
)

_DOCUMENT_BINDING_GENERATION = text(
    """
    SELECT document_binding_generation
    FROM deployments
    """
)

_ABSENT_GRAPH_ANCHOR = text(
    """
    SELECT NOT EXISTS (
             SELECT 1
             FROM memory_v1.entities_current
             WHERE entity_id = :candidate_id
           )
       AND NOT EXISTS (
             SELECT 1
             FROM memory_v1.documents_live
             WHERE doc_id = :candidate_id
           )
    """
)

_NEIGHBORHOOD_HEALTH = text(
    """
    SELECT *
    FROM memory_v1.graph_neighborhood(
      :candidate_id, 1, NULL, :checked_at, :checked_at, 1, 8, 8, 1000
    )
    """
)

_PATH_HEALTH = text(
    """
    SELECT *
    FROM memory_v1.graph_path(
      :candidate_id, :candidate_id, 1, NULL,
      :checked_at, :checked_at, 1, 8, 8, 1000
    )
    """
)

_CITATION_PATH_HEALTH = text(
    """
    SELECT *
    FROM memory_v1.graph_citation_path(
      :candidate_id, :candidate_id, 1, 1, 8, 8, 1000
    )
    """
)


def _catalog_problem_reason(problem: str) -> str:
    """Map detailed non-secret catalog diagnostics to a stable reason code."""
    if problem.startswith("server_version_num"):
        return "graph_server_version_mismatch"
    if problem.startswith("extension versions"):
        return "graph_extension_version_mismatch"
    if "role" in problem:
        return "graph_role_contract_mismatch"
    if problem.startswith("helper"):
        return "graph_helper_contract_mismatch"
    return "graph_catalog_mismatch"


def _live_graph_status(
    *, connection: Connection, checked_at: datetime, verify_catalog: bool
) -> tuple[bool, str]:
    """Prove catalog and bounded query health with a stable failure reason."""
    role_active = False
    try:
        if verify_catalog:
            problems = graph_catalog_problems(connection=connection)
            if problems:
                return False, _catalog_problem_reason(problems[0])
        quoted_role = str(
            connection.execute(
                text("SELECT quote_ident('rememberstack_graph_' || current_database())")
            ).scalar_one()
        )
        connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
        connection.exec_driver_sql("SET LOCAL lock_timeout = '500ms'")
        connection.exec_driver_sql(
            "SET LOCAL idle_in_transaction_session_timeout = '5s'"
        )
        connection.exec_driver_sql("SET LOCAL transaction_timeout = '6s'")
        connection.exec_driver_sql("SET LOCAL temp_file_limit = '65536kB'")
        connection.exec_driver_sql("SET LOCAL max_parallel_workers_per_gather = 0")
        connection.exec_driver_sql("SET LOCAL search_path = memory_v1, pg_catalog")
        connection.exec_driver_sql("SET LOCAL work_mem = '16384kB'")
        connection.exec_driver_sql(f"SET LOCAL ROLE {quoted_role}")
        role_active = True
        limits_ready = bool(
            connection.execute(
                text(
                    "SELECT current_user = "
                    "'rememberstack_graph_' || current_database() "
                    "AND current_setting('statement_timeout')::interval = "
                    "interval '5 seconds' "
                    "AND current_setting('lock_timeout')::interval = "
                    "interval '500 milliseconds' "
                    "AND current_setting("
                    "'idle_in_transaction_session_timeout')::interval = "
                    "interval '5 seconds' "
                    "AND current_setting('transaction_timeout')::interval = "
                    "interval '6 seconds' "
                    "AND pg_size_bytes(current_setting('temp_file_limit')) = "
                    "67108864 "
                    "AND pg_size_bytes(current_setting('work_mem')) = 16777216 "
                    "AND current_setting("
                    "'max_parallel_workers_per_gather')::integer = 0 "
                    "AND current_setting('search_path') = "
                    "'memory_v1, pg_catalog'"
                )
            ).scalar_one()
        )
        if not limits_ready:
            return False, "graph_role_runtime_limits_mismatch"
        parameters: dict[str, object] | None = None
        for _attempt in range(2):
            candidate_id = uuid4()
            candidate_parameters: dict[str, object] = {
                "candidate_id": candidate_id,
                "checked_at": checked_at,
            }
            if bool(
                connection.execute(
                    _ABSENT_GRAPH_ANCHOR, candidate_parameters
                ).scalar_one()
            ):
                parameters = candidate_parameters
                break
        if parameters is None:
            return False, "graph_smoke_identifier_collision"
        one_hop_parameters = {
            **parameters,
            "anchor_id": parameters["candidate_id"],
            "max_depth": 1,
            "predicates": None,
            "max_results": 1,
            "expansion_budget": 8,
            "frontier_budget": 8,
            "time_budget_ms": 1000,
            "valid_at": checked_at,
            "believed_at": checked_at,
            "result_offset": 0,
        }
        for guard_statement, one_hop_statement in (
            (CURRENT_NEIGHBORHOOD_GUARD, CURRENT_NEIGHBORHOOD_ONE_HOP),
            (HISTORY_NEIGHBORHOOD_GUARD, HISTORY_NEIGHBORHOOD_ONE_HOP),
        ):
            guard_rows = (
                connection.execute(text(guard_statement), one_hop_parameters)
                .mappings()
                .all()
            )
            if len(guard_rows) != 1 or not bool(guard_rows[0]["admitted"]):
                return False, "graph_one_hop_guard_smoke_failed"
            if connection.execute(text(one_hop_statement), one_hop_parameters).first():
                return False, "graph_one_hop_smoke_failed"
        for reason, statement in (
            ("graph_neighborhood_smoke_failed", _NEIGHBORHOOD_HEALTH),
            ("graph_path_smoke_failed", _PATH_HEALTH),
            ("graph_citation_smoke_failed", _CITATION_PATH_HEALTH),
        ):
            rows = connection.execute(statement, parameters).mappings().all()
            if any(row["row_kind"] == "data" for row in rows):
                return False, reason
            if sum(row["row_kind"] == "status" for row in rows) != 1:
                return False, reason
        connection.exec_driver_sql("RESET ROLE")
        role_active = False
        return True, "ready"
    except (  # error-contract: expected readiness probe returns a coded reason
        SQLAlchemyError
    ):
        return False, "graph_database_or_permission_failed"
    except (KeyError, TypeError, ValueError):
        return False, "graph_smoke_contract_failed"
    finally:
        if role_active:
            try:
                connection.exec_driver_sql("RESET ROLE")
            except (  # error-contract: exempt role cleanup; connection closes below
                SQLAlchemyError
            ):
                pass


# D84/D122: Selection and Claimify target chunks; derive their version status
# for the version's current representation only.
_EXTRACT_CHUNK_STATUS = text(
    """
    -- `finished_at` mirrors the ledger's own invariant: it is stamped exactly
    -- on the terminal transitions (`succeeded`, `dead_letter`) and cleared
    -- again when a row leaves terminal (`_REPLAY_DEAD_LETTER` sets it NULL).
    -- Two things broke that here. A `now()` fallback in the COALESCE fabricated
    -- a completion instant for work that never completed — a different one on
    -- every inspection — so it was removed; a stage with no observed completion
    -- now reports none. And because the status is DERIVED by aggregating over
    -- chunks, a still-running stage can hold real timestamps from the chunks
    -- that already succeeded, so the outer CASE suppresses those. It admits
    -- `dead_letter`: that is terminal and its ledger timestamp is the honest
    -- answer to "when did this stop", which an operator needs most precisely
    -- when the stage has died.
    SELECT target_id, stage, component_version, status,
           CASE
             WHEN status IN ('succeeded', 'dead_letter') THEN finished_at
           END AS finished_at,
           CASE
             WHEN status = 'pending' THEN pending_defer_reason
             WHEN status = 'failed' THEN 'retry_backoff'
           END AS defer_reason
    FROM (
        SELECT v.version_id AS target_id,
               CAST(:extraction_stage AS text) AS stage,
               :extractor_version AS component_version,
               CASE
                 -- No current representation at all: convert/structure have not
                 -- produced one, so extraction cannot have happened. This is NOT
                 -- the D84 empty-document case — an empty document still HAS a
                 -- representation, it just yields zero chunks. Collapsing the two
                 -- reported `succeeded` for a version that had not been converted.
                 WHEN count(r.representation_id) = 0 THEN 'missing'
                 -- A representation with no chunks AT ALL is genuinely terminal
                 -- (D84: embed hops straight to normalize for an empty document).
                 WHEN COALESCE(max(any_chunks.total), 0) = 0 THEN 'succeeded'
                 -- Chunks exist, but none under the grid this readiness check is
                 -- asking about. That is NOT terminal: it means extraction for the
                 -- generation we can see never ran, and reporting 'succeeded' here
                 -- told an agent its memory was queryable when nothing had been
                 -- extracted. Refuse to claim success we cannot observe.
                 WHEN count(c.chunk_id) = 0 THEN 'missing'
                 WHEN count(c.chunk_id) FILTER (
                        WHERE p.status = 'succeeded'
                      ) = count(c.chunk_id)
                   THEN 'succeeded'
                 WHEN bool_or(p.status = 'dead_letter') THEN 'dead_letter'
                 WHEN bool_or(p.status = 'running') THEN 'running'
                 WHEN bool_or(p.status = 'failed') THEN 'failed'
                 WHEN bool_or(p.status = 'pending') THEN 'pending'
                 ELSE 'missing'
               END AS status,
               min(p.defer_reason::text) FILTER (
                 WHERE p.status = 'pending'
               ) AS pending_defer_reason,
               -- No `now()` fallback: for the D84 empty-document arm the honest
               -- completion time is the version's embed_chunk success, which the
               -- worker stamps even when there are zero chunks. If that row is
               -- absent, embed never ran, so extraction cannot be complete and
               -- this correctly yields NULL rather than inventing a timestamp
               -- that would make the version report ready.
               COALESCE(
                 max(p.finished_at),
                 max(embed.finished_at)
               ) AS finished_at
        FROM document_versions v
        LEFT JOIN document_representations r
          ON r.representation_id = v.current_representation_id
        -- Grid-independent chunk presence, as a LATERAL scalar rather than a
        -- second join on `chunks`: joining twice would multiply this row set by the
        -- chunk count (a 1k-chunk representation becomes 1M rows) for a number we
        -- only need once per version.
        LEFT JOIN LATERAL (
          SELECT count(*) AS total
          FROM chunks ac
          WHERE ac.representation_id = r.representation_id
        ) any_chunks ON TRUE
        LEFT JOIN chunks c
          ON c.representation_id = r.representation_id
         AND c.chunker_version = :chunker_version
        LEFT JOIN processing_state p
          ON p.target_kind = 'chunk'
         AND p.target_id = c.chunk_id
         AND p.stage = :extraction_stage
         AND p.component_version = :extractor_version
        LEFT JOIN processing_state embed
          ON embed.target_kind = 'document_version'
         AND embed.target_id = v.version_id
         AND embed.stage = 'embed_chunk'
         AND embed.status = 'succeeded'
        WHERE v.version_id IN :version_ids
        GROUP BY v.version_id
    
    ) derived
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

# D88: normalize_relations primary rows target claims; derive version status.
# dead_letter blocks readiness. Version-level coordinator success is ignored.
_NORMALIZE_CLAIM_WORK_SQL = """
    FROM document_versions v
    LEFT JOIN document_representations r
      ON r.representation_id = v.current_representation_id
    LEFT JOIN chunks c
      ON c.representation_id = r.representation_id
     AND c.chunker_version = :chunker_version
    -- D56: occurrence map is chunk_claims; claims.chunk_id is origin only.
    LEFT JOIN chunk_claims cc
      ON cc.chunk_id = c.chunk_id
    LEFT JOIN claims cl
      ON cl.claim_id = cc.claim_id
     AND cl.extractor_version = :extractor_version
    LEFT JOIN processing_state p
      ON p.target_kind = 'claim'
     AND p.target_id = cl.claim_id
     AND p.stage = 'normalize_relations'
     AND p.component_version = :normalize_version
"""
_LOCK_NORMALIZE_CLAIMS = text(f"""
    WITH expected AS MATERIALIZED (
        SELECT DISTINCT p.processing_id {_NORMALIZE_CLAIM_WORK_SQL}
        WHERE v.version_id IN :version_ids
          AND p.processing_id IS NOT NULL
    ), locked AS MATERIALIZED (
        SELECT work.processing_id FROM processing_state work JOIN expected USING (processing_id)
        ORDER BY work.processing_id FOR SHARE OF work SKIP LOCKED
    )
    SELECT (SELECT count(*) FROM locked) = (SELECT count(*) FROM expected)
""").bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))
_NORMALIZE_CLAIM_STATUS = text(
    f"""
    -- Same terminal gate as the extract block above, for the same reason: the
    -- status is derived by aggregating over claims, so a stage still running
    -- can hold real timestamps from claims that already succeeded. Normalize
    -- never had the `now()` fabrication, so this only suppresses a misleading
    -- completion time; it never invents one.
    SELECT target_id, stage, component_version, status, no_claims,
           CASE
             WHEN status IN ('succeeded', 'dead_letter') THEN finished_at
           END AS finished_at,
           CASE
             WHEN status = 'pending' THEN pending_defer_reason
             WHEN status = 'failed' THEN 'retry_backoff'
           END AS defer_reason
    FROM (
    SELECT v.version_id AS target_id,
           'normalize_relations'::text AS stage,
           :normalize_version AS component_version,
           count(cl.claim_id) = 0 AS no_claims,
           CASE
             WHEN count(cl.claim_id) = 0 THEN 'succeeded'
             WHEN count(cl.claim_id) FILTER (
                    WHERE effective.status = 'succeeded'
                  ) = count(cl.claim_id)
               THEN 'succeeded'
             WHEN bool_or(effective.status = 'dead_letter') THEN 'dead_letter'
             WHEN bool_or(effective.status = 'running') THEN 'running'
             WHEN bool_or(effective.status = 'failed') THEN 'failed'
             WHEN bool_or(effective.status = 'pending') THEN 'pending'
             ELSE 'missing'
           END AS status,
           min(p.defer_reason::text) FILTER (
             WHERE effective.status = 'pending'
           ) AS pending_defer_reason,
           COALESCE(
             max(p.finished_at),
             max(embed.finished_at)
           ) AS finished_at
    {_NORMALIZE_CLAIM_WORK_SQL}
    LEFT JOIN managed_ingest_measurements mine
      ON (mine.upgrade_version_id=v.version_id OR mine.version_id=v.version_id)
      AND mine.delivery_state='accepted' AND mine.provider_cost_tariffs IS NOT NULL
      AND mine.provider_cost_closed_at IS NULL
      AND mine.processing_profile_id NOT LIKE ALL(ARRAY['%-claims-v1','%-sources-v1'])
      AND CAST(mine.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz)
          > statement_timestamp()
    LEFT JOIN managed_ingest_measurements prior
      ON (prior.version_id = CAST(p.payload->>'version_id' AS uuid)
          OR prior.upgrade_version_id = CAST(p.payload->>'version_id' AS uuid))
      AND COALESCE(prior.version_id, prior.upgrade_version_id)<>v.version_id
      AND prior.provider_cost_tariffs IS NOT NULL
      AND prior.processing_profile_id NOT LIKE ALL(ARRAY['%-claims-v1','%-sources-v1'])
    -- A funded sibling can take over a terminal job after the earlier quote
    -- ends. Keep it pending through that boundary, even if fan-out already ran.
    CROSS JOIN LATERAL (
        SELECT CASE WHEN p.status='dead_letter' AND mine.measurement_id IS NOT NULL
                         AND prior.measurement_id IS NOT NULL
                    THEN 'pending'::processing_status ELSE p.status END AS status
    ) effective
    LEFT JOIN processing_state embed
      ON embed.target_kind = 'document_version'
     AND embed.target_id = v.version_id
     AND embed.stage = 'embed_chunk'
     AND embed.status = 'succeeded'
    WHERE v.version_id IN :version_ids
    GROUP BY v.version_id
    ) derived
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

# D90: derive adjudicate_observations from entity units / version_state.
# State and membership are pinned to the active normalizer generation so an
# older empty_complete cannot satisfy a newer composed generation.
_ENTITY_OBS_FLUSH_STATUS = text(
    """
    SELECT target_id, stage, component_version, status,
           CASE WHEN status IN ('succeeded', 'dead_letter') THEN finished_at END AS finished_at,
           CASE
             WHEN status = 'pending' THEN pending_defer_reason
             WHEN status = 'failed' THEN 'retry_backoff'
           END AS defer_reason
    FROM (
    SELECT v.version_id AS target_id,
           'adjudicate_observations'::text AS stage,
           :obs_flush_version AS component_version,
           CASE
             WHEN bool_or(s.fanout_status IN ('empty_complete', 'barrier_complete'))
               THEN 'succeeded'
             WHEN count(u.unit_id) = 0 THEN 'missing'
             WHEN count(u.unit_id) FILTER (WHERE p.status = 'succeeded') = count(u.unit_id)
               THEN 'succeeded'
             WHEN bool_or(p.status = 'dead_letter') THEN 'dead_letter'
             WHEN bool_or(p.status = 'running') THEN 'running'
             WHEN bool_or(p.status = 'failed') THEN 'failed'
             WHEN bool_or(p.status = 'pending') THEN 'pending'
             ELSE 'missing'
           END AS status,
           min(p.defer_reason::text) FILTER (
             WHERE p.status = 'pending'
           ) AS pending_defer_reason,
           COALESCE(max(s.completed_at), max(p.finished_at)) AS finished_at
    FROM document_versions v
    LEFT JOIN obs_flush_version_state s
      ON s.version_id = v.version_id
     AND s.normalizer_version = :normalizer_version
    LEFT JOIN obs_flush_entity_units u
      ON u.version_id = v.version_id
     AND u.normalizer_version = :normalizer_version
    LEFT JOIN processing_state p
      ON p.target_kind = 'entity'
     AND p.target_id = u.unit_id
     AND p.stage = 'adjudicate_observations'
     AND p.component_version = :obs_flush_version
    WHERE v.version_id IN :version_ids
    GROUP BY v.version_id
    ) derived
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))
