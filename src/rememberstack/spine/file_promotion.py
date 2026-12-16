"""D185 explicit per-version file processing promotion.

Internal Python entry points for previewing and executing one-way promotions
of explicitly named versions:

- ``files_only -> sources`` or ``files_only -> full``: reuses the ordinary E0
  ``convert`` ingest pipeline (and its normal managed v4 ``ingest_measurement.v4``
  custody when metered), keeping ``documents.current_version_id`` intact so the
  mounted original remains readable during conversion or on failure.
- ``sources -> full``: preserves paid conversion, chunking, and chunk-embedding
  work (Rule 4). Managed deployments delegate to D184
  :func:`enroll_managed_layer_upgrade_on` with ``enable_deployment_layers=False``
  (never flipping deployment-wide ceilings); unmetered self-hosted deployments
  update ``document_versions.processing`` and advance the ``claims`` layer gap.

No public HTTP route exposes these operations directly, preventing unmanaged
paid upgrades.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from typing import Literal
from uuid import UUID

from sqlalchemy import bindparam
from sqlalchemy import text
from sqlalchemy import Uuid
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping

from rememberstack.core.format_registry import exceeds_reading_limit
from rememberstack.model import EnqueueWork
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingLane
from rememberstack.model import ProcessingTarget
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.metering import ManagedMeterScope
from rememberstack.spine.layer_upgrade import _inspect_eligibility_on
from rememberstack.spine.layer_upgrade import EligibleUpgradeVersion
from rememberstack.spine.layer_upgrade import enroll_managed_layer_upgrade_on
from rememberstack.spine.layer_upgrade import LayerUpgradeError
from rememberstack.spine.managed_metering import managed_opaque_identities
from rememberstack.spine.processing_layers import advance_on
from rememberstack.spine.processing_layers import ensure_promotion_gaps_on
from rememberstack.spine.processing_layers import layer_configuration_on
from rememberstack.spine.processing_layers import take_layer_fence_on
from rememberstack.spine.work_ledger import enqueue_on

PromotionTarget = Literal["sources", "full"]


class FilePromotionError(ValueError):
    """A requested per-version promotion cannot proceed."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        version_id: UUID | None = None,
        required_predecessor_version_ids: tuple[UUID, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.version_id = version_id
        self.required_predecessor_version_ids = required_predecessor_version_ids


@dataclass(frozen=True, slots=True)
class FilePromotionCandidate:
    """One version verified eligible for explicit promotion."""

    version_id: UUID
    doc_id: UUID
    version_no: int
    versioning_mode: Literal["snapshot", "living"]
    from_level: Literal["files_only", "sources"]
    target_level: PromotionTarget
    route: Literal["ingest", "layer_upgrade"]
    content_hash: str
    mime: str
    canonical_source_bytes: int
    opaque_lineage_id: str | None = None
    opaque_source_version_id: str | None = None
    upgrade_candidate: EligibleUpgradeVersion | None = None


@dataclass(frozen=True, slots=True)
class IneligiblePromotionVersion:
    """One requested version that cannot be promoted, with an explicit reason."""

    version_id: UUID
    doc_id: UUID | None
    reason: str
    required_predecessor_version_ids: tuple[UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class FilePromotionSkippedCounts:
    """Summary counts of skipped/ineligible requested versions."""

    already_at_or_above_target: int = 0


@dataclass(frozen=True, slots=True)
class FilePromotionPreview:
    """Read-only eligibility preview for explicitly requested versions."""

    target_level: PromotionTarget
    eligible: tuple[FilePromotionCandidate, ...]
    ineligible: tuple[IneligiblePromotionVersion, ...]
    skipped_counts: FilePromotionSkippedCounts


@dataclass(frozen=True, slots=True)
class FilePromotionResult:
    """Atomic enrollment result for one explicit promotion request."""

    promotion_request_id: UUID
    target_level: PromotionTarget
    enrolled_version_ids: tuple[UUID, ...]
    already_enrolled_version_ids: tuple[UUID, ...]
    enrolled_upgrade_measurement_ids: tuple[UUID, ...] = ()
    already_enrolled_upgrade_measurement_ids: tuple[UUID, ...] = ()


def inspect_file_promotion(
    *,
    engine: Engine,
    deployment_id: UUID,
    version_ids: tuple[UUID, ...],
    target: PromotionTarget,
    meter_scope: ManagedMeterScope | None = None,
    routable_mimes: Collection[str] | None = None,
) -> FilePromotionPreview:
    """Inspect promotion eligibility for an explicit non-empty list of versions."""
    ordered_ids = tuple(dict.fromkeys(version_ids))
    if not ordered_ids:
        raise FilePromotionError(
            code="empty_version_ids",
            message="file promotion requires at least one explicit version_id",
        )
    with engine.connect() as connection:
        return _inspect_promotion_on(
            connection=connection,
            deployment_id=deployment_id,
            version_ids=ordered_ids,
            target=target,
            meter_scope=meter_scope,
            routable_mimes=routable_mimes,
        )


def promote_versions(
    *,
    engine: Engine,
    deployment_id: UUID,
    version_ids: tuple[UUID, ...],
    target: PromotionTarget,
    promotion_request_id: UUID,
    meter_scope: ManagedMeterScope | None = None,
    routable_mimes: Collection[str] | None = None,
    lane: ProcessingLane = ProcessingLane.BACKFILL,
    measured_at: datetime | None = None,
    expected_versions: Mapping[UUID, tuple[str, str, UUID | None]] | None = None,
) -> FilePromotionResult:
    """Atomically enroll explicitly requested versions for one-way promotion.

    Runs under the exclusive D143 layer fence and sorted D135 lineage locks.
    Never mutates ``deployment_processing_layers``. Idempotent when retried
    with the same ``promotion_request_id`` and ``version_ids``.

    When ``expected_versions`` is provided, each eligible version is verified
    under the lock against ``(from_level, content_hash, parent_measurement_id)``
    to fail closed with ``stale_promotion_preview`` if state changed since preview.
    """
    from rememberstack.workers.e0 import E0_CONVERT_VERSION

    ordered_ids = tuple(dict.fromkeys(version_ids))
    if not ordered_ids:
        raise FilePromotionError(
            code="empty_version_ids",
            message="file promotion requires at least one explicit version_id",
        )
    now = measured_at or datetime.now(timezone.utc)
    with engine.begin() as connection:
        take_layer_fence_on(connection=connection, exclusive=True)
        doc_ids = tuple(
            connection.execute(
                _LOCK_LINEAGES_FOR_VERSIONS, {"version_ids": list(ordered_ids)}
            ).scalars()
        )
        _ = doc_ids  # rows are now locked FOR UPDATE in sorted doc_id order

        preview = _inspect_promotion_on(
            connection=connection,
            deployment_id=deployment_id,
            version_ids=ordered_ids,
            target=target,
            meter_scope=meter_scope,
            routable_mimes=routable_mimes,
            promotion_request_id=promotion_request_id,
        )
        already_enrolled_ids: list[UUID] = []
        hard_ineligible: list[IneligiblePromotionVersion] = []
        for item in preview.ineligible:
            if item.reason == "already_enrolled":
                already_enrolled_ids.append(item.version_id)
            else:
                hard_ineligible.append(item)
        if hard_ineligible:
            first = hard_ineligible[0]
            raise FilePromotionError(
                code=first.reason,
                message=(
                    f"version {first.version_id} cannot promote to {target}: {first.reason}"
                ),
                version_id=first.version_id,
                required_predecessor_version_ids=first.required_predecessor_version_ids,
            )

        if expected_versions is not None:
            for item in preview.eligible:
                expected = expected_versions.get(item.version_id)
                actual = (
                    item.from_level,
                    item.content_hash,
                    item.upgrade_candidate.parent_measurement_id
                    if item.upgrade_candidate is not None
                    else None,
                )
                if expected is None or actual != expected:
                    raise FilePromotionError(
                        code="stale_promotion_preview",
                        message=(
                            f"version {item.version_id} changed since promotion preview"
                        ),
                        version_id=item.version_id,
                    )

        enrolled_ids: list[UUID] = []
        enrolled_upgrade_mids: list[UUID] = []
        already_upgrade_mids: list[UUID] = []

        ingest_items = sorted(
            (item for item in preview.eligible if item.route == "ingest"),
            key=lambda item: (str(item.doc_id), item.version_no),
        )
        upgrade_items = sorted(
            (item for item in preview.eligible if item.route == "layer_upgrade"),
            key=lambda item: (str(item.doc_id), item.version_no),
        )

        for item in ingest_items:
            updated = connection.execute(
                _PROMOTE_FILES_ONLY_VERSION,
                {"version_id": item.version_id, "target": target},
            )
            if int(updated.rowcount or 0) != 1:
                raise FilePromotionError(
                    code="version_state_changed",
                    message=(
                        f"version {item.version_id} is no longer an unconverted"
                        " files_only version"
                    ),
                    version_id=item.version_id,
                )
            enqueue_on(
                connection=connection,
                work=EnqueueWork(
                    target_kind=ProcessingTarget.DOCUMENT_VERSION,
                    target_id=item.version_id,
                    stage=PipelineStage.CONVERT,
                    component_version=E0_CONVERT_VERSION,
                    content_hash=item.content_hash,
                    lane=lane,
                    payload={
                        "version_id": str(item.version_id),
                        "promotion_request_id": str(promotion_request_id),
                    },
                ),
            )
            enrolled_ids.append(item.version_id)

        if upgrade_items:
            if meter_scope is not None:
                try:
                    upgrade_result = enroll_managed_layer_upgrade_on(
                        connection=connection,
                        deployment_id=deployment_id,
                        scope=meter_scope,
                        upgrade_request_id=promotion_request_id,
                        version_ids=tuple(item.version_id for item in upgrade_items),
                        measured_at=now,
                        enable_deployment_layers=False,
                    )
                except LayerUpgradeError as error:
                    raise FilePromotionError(
                        code=error.code, message=str(error)
                    ) from error
                enrolled_upgrade_mids.extend(upgrade_result.enrolled_measurement_ids)
                already_upgrade_mids.extend(
                    upgrade_result.already_enrolled_measurement_ids
                )
                enrolled_ids.extend(item.version_id for item in upgrade_items)
            else:
                for item in upgrade_items:
                    connection.execute(
                        _PROMOTE_SELFHOST_SOURCES_VERSION,
                        {"version_id": item.version_id},
                    )
                    ensure_promotion_gaps_on(
                        connection=connection,
                        doc_id=item.doc_id,
                        version_id=item.version_id,
                        lane=lane,
                    )
                    advance_on(
                        connection=connection,
                        doc_id=item.doc_id,
                        layer=ProcessingLayer.CLAIMS,
                    )
                    enrolled_ids.append(item.version_id)

        # Include any already-enrolled managed upgrade measurements from this request.
        if meter_scope is not None and already_enrolled_ids:
            existing_mids = tuple(
                connection.execute(
                    _EXISTING_UPGRADE_MEASUREMENTS_FOR_VERSIONS,
                    {
                        "upgrade_request_id": promotion_request_id,
                        "version_ids": already_enrolled_ids,
                    },
                ).scalars()
            )
            for mid in existing_mids:
                if mid not in already_upgrade_mids:
                    already_upgrade_mids.append(mid)

        return FilePromotionResult(
            promotion_request_id=promotion_request_id,
            target_level=target,
            enrolled_version_ids=tuple(enrolled_ids),
            already_enrolled_version_ids=tuple(already_enrolled_ids),
            enrolled_upgrade_measurement_ids=tuple(enrolled_upgrade_mids),
            already_enrolled_upgrade_measurement_ids=tuple(already_upgrade_mids),
        )


def _inspect_promotion_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_ids: tuple[UUID, ...],
    target: PromotionTarget,
    meter_scope: ManagedMeterScope | None,
    routable_mimes: Collection[str] | None,
    promotion_request_id: UUID | None = None,
) -> FilePromotionPreview:
    from rememberstack.workers.e1 import E1_EMBED_VERSION

    configuration = layer_configuration_on(connection=connection)
    rows_by_id: dict[UUID, RowMapping] = {
        row["version_id"]: row
        for row in connection.execute(
            _SELECT_REQUESTED_VERSIONS,
            {"version_ids": list(version_ids), "embed_version": E1_EMBED_VERSION},
        ).mappings()
    }
    doc_ids = sorted({row["doc_id"] for row in rows_by_id.values()}, key=str)
    siblings_by_doc: dict[UUID, list[RowMapping]] = {}
    if doc_ids:
        for sib in connection.execute(
            _SELECT_LINEAGE_SIBLINGS,
            {"doc_ids": doc_ids, "embed_version": E1_EMBED_VERSION},
        ).mappings():
            siblings_by_doc.setdefault(sib["doc_id"], []).append(sib)

    upgrade_report = (
        _inspect_eligibility_on(connection=connection, allow_explicit_sources=True)
        if target == "full"
        else None
    )
    upgrade_by_id: dict[UUID, EligibleUpgradeVersion] = (
        {item.version_id: item for item in upgrade_report.eligible}
        if upgrade_report is not None
        else {}
    )
    requested_set = set(version_ids)
    routable_set = None if routable_mimes is None else frozenset(routable_mimes)

    eligible: list[FilePromotionCandidate] = []
    ineligible: list[IneligiblePromotionVersion] = []
    already_at_or_above = 0

    for version_id in version_ids:
        row = rows_by_id.get(version_id)
        if (
            row is None
            or row["deleted_at"] is not None
            or row["doc_deleted_at"] is not None
        ):
            ineligible.append(
                IneligiblePromotionVersion(
                    version_id=version_id, doc_id=None, reason="not_found"
                )
            )
            continue
        doc_id: UUID = row["doc_id"]
        if row["archived_at"] is not None:
            ineligible.append(
                IneligiblePromotionVersion(
                    version_id=version_id, doc_id=doc_id, reason="archived"
                )
            )
            continue
        mode: Literal["snapshot", "living"] = (
            "living" if str(row["versioning_mode"]) == "living" else "snapshot"
        )
        if mode == "living" and version_id != row["current_version_id"]:
            ineligible.append(
                IneligiblePromotionVersion(
                    version_id=version_id, doc_id=doc_id, reason="superseded_living"
                )
            )
            continue
        if target == "full" and not configuration.allows_processing(processing="full"):
            ineligible.append(
                IneligiblePromotionVersion(
                    version_id=version_id,
                    doc_id=doc_id,
                    reason="deployment_layer_ceiling",
                )
            )
            continue

        current_level = _effective_version_level(row=row)
        # Idempotent replay detection for promote_versions (bound strictly to
        # the caller's promotion_request_id so another request cannot bypass
        # expected_versions stale-preview checks):
        if promotion_request_id is not None:
            if (
                current_level == target
                and row["convert_promotion_request_id"] == str(promotion_request_id)
            ) or (
                target == "full"
                and row["upgrade_request_id"] == promotion_request_id
                and row["upgrade_delivery_state"] in {"pending", "parked", "accepted"}
            ):
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id, doc_id=doc_id, reason="already_enrolled"
                    )
                )
                continue

        if current_level == "full" or (
            current_level == "sources" and target == "sources"
        ):
            already_at_or_above += 1
            ineligible.append(
                IneligiblePromotionVersion(
                    version_id=version_id,
                    doc_id=doc_id,
                    reason="already_at_or_above_target",
                )
            )
            continue

        mime = str(row["mime"])
        byte_size = int(row["byte_size"])
        version_no = int(row["version_no"])
        siblings = siblings_by_doc.get(doc_id, [])

        if current_level == "files_only":
            if row["current_representation_id"] is not None:
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id,
                        doc_id=doc_id,
                        reason="incompatible_representation",
                    )
                )
                continue
            if (
                routable_set is not None
                and mime not in routable_set
                and not exceeds_reading_limit(mime=mime, byte_size=byte_size)
            ):
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id, doc_id=doc_id, reason="unroutable_mime"
                    )
                )
                continue
            if mode == "snapshot" and target == "full":
                later_entered = any(
                    int(s["version_no"]) > version_no and _entered_claims(s)
                    for s in siblings
                )
                if later_entered:
                    ineligible.append(
                        IneligiblePromotionVersion(
                            version_id=version_id,
                            doc_id=doc_id,
                            reason="later_snapshot_already_in_claims",
                        )
                    )
                    continue
                missing_predecessors = tuple(
                    s["version_id"]
                    for s in siblings
                    if int(s["version_no"]) < version_no
                    and not _settled_for_full(s)
                    and s["version_id"] not in requested_set
                )
                if missing_predecessors:
                    ineligible.append(
                        IneligiblePromotionVersion(
                            version_id=version_id,
                            doc_id=doc_id,
                            reason="snapshot_predecessor_required",
                            required_predecessor_version_ids=missing_predecessors,
                        )
                    )
                    continue
            opaque_lineage_id: str | None = None
            opaque_source_version_id: str | None = None
            if meter_scope is not None:
                opaque_lineage_id, opaque_source_version_id = managed_opaque_identities(
                    identity_key=meter_scope.identity_key,
                    deployment_id=deployment_id,
                    doc_id=doc_id,
                    version_id=version_id,
                )
            eligible.append(
                FilePromotionCandidate(
                    version_id=version_id,
                    doc_id=doc_id,
                    version_no=version_no,
                    versioning_mode=mode,
                    from_level="files_only",
                    target_level=target,
                    route="ingest",
                    content_hash=str(row["content_hash"]),
                    mime=mime,
                    canonical_source_bytes=byte_size,
                    opaque_lineage_id=opaque_lineage_id,
                    opaque_source_version_id=opaque_source_version_id,
                )
            )
            continue

        # Remaining path promotes a sources version to full memory.
        has_managed_ingest = row["parent_measurement_id"] is not None
        if has_managed_ingest and meter_scope is None:
            ineligible.append(
                IneligiblePromotionVersion(
                    version_id=version_id,
                    doc_id=doc_id,
                    reason="managed_meter_scope_required",
                )
            )
            continue
        if mode == "snapshot":
            later_entered = any(
                int(s["version_no"]) > version_no and _entered_claims(s)
                for s in siblings
            )
            if later_entered:
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id,
                        doc_id=doc_id,
                        reason="later_snapshot_already_in_claims",
                    )
                )
                continue
            earlier_files_only = tuple(
                s["version_id"]
                for s in siblings
                if int(s["version_no"]) < version_no and s["processing"] == "files_only"
            )
            if earlier_files_only:
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id,
                        doc_id=doc_id,
                        reason="snapshot_predecessor_required",
                        required_predecessor_version_ids=earlier_files_only,
                    )
                )
                continue
            missing_sources = tuple(
                s["version_id"]
                for s in siblings
                if int(s["version_no"]) < version_no
                and not _settled_for_full(s)
                and s["version_id"] not in requested_set
            )
            if missing_sources:
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id,
                        doc_id=doc_id,
                        reason="snapshot_predecessor_required",
                        required_predecessor_version_ids=missing_sources,
                    )
                )
                continue

        if meter_scope is not None:
            if (
                row["upgrade_request_id"] is not None
                and row["upgrade_request_id"] != promotion_request_id
                and row["upgrade_delivery_state"] in {"pending", "parked", "accepted"}
            ):
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id,
                        doc_id=doc_id,
                        reason="upgrade_already_in_progress",
                    )
                )
                continue
            candidate = upgrade_by_id.get(version_id)
            if candidate is None:
                reason = _managed_sources_ineligible_reason(row=row)
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id, doc_id=doc_id, reason=reason
                    )
                )
                continue
            eligible.append(
                FilePromotionCandidate(
                    version_id=version_id,
                    doc_id=doc_id,
                    version_no=version_no,
                    versioning_mode=mode,
                    from_level="sources",
                    target_level="full",
                    route="layer_upgrade",
                    content_hash=str(row["content_hash"]),
                    mime=mime,
                    canonical_source_bytes=candidate.canonical_source_bytes,
                    opaque_lineage_id=candidate.opaque_lineage_id,
                    opaque_source_version_id=candidate.opaque_source_version_id,
                    upgrade_candidate=candidate,
                )
            )
        else:
            if (
                row["version_status"] in {"failed", "deleted"}
                or row["embed_status"] != "succeeded"
            ):
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id,
                        doc_id=doc_id,
                        reason="sources_incomplete_or_failed",
                    )
                )
                continue
            if not row["has_claims_gap"] or row["claims_gap_entered_at"] is not None:
                already_at_or_above += 1
                ineligible.append(
                    IneligiblePromotionVersion(
                        version_id=version_id,
                        doc_id=doc_id,
                        reason="already_at_or_above_target",
                    )
                )
                continue
            eligible.append(
                FilePromotionCandidate(
                    version_id=version_id,
                    doc_id=doc_id,
                    version_no=version_no,
                    versioning_mode=mode,
                    from_level="sources",
                    target_level="full",
                    route="layer_upgrade",
                    content_hash=str(row["content_hash"]),
                    mime=mime,
                    canonical_source_bytes=byte_size,
                )
            )

    return FilePromotionPreview(
        target_level=target,
        eligible=tuple(eligible),
        ineligible=tuple(ineligible),
        skipped_counts=FilePromotionSkippedCounts(
            already_at_or_above_target=already_at_or_above
        ),
    )


