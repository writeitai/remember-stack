"""D184 managed sources-to-full layer upgrade eligibility, enrollment, and status.

A managed deployment configured for sources-only processing closes each
version's original ``-sources-v1`` measurement, outcome, and cost attestation
when ``embed_chunk`` finishes. This module inspects which historical versions
can safely upgrade to full processing (``claims`` and ``facts``), enrolls
deterministic ``measurement_scope = 'layer_upgrade'`` rows atomically with
enabling both layers under the exclusive layer fence, and reports upgrade
progress without mutating any original ``'ingest'`` receipt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
import json
from typing import Literal
from uuid import UUID
from uuid import uuid5

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.core.metering import v4_processing_profile_id
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import ProcessingLane
from rememberstack.model.metering import EVIDENCE_UNIT
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedLayerUpgradeMeasurementV1
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.spine.processing_layers import ensure_promotion_gaps_on
from rememberstack.spine.processing_layers import layer_configuration_on
from rememberstack.spine.processing_layers import take_layer_fence_on

_UPGRADE_MEASUREMENT_NAMESPACE = UUID("7f2b0d84-8f3d-4c8e-9b6a-0c81f5362d18")
"""Fixed UUIDv5 namespace deriving deterministic upgrade measurement IDs."""


class LayerUpgradeError(ValueError):
    """A managed layer upgrade cannot proceed under the current deployment state."""

    def __init__(self, *, code: str, message: str) -> None:
        """Keep a machine-readable failure code alongside the human message."""
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class LayerUpgradeSkippedCounts:
    """Explicit counts of live versions excluded from a sources-to-full upgrade."""

    archived: int = 0
    superseded_living: int = 0
    card_or_unmetered: int = 0
    sources_incomplete_or_failed: int = 0
    incompatible_representation: int = 0
    already_full: int = 0
    files_only: int = 0


@dataclass(frozen=True, slots=True)
class EligibleUpgradeVersion:
    """Content-free metadata for one historical version eligible to upgrade."""

    version_id: UUID
    doc_id: UUID
    version_no: int
    versioning_mode: Literal["snapshot", "living"]
    parent_measurement_id: UUID
    parent_measurement_digest: str
    parent_outcome_digest: str
    opaque_lineage_id: str
    opaque_source_version_id: str
    format_family: str
    cost_class: Literal["doc-text", "doc-scan"]
    canonical_source_bytes: int
    native_quantity: int
    measured_tokens: int | None
    source_unit: Literal["page"] | None
    source_quantity: int | None
    max_tokens: int | None
    final_tokens: int
    completed_pages: int | None
    converter_version: str
    existing_upgrade_request_id: UUID | None = None
    existing_measurement_id: UUID | None = None
    existing_delivery_state: str | None = None


@dataclass(frozen=True, slots=True)
class LayerUpgradeEligibilityReport:
    """Ordered eligible versions and explicit skipped counts for a deployment."""

    eligible: tuple[EligibleUpgradeVersion, ...]
    skipped: LayerUpgradeSkippedCounts


@dataclass(frozen=True, slots=True)
class LayerUpgradeEnrollmentResult:
    """Outcome of atomically enrolling eligible versions and enabling full layers."""

    upgrade_request_id: UUID
    enrolled_measurement_ids: tuple[UUID, ...]
    already_enrolled_measurement_ids: tuple[UUID, ...]
    skipped: LayerUpgradeSkippedCounts
    layers_enabled: bool


@dataclass(frozen=True, slots=True)
class LayerUpgradeStatusSummary:
    """Per-state version counts for one managed layer-upgrade request."""

    upgrade_request_id: UUID
    total: int
    waiting_for_funds: int
    running: int
    succeeded: int
    failed: int
    cancelled: int


def upgrade_measurement_id(*, upgrade_request_id: UUID, version_id: UUID) -> UUID:
    """Derive one stable upgrade measurement ID per ``(upgrade_request_id, version_id)``."""
    return uuid5(_UPGRADE_MEASUREMENT_NAMESPACE, f"{upgrade_request_id}:{version_id}")


def inspect_layer_upgrade_eligibility(
    *, engine: Engine
) -> LayerUpgradeEligibilityReport:
    """Inspect which historical versions qualify for a sources-to-full upgrade."""
    with engine.connect() as connection:
        return _inspect_eligibility_on(connection=connection)


def begin_managed_layer_upgrade(
    *,
    engine: Engine,
    deployment_id: UUID,
    scope: ManagedMeterScope,
    upgrade_request_id: UUID,
    version_ids: tuple[UUID, ...] | None = None,
    measured_at: datetime | None = None,
    enable_deployment_layers: bool = True,
) -> LayerUpgradeEnrollmentResult:
    """Enroll eligible versions for paid upgrade and optionally enable full layers.

    Runs under the exclusive layer fence so no fresh upload on a snapshot
    lineage can jump ahead of an enrolled historical edition. Idempotent when
    replayed with the same ``upgrade_request_id``. When
    ``enable_deployment_layers=False`` (D185 per-version promotion), the
    deployment layer ceiling must already permit ``claims`` and ``facts`` and
    ``deployment_processing_layers`` is never mutated.
    """
    if scope.provider_cost_tariffs is None or scope.provider_dispatch_profile is None:
        raise LayerUpgradeError(
            code="provider_cost_scope_required",
            message="managed layer upgrade requires provider-cost tariffs and dispatch profile",
        )
    now = measured_at or datetime.now(timezone.utc)
    with engine.begin() as connection:
        take_layer_fence_on(connection=connection, exclusive=True)
        return enroll_managed_layer_upgrade_on(
            connection=connection,
            deployment_id=deployment_id,
            scope=scope,
            upgrade_request_id=upgrade_request_id,
            version_ids=version_ids,
            measured_at=now,
            enable_deployment_layers=enable_deployment_layers,
        )


def enroll_managed_layer_upgrade_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    scope: ManagedMeterScope,
    upgrade_request_id: UUID,
    version_ids: tuple[UUID, ...] | None = None,
    measured_at: datetime | None = None,
    enable_deployment_layers: bool = True,
) -> LayerUpgradeEnrollmentResult:
    """Enroll eligible versions inside a caller-owned transaction holding the exclusive fence."""
    if scope.provider_cost_tariffs is None or scope.provider_dispatch_profile is None:
        raise LayerUpgradeError(
            code="provider_cost_scope_required",
            message="managed layer upgrade requires provider-cost tariffs and dispatch profile",
        )
    now = measured_at or datetime.now(timezone.utc)
    configuration = layer_configuration_on(connection=connection)
    if not configuration.configured:
        raise LayerUpgradeError(
            code="deployment_not_configured",
            message="cannot upgrade an unconfigured deployment",
        )
    if configuration.claims_enabled != configuration.facts_enabled:
        raise LayerUpgradeError(
            code="unsupported_layer_configuration",
            message="managed layer upgrade supports sources-only to full only",
        )
    if not enable_deployment_layers and not (
        configuration.claims_enabled and configuration.facts_enabled
    ):
        raise LayerUpgradeError(
            code="deployment_layer_ceiling",
            message="deployment layer ceiling does not permit full processing",
        )
    report = _inspect_eligibility_on(
        connection=connection, allow_explicit_sources=version_ids is not None
    )
    eligible_by_id = {item.version_id: item for item in report.eligible}
    already_same_request = {
        row["version_id"]: row["measurement_id"]
        for row in connection.execute(
            _EXISTING_REQUEST_MEASUREMENTS, {"upgrade_request_id": upgrade_request_id}
        ).mappings()
    }
    if version_ids is not None:
        requested_order: list[EligibleUpgradeVersion] = []
        already_enrolled: list[UUID] = []
        seen: set[UUID] = set()
        for version_id in version_ids:
            if version_id in seen:
                continue
            seen.add(version_id)
            if version_id in already_same_request:
                already_enrolled.append(already_same_request[version_id])
                continue
            candidate = eligible_by_id.get(version_id)
            if candidate is None:
                raise LayerUpgradeError(
                    code="ineligible_upgrade_version",
                    message=f"version {version_id} is not eligible for sources-to-full upgrade",
                )
            requested_order.append(candidate)
        covered_ids = set(already_same_request.keys()) | {
            item.version_id for item in requested_order
        }
        for item in requested_order:
            if item.versioning_mode != "snapshot":
                continue
            for earlier in report.eligible:
                if (
                    earlier.doc_id == item.doc_id
                    and earlier.version_no < item.version_no
                    and earlier.version_id not in covered_ids
                    and earlier.existing_measurement_id is None
                ):
                    raise LayerUpgradeError(
                        code="snapshot_predecessor_omitted",
                        message=(
                            f"snapshot version {item.version_id} cannot enroll "
                            f"without earlier eligible version {earlier.version_id}"
                        ),
                    )
        targets = tuple(
            sorted(
                requested_order, key=lambda item: (str(item.doc_id), item.version_no)
            )
        )
    else:
        already_enrolled = list(already_same_request.values())
        targets = tuple(
            item
            for item in report.eligible
            if item.version_id not in already_same_request
        )

    enrolled: list[UUID] = []
    tariffs_json = json.dumps(
        [tariff.model_dump(mode="json") for tariff in scope.provider_cost_tariffs]
    )
    for item in targets:
        if (
            item.existing_upgrade_request_id is not None
            and item.existing_upgrade_request_id != upgrade_request_id
        ):
            raise LayerUpgradeError(
                code="version_already_enrolled_in_other_upgrade",
                message=(
                    f"version {item.version_id} is already enrolled in upgrade "
                    f"{item.existing_upgrade_request_id}"
                ),
            )
        parent_row = (
            connection.execute(
                _PARENT_MEASUREMENT_ROW, {"measurement_id": item.parent_measurement_id}
            )
            .mappings()
            .one()
        )
        parent = ManagedIngestMeasurementV4.model_validate(parent_row["v4_measurement"])
        if (parent.org_id, parent.project_id, parent.deployment_id) != (
            scope.org_id,
            scope.project_id,
            deployment_id,
        ):
            raise LayerUpgradeError(
                code="upgrade_scope_mismatch",
                message="parent measurement scope does not match deployment scope",
            )
        pdf_profile = None
        if parent.cost_class == "doc-scan":
            pdf_profile = scope.pdf_token_profile
            if (
                pdf_profile is None
                or parent.source_quantity is None
                or parent.max_tokens is None
                or parent.source_quantity > pdf_profile.max_pages
                or parent.canonical_source_bytes > pdf_profile.max_source_bytes
                or parent.max_tokens
                != parent.source_quantity * pdf_profile.max_tokens_per_page
            ):
                raise LayerUpgradeError(
                    code="incompatible_pdf_profile",
                    message=(
                        f"version {item.version_id} PDF operands do not match the "
                        "current runtime PDF profile"
                    ),
                )
        profile_id = v4_processing_profile_id(
            converter_version=parent.converter_version,
            layer_profile=f"{parent.cost_class}-standard-v1",
            pdf_token_profile=pdf_profile,
            provider_cost_tariffs=scope.provider_cost_tariffs,
            provider_dispatch_profile=scope.provider_dispatch_profile,
        )
        measurement_id = upgrade_measurement_id(
            upgrade_request_id=upgrade_request_id, version_id=item.version_id
        )
        receipt = ManagedLayerUpgradeMeasurementV1(
            measurement_id=measurement_id,
            upgrade_request_id=upgrade_request_id,
            parent_measurement_id=parent.measurement_id,
            parent_measurement_digest=item.parent_measurement_digest,
            parent_outcome_digest=item.parent_outcome_digest,
            ingest_attempt_id=f"layer-upgrade:{upgrade_request_id}:{item.version_id}",
            org_id=scope.org_id,
            project_id=scope.project_id,
            deployment_id=deployment_id,
            opaque_lineage_id=parent.opaque_lineage_id,
            opaque_source_version_id=parent.opaque_source_version_id,
            format_family=parent.format_family,
            cost_class=parent.cost_class,
            canonical_source_bytes=parent.canonical_source_bytes,
            classifier_version=parent.classifier_version,
            measurement_algorithm_version=parent.measurement_algorithm_version,
            processing_profile_id=profile_id,
            measured_at=now,
            converter_version=parent.converter_version,
            tokenizer_version=parent.tokenizer_version,
            normalizer_version=parent.normalizer_version,
            encoder_sha256=parent.encoder_sha256,
            measured_tokens=parent.measured_tokens,
            source_unit=parent.source_unit,
            source_quantity=parent.source_quantity,
            max_tokens=parent.max_tokens,
        )
        ensure_promotion_gaps_on(
            connection=connection,
            doc_id=item.doc_id,
            version_id=item.version_id,
            lane=ProcessingLane.BACKFILL,
        )
        result = connection.execute(
            _INSERT_UPGRADE_MEASUREMENT,
            {
                "measurement_id": measurement_id,
                "parent_measurement_id": parent.measurement_id,
                "upgrade_request_id": upgrade_request_id,
                "doc_id": item.doc_id,
                "version_id": item.version_id,
                "ingest_attempt_id": receipt.ingest_attempt_id,
                "org_id": scope.org_id,
                "project_id": scope.project_id,
                "opaque_lineage_id": parent.opaque_lineage_id,
                "opaque_source_version_id": parent.opaque_source_version_id,
                "format_family": parent.format_family,
                "cost_class": parent.cost_class,
                "native_quantity": item.native_quantity,
                "unit": EVIDENCE_UNIT[parent.cost_class],
                "canonical_source_bytes": parent.canonical_source_bytes,
                "classifier_version": parent.classifier_version,
                "measurement_algorithm_version": parent.measurement_algorithm_version,
                "processing_profile_id": profile_id,
                "measured_at": now,
                "convert_component_version": parent_row["convert_component_version"],
                "v4_measurement": receipt.model_dump_json(exclude_none=True),
                "v4_final_tokens": item.final_tokens,
                "v4_completed_pages": item.completed_pages,
                "provider_cost_tariffs": tariffs_json,
                "provider_dispatch_profile": scope.provider_dispatch_profile,
            },
        )
        if int(result.rowcount or 0) > 0:
            enrolled.append(measurement_id)
        else:
            already_enrolled.append(measurement_id)

    layers_enabled = False
    if enable_deployment_layers and not (
        configuration.claims_enabled and configuration.facts_enabled
    ):
        connection.execute(_ENABLE_FULL_LAYERS)
        layers_enabled = True

    return LayerUpgradeEnrollmentResult(
        upgrade_request_id=upgrade_request_id,
        enrolled_measurement_ids=tuple(enrolled),
        already_enrolled_measurement_ids=tuple(already_enrolled),
        skipped=report.skipped,
        layers_enabled=layers_enabled,
    )


def layer_upgrade_status(
    *, engine: Engine, upgrade_request_id: UUID
) -> LayerUpgradeStatusSummary:
    """Summarize waiting, running, succeeded, failed, and cancelled upgrade rows."""
    with engine.connect() as connection:
        row = (
            connection.execute(
                _UPGRADE_STATUS_SUMMARY, {"upgrade_request_id": upgrade_request_id}
            )
            .mappings()
            .one()
        )
    return LayerUpgradeStatusSummary(
        upgrade_request_id=upgrade_request_id,
        total=int(row["total"]),
        waiting_for_funds=int(row["waiting_for_funds"]),
        running=int(row["running"]),
        succeeded=int(row["succeeded"]),
        failed=int(row["failed"]),
        cancelled=int(row["cancelled"]),
    )


def _inspect_eligibility_on(
    *, connection: Connection, allow_explicit_sources: bool = False
) -> LayerUpgradeEligibilityReport:
    """Evaluate eligibility over live versions in deterministic lineage order."""
    from rememberstack.workers.e1 import E1_EMBED_VERSION

    rows = (
        connection.execute(
            _SELECT_ELIGIBILITY_CANDIDATES, {"embed_version": E1_EMBED_VERSION}
        )
        .mappings()
        .all()
    )
    archived = 0
    superseded_living = 0
    card_or_unmetered = 0
    sources_incomplete_or_failed = 0
    incompatible_representation = 0
    already_full = 0
    files_only = 0
    eligible: list[EligibleUpgradeVersion] = []

    max_entered_snapshot_no: dict[UUID, int] = {}
    min_inflight_snapshot_no: dict[UUID, int] = {}
    min_files_only_snapshot_no: dict[UUID, int] = {}
    for row in rows:
        if str(row["versioning_mode"]) == "living":
            continue
        doc_id = row["doc_id"]
        version_no = int(row["version_no"])
        if (
            row["archived_at"] is None
            and row["version_status"] not in {"failed", "deleted"}
            and row["version_processing"] == "files_only"
        ):
            prev_files_only = min_files_only_snapshot_no.get(doc_id)
            if prev_files_only is None or version_no < prev_files_only:
                min_files_only_snapshot_no[doc_id] = version_no
        parent_profile = (
            str(row["parent_processing_profile_id"])
            if row["parent_processing_profile_id"] is not None
            else ""
        )
        if row["version_status"] not in {"failed", "deleted"} and (
            row["claims_gap_entered_at"] is not None
            or row["upgrade_outcome"] == "succeeded"
            or (
                not row["has_claims_gap"]
                and row["embed_status"] == "succeeded"
                and row["parent_measurement_id"] is not None
                and not parent_profile.endswith("-sources-v1")
            )
        ):
            max_entered_snapshot_no[doc_id] = max(
                max_entered_snapshot_no.get(doc_id, -1), version_no
            )
        if (
            row["archived_at"] is None
            and row["version_status"] not in {"failed", "deleted"}
            and row["parent_measurement_id"] is not None
            and parent_profile.endswith("-sources-v1")
            and (row["has_claims_gap"] or row["version_processing"] == "sources")
            and row["claims_gap_entered_at"] is None
            and row["claims_gap_discharged_at"] is None
            and (
                row["parent_outcome"] != "succeeded"
                or row["parent_cost_closed_at"] is None
                or row["parent_final_tokens"] is None
            )
        ):
            prev_min = min_inflight_snapshot_no.get(doc_id)
            if prev_min is None or version_no < prev_min:
                min_inflight_snapshot_no[doc_id] = version_no

    for row in rows:
        if row["archived_at"] is not None:
            archived += 1
            continue
        mode = str(row["versioning_mode"])
        if mode == "living" and row["version_id"] != row["current_version_id"]:
            superseded_living += 1
            continue
        if row["version_processing"] == "files_only":
            files_only += 1
            continue
        if not allow_explicit_sources and row["version_processing"] == "sources":
            # D185: explicit per-file 'sources' versions must not be bulk-enrolled
            # by a whole-project D184 upgrade without explicit version_ids.
            continue
        if (
            row["parent_measurement_id"] is None
            or row["parent_v4_measurement"] is None
            or row["parent_provider_cost_tariffs"] is None
        ):
            card_or_unmetered += 1
            continue
        parent_profile = str(row["parent_processing_profile_id"])
        if not parent_profile.endswith("-sources-v1") or (
            row["upgrade_outcome"] == "succeeded"
        ):
            already_full += 1
            continue
        if (
            row["version_status"] in {"failed", "deleted"}
            or row["parent_outcome"] != "succeeded"
            or row["parent_v4_outcome"] is None
            or row["parent_cost_closed_at"] is None
            or row["parent_final_tokens"] is None
        ):
            sources_incomplete_or_failed += 1
            continue
        if row["embed_status"] != "succeeded":
            incompatible_representation += 1
            continue
        if row["claims_gap_discharged_at"] is not None:
            superseded_living += 1
            continue
        if row["claims_gap_entered_at"] is not None or (
            not row["has_claims_gap"] and row["version_processing"] != "sources"
        ):
            already_full += 1
            continue
        if mode != "living":
            version_no = int(row["version_no"])
            if version_no < max_entered_snapshot_no.get(row["doc_id"], -1):
                incompatible_representation += 1
                continue
            inflight_no = min_inflight_snapshot_no.get(row["doc_id"])
            if inflight_no is not None and version_no > inflight_no:
                sources_incomplete_or_failed += 1
                continue
            files_only_no = min_files_only_snapshot_no.get(row["doc_id"])
            if files_only_no is not None and version_no > files_only_no:
                sources_incomplete_or_failed += 1
                continue

        parent = ManagedIngestMeasurementV4.model_validate(row["parent_v4_measurement"])
        parent_outcome = ManagedDocumentVersionOutcomeV4.model_validate(
            row["parent_v4_outcome"]
        )
        eligible.append(
            EligibleUpgradeVersion(
                version_id=row["version_id"],
                doc_id=row["doc_id"],
                version_no=int(row["version_no"]),
                versioning_mode="living" if mode == "living" else "snapshot",
                parent_measurement_id=parent.measurement_id,
                parent_measurement_digest=v4_receipt_digest(receipt=parent),
                parent_outcome_digest=v4_receipt_digest(receipt=parent_outcome),
                opaque_lineage_id=parent.opaque_lineage_id,
                opaque_source_version_id=parent.opaque_source_version_id,
                format_family=parent.format_family,
                cost_class=parent.cost_class,
                canonical_source_bytes=parent.canonical_source_bytes,
                native_quantity=int(row["parent_native_quantity"]),
                measured_tokens=parent.measured_tokens,
                source_unit=parent.source_unit,
                source_quantity=parent.source_quantity,
                max_tokens=parent.max_tokens,
                final_tokens=int(row["parent_final_tokens"]),
                completed_pages=(
                    int(row["parent_completed_pages"])
                    if row["parent_completed_pages"] is not None
                    else None
                ),
                converter_version=parent.converter_version,
                existing_upgrade_request_id=row["upgrade_request_id"],
                existing_measurement_id=row["upgrade_measurement_id"],
                existing_delivery_state=row["upgrade_delivery_state"],
            )
        )

    return LayerUpgradeEligibilityReport(
        eligible=tuple(eligible),
        skipped=LayerUpgradeSkippedCounts(
            archived=archived,
            superseded_living=superseded_living,
            card_or_unmetered=card_or_unmetered,
            sources_incomplete_or_failed=sources_incomplete_or_failed,
            incompatible_representation=incompatible_representation,
            already_full=already_full,
            files_only=files_only,
        ),
    )


_SELECT_ELIGIBILITY_CANDIDATES = text(
    """
    SELECT v.version_id, v.doc_id, v.version_no, v.status::text AS version_status,
           v.processing AS version_processing,
           d.versioning_mode::text AS versioning_mode,
           d.current_version_id, d.archived_at,
           m.measurement_id AS parent_measurement_id,
           m.processing_profile_id AS parent_processing_profile_id,
           m.native_quantity AS parent_native_quantity,
           m.v4_measurement AS parent_v4_measurement,
           m.provider_cost_tariffs AS parent_provider_cost_tariffs,
           m.provider_cost_closed_at AS parent_cost_closed_at,
           m.v4_final_tokens AS parent_final_tokens,
           m.v4_completed_pages AS parent_completed_pages,
           o.outcome AS parent_outcome,
           o.v4_outcome AS parent_v4_outcome,
           u.measurement_id AS upgrade_measurement_id,
           u.upgrade_request_id AS upgrade_request_id,
           u.delivery_state AS upgrade_delivery_state,
           uo.outcome AS upgrade_outcome,
           g.version_id IS NOT NULL AS has_claims_gap,
           g.entered_at AS claims_gap_entered_at,
           g.discharged_at AS claims_gap_discharged_at,
           (SELECT p.status::text FROM processing_state p
            WHERE p.target_kind = 'document_version' AND p.target_id = v.version_id
              AND p.stage = 'embed_chunk' AND p.component_version = :embed_version)
             AS embed_status
    FROM document_versions v
    JOIN documents d ON d.doc_id = v.doc_id
    LEFT JOIN managed_ingest_measurements m
      ON m.version_id = v.version_id AND m.measurement_scope = 'ingest'
    LEFT JOIN managed_ingest_outcomes o ON o.measurement_id = m.measurement_id
    LEFT JOIN managed_ingest_measurements u
      ON u.upgrade_version_id = v.version_id AND u.measurement_scope = 'layer_upgrade'
    LEFT JOIN managed_ingest_outcomes uo ON uo.measurement_id = u.measurement_id
    LEFT JOIN processing_layer_gaps g
      ON g.version_id = v.version_id AND g.layer = 'claims'
    WHERE v.deleted_at IS NULL AND d.deleted_at IS NULL
    ORDER BY d.doc_id, v.version_no
    """
)

_EXISTING_REQUEST_MEASUREMENTS = text(
    """
    SELECT upgrade_version_id AS version_id, measurement_id
    FROM managed_ingest_measurements
    WHERE upgrade_request_id = :upgrade_request_id
      AND measurement_scope = 'layer_upgrade'
    """
)

_PARENT_MEASUREMENT_ROW = text(
    """
    SELECT v4_measurement, convert_component_version
    FROM managed_ingest_measurements
    WHERE measurement_id = :measurement_id
      AND measurement_scope = 'ingest'
    """
)

_INSERT_UPGRADE_MEASUREMENT = text(
    """
    INSERT INTO managed_ingest_measurements (
      measurement_id, measurement_scope, parent_measurement_id, upgrade_request_id,
      doc_id, version_id, upgrade_version_id, ingest_attempt_id,
      org_id, project_id, opaque_lineage_id, opaque_source_version_id,
      format_family, cost_class, native_quantity, unit, canonical_source_bytes,
      classifier_version, measurement_algorithm_version, processing_profile_id,
      measured_at, convert_component_version, lane, v4_measurement,
      v4_final_tokens, v4_completed_pages, provider_cost_tariffs,
      provider_dispatch_profile
    ) VALUES (
      :measurement_id, 'layer_upgrade', :parent_measurement_id, :upgrade_request_id,
      :doc_id, NULL, :version_id, :ingest_attempt_id,
      :org_id, :project_id, :opaque_lineage_id, :opaque_source_version_id,
      :format_family, :cost_class, :native_quantity, :unit,
      :canonical_source_bytes, :classifier_version,
      :measurement_algorithm_version, :processing_profile_id, :measured_at,
      :convert_component_version, CAST('backfill' AS processing_lane),
      CAST(:v4_measurement AS jsonb), :v4_final_tokens, :v4_completed_pages,
      CAST(:provider_cost_tariffs AS jsonb), :provider_dispatch_profile
    )
    ON CONFLICT (upgrade_version_id) WHERE upgrade_version_id IS NOT NULL DO NOTHING
    """
)

_ENABLE_FULL_LAYERS = text(
    """
    INSERT INTO deployment_processing_layers (
      claims_enabled, facts_enabled, changed_at
    ) VALUES (true, true, now())
    ON CONFLICT (singleton) DO UPDATE SET
      claims_enabled = true,
      facts_enabled = true,
      changed_at = now()
    """
)

_UPGRADE_STATUS_SUMMARY = text(
    """
    SELECT count(*) AS total,
           count(*) FILTER (
             WHERE m.delivery_state IN ('pending', 'parked') AND o.measurement_id IS NULL
           ) AS waiting_for_funds,
           count(*) FILTER (
             WHERE m.delivery_state = 'accepted' AND o.measurement_id IS NULL
           ) AS running,
           count(*) FILTER (WHERE o.outcome = 'succeeded') AS succeeded,
           count(*) FILTER (
             WHERE (o.outcome = 'failed' AND m.delivery_state <> 'cancelled')
                OR m.delivery_state = 'quarantined'
           ) AS failed,
           count(*) FILTER (WHERE m.delivery_state = 'cancelled') AS cancelled
    FROM managed_ingest_measurements m
    LEFT JOIN managed_ingest_outcomes o USING (measurement_id)
    WHERE m.upgrade_request_id = :upgrade_request_id
      AND m.measurement_scope = 'layer_upgrade'
    """
)