def _effective_version_level(
    *, row: RowMapping
) -> Literal["files_only", "sources", "full"]:
    stored = row["processing"]
    if stored == "files_only":
        return "files_only"
    if stored == "full" or row["upgrade_outcome"] == "succeeded":
        return "full"
    if stored == "sources":
        return "sources"
    parent_profile = row["parent_processing_profile_id"]
    if parent_profile is not None:
        return "sources" if str(parent_profile).endswith("-sources-v1") else "full"
    if row["has_claims_gap"] and row["claims_gap_entered_at"] is None:
        return "sources"
    return "full"


def _entered_claims(row: RowMapping) -> bool:
    if row["version_status"] in {"failed", "deleted"}:
        return False
    if row["processing"] == "files_only":
        return False
    if (
        row["claims_gap_entered_at"] is not None
        or row["upgrade_outcome"] == "succeeded"
    ):
        return True
    parent_profile = str(row["parent_processing_profile_id"] or "")
    return (
        not row["has_claims_gap"]
        and row["embed_status"] == "succeeded"
        and row["processing"] != "sources"
        and not parent_profile.endswith("-sources-v1")
    )


def _settled_for_full(row: RowMapping) -> bool:
    if row["processing"] == "files_only":
        return False
    if row["claims_gap_discharged_at"] is not None:
        return True
    if row["upgrade_outcome"] == "succeeded":
        return True
    if row["upgrade_delivery_state"] in {"pending", "parked", "accepted"}:
        return True
    return _entered_claims(row)


def _managed_sources_ineligible_reason(*, row: RowMapping) -> str:
    if (
        row["parent_measurement_id"] is None
        or row["parent_v4_measurement"] is None
        or row["parent_provider_cost_tariffs"] is None
    ):
        return "card_or_unmetered"
    if (
        row["version_status"] in {"failed", "deleted"}
        or row["parent_outcome"] != "succeeded"
        or row["parent_cost_closed_at"] is None
        or row["parent_final_tokens"] is None
    ):
        return "sources_incomplete_or_failed"
    if row["embed_status"] != "succeeded":
        return "incompatible_representation"
    return "ineligible_upgrade_version"


_LOCK_LINEAGES_FOR_VERSIONS = text(
    """
    SELECT d.doc_id
    FROM documents d
    WHERE d.doc_id IN (
      SELECT DISTINCT v.doc_id FROM document_versions v
      WHERE v.version_id IN :version_ids
    )
    ORDER BY d.doc_id
    FOR UPDATE
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

_SELECT_REQUESTED_VERSIONS = text(
    """
    SELECT v.version_id, v.doc_id, v.version_no, v.content_hash,
           v.status::text AS version_status, v.processing, v.deleted_at,
           v.current_representation_id,
           d.deleted_at AS doc_deleted_at, d.archived_at,
           d.versioning_mode::text AS versioning_mode, d.current_version_id,
           c.mime, c.byte_size,
           m.measurement_id AS parent_measurement_id,
           m.processing_profile_id AS parent_processing_profile_id,
           m.v4_measurement AS parent_v4_measurement,
           m.provider_cost_tariffs AS parent_provider_cost_tariffs,
           m.provider_cost_closed_at AS parent_cost_closed_at,
           m.v4_final_tokens AS parent_final_tokens,
           o.outcome AS parent_outcome,
           u.upgrade_request_id AS upgrade_request_id,
           u.delivery_state AS upgrade_delivery_state,
           uo.outcome AS upgrade_outcome,
           g.version_id IS NOT NULL AS has_claims_gap,
           g.entered_at AS claims_gap_entered_at,
           g.discharged_at AS claims_gap_discharged_at,
           (SELECT p.status::text FROM processing_state p
            WHERE p.target_kind = 'document_version' AND p.target_id = v.version_id
              AND p.stage = 'embed_chunk' AND p.component_version = :embed_version)
             AS embed_status,
           (SELECT p.payload->>'promotion_request_id' FROM processing_state p
            WHERE p.target_kind = 'document_version' AND p.target_id = v.version_id
              AND p.stage = 'convert'
            ORDER BY p.enqueued_at DESC LIMIT 1)
             AS convert_promotion_request_id
    FROM document_versions v
    JOIN documents d ON d.doc_id = v.doc_id
    JOIN content_objects c ON c.content_hash = v.content_hash
    LEFT JOIN managed_ingest_measurements m
      ON m.version_id = v.version_id AND m.measurement_scope = 'ingest'
    LEFT JOIN managed_ingest_outcomes o ON o.measurement_id = m.measurement_id
    LEFT JOIN managed_ingest_measurements u
      ON u.upgrade_version_id = v.version_id AND u.measurement_scope = 'layer_upgrade'
    LEFT JOIN managed_ingest_outcomes uo ON uo.measurement_id = u.measurement_id
    LEFT JOIN processing_layer_gaps g
      ON g.version_id = v.version_id AND g.layer = 'claims'
    WHERE v.version_id IN :version_ids
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))

_SELECT_LINEAGE_SIBLINGS = text(
    """
    SELECT v.version_id, v.doc_id, v.version_no,
           v.status::text AS version_status, v.processing,
           m.processing_profile_id AS parent_processing_profile_id,
           u.delivery_state AS upgrade_delivery_state,
           uo.outcome AS upgrade_outcome,
           g.version_id IS NOT NULL AS has_claims_gap,
           g.entered_at AS claims_gap_entered_at,
           g.discharged_at AS claims_gap_discharged_at,
           (SELECT p.status::text FROM processing_state p
            WHERE p.target_kind = 'document_version' AND p.target_id = v.version_id
              AND p.stage = 'embed_chunk' AND p.component_version = :embed_version)
             AS embed_status,
           (SELECT p.payload->>'promotion_request_id' FROM processing_state p
            WHERE p.target_kind = 'document_version' AND p.target_id = v.version_id
              AND p.stage = 'convert'
            ORDER BY p.enqueued_at DESC LIMIT 1)
             AS convert_promotion_request_id
    FROM document_versions v
    LEFT JOIN managed_ingest_measurements m
      ON m.version_id = v.version_id AND m.measurement_scope = 'ingest'
    LEFT JOIN managed_ingest_measurements u
      ON u.upgrade_version_id = v.version_id AND u.measurement_scope = 'layer_upgrade'
    LEFT JOIN managed_ingest_outcomes uo ON uo.measurement_id = u.measurement_id
    LEFT JOIN processing_layer_gaps g
      ON g.version_id = v.version_id AND g.layer = 'claims'
    WHERE v.doc_id IN :doc_ids
      AND v.deleted_at IS NULL
    ORDER BY v.doc_id, v.version_no
    """
).bindparams(bindparam("doc_ids", expanding=True, type_=Uuid()))

_PROMOTE_FILES_ONLY_VERSION = text(
    """
    UPDATE document_versions
    SET processing = :target,
        status = 'converting',
        error = NULL
    WHERE version_id = :version_id
      AND processing = 'files_only'
      AND current_representation_id IS NULL
      AND deleted_at IS NULL
    """
)

_PROMOTE_SELFHOST_SOURCES_VERSION = text(
    """
    UPDATE document_versions
    SET processing = 'full'
    WHERE version_id = :version_id
      AND processing = 'sources'
      AND deleted_at IS NULL
    """
)

_EXISTING_UPGRADE_MEASUREMENTS_FOR_VERSIONS = text(
    """
    SELECT measurement_id
    FROM managed_ingest_measurements
    WHERE upgrade_request_id = :upgrade_request_id
      AND measurement_scope = 'layer_upgrade'
      AND upgrade_version_id IN :version_ids
    """
).bindparams(bindparam("version_ids", expanding=True, type_=Uuid()))
