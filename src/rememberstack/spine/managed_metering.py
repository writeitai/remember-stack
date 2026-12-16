"""Durable managed-meter receipt outbox and admission-controlled processing.

The convert stage measures each new source version of a metered deployment
(:mod:`rememberstack.core.metering`), records the measurement here and parks
its convert work. The drain delivers the measurement; the control plane's
approval releases the parked work, and a terminal outcome is replayed until
acknowledged.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import hashlib
import hmac
import json
import logging
from typing import Any
from typing import Literal
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import PipelineStage
from rememberstack.model import ReadinessRequirements
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.metering import EVIDENCE_UNIT
from rememberstack.model.metering import ManagedConversionEvidence
from rememberstack.model.metering import ManagedDispatchAuthorization
from rememberstack.model.metering import ManagedDocumentVersionOutcome
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurement
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ManagedLayerUpgradeMeasurementV1
from rememberstack.model.metering import ManagedMeasurementDraft
from rememberstack.model.metering import ManagedPendingProcessingQuote
from rememberstack.model.metering import ManagedRetiredProcessingQuote
from rememberstack.model.metering import MeasurementReceipt
from rememberstack.model.metering import MeterAdmissionResult
from rememberstack.model.metering import MeterReceiptAwaitingCustody
from rememberstack.model.metering import MeterReceiptConflict
from rememberstack.model.metering import MeterReceiptUnauthorized
from rememberstack.model.metering import MeterReceiptUnavailable
from rememberstack.model.metering import OutcomeReceipt
from rememberstack.model.metering import parse_token_measurement
from rememberstack.model.metering import ProviderCostAttestation
from rememberstack.model.processing_layers import processing_stage_layer
from rememberstack.model.processing_layers import profile_layers
from rememberstack.ports.metering import MeterReceiptPort
from rememberstack.spine.pending_processing_quotes import MEASURED_CONVERT_MATCH
from rememberstack.spine.processing_layers import advance_on
from rememberstack.spine.processing_layers import layer_configuration_on
from rememberstack.spine.processing_layers import lock_lineage_for_layers_on
from rememberstack.spine.provider_cost import close_ready_provider_costs
from rememberstack.spine.provider_cost import lock_projection_dependencies_on
from rememberstack.spine.provider_cost import lock_source_status_on
from rememberstack.spine.provider_cost import managed_projection_statuses_on
from rememberstack.spine.provider_cost import provider_projections_on
from rememberstack.spine.provider_cost import seal_provider_cost_on
from rememberstack.spine.readiness import PipelineReadinessCatalog
from rememberstack.spine.work_ledger import recover_shared_normalizations
from rememberstack.spine.work_ledger import release_admission_on

_logger = logging.getLogger(__name__)


def _embed_version() -> str:
    """Return the active E1 chunk-embedding component version."""
    from rememberstack.workers.e1 import E1_EMBED_VERSION

    return E1_EMBED_VERSION


def _advance_upgrade_lineage_on(*, connection: Connection, doc_id: UUID) -> None:
    """Wake waiting snapshot successors after an upgrade reservation ends."""
    if not connection.execute(_LINEAGE_EXISTS, {"doc_id": doc_id}).scalar_one():
        return
    advance_on(connection=connection, doc_id=doc_id, layer=ProcessingLayer.CLAIMS)
    advance_on(connection=connection, doc_id=doc_id, layer=ProcessingLayer.FACTS)


@dataclass(frozen=True, slots=True)
class MeterDrainResult:
    """Bounded work counts from one managed receipt drain."""

    measurements_accepted: int = 0
    measurements_parked: int = 0
    outcomes_created: int = 0
    outcomes_accepted: int = 0
    costs_accepted: int = 0


def record_managed_measurement_on(
    *,
    connection: Connection,
    draft: ManagedMeasurementDraft,
    deployment_id: UUID,
    doc_id: UUID,
    version_id: UUID,
    convert_component_version: str,
    lane: str,
) -> None:
    """Persist a version's one immutable measurement; a repeat changes nothing.

    ``deployment_id`` is the serving deployment's identity from its settings:
    the receipt sent to the control plane names it and the opaque identities
    are derived under it, while the stored row does not carry it (D182).
    """
    identity_key = draft.identity_key.get_secret_value().encode("utf-8")
    values = {
        "measurement_id": draft.measurement_id,
        "doc_id": doc_id,
        "version_id": version_id,
        "ingest_attempt_id": draft.ingest_attempt_id,
        "org_id": draft.org_id,
        "project_id": draft.project_id,
        "opaque_lineage_id": _opaque_identity(
            identity_key=identity_key,
            domain="lineage",
            deployment_id=deployment_id,
            local_id=doc_id,
        ),
        "opaque_source_version_id": _opaque_identity(
            identity_key=identity_key,
            domain="source-version",
            deployment_id=deployment_id,
            local_id=version_id,
        ),
        "format_family": draft.format_family,
        "cost_class": draft.cost_class,
        "native_quantity": draft.native_quantity,
        "unit": EVIDENCE_UNIT[draft.cost_class],
        "canonical_source_bytes": draft.canonical_source_bytes,
        "classifier_version": draft.classifier_version,
        "measurement_algorithm_version": draft.measurement_algorithm_version,
        "processing_profile_id": draft.processing_profile_id,
        "measured_at": draft.measured_at,
        "provider_dispatch_profile": draft.provider_dispatch_profile,
        "provider_cost_tariffs": (
            json.dumps(
                [
                    tariff.model_dump(mode="json")
                    for tariff in draft.provider_cost_tariffs
                ]
            )
            if draft.provider_cost_tariffs is not None
            else None
        ),
        "convert_component_version": convert_component_version,
        "lane": lane,
    }
    if draft.token_operands is not None:
        measurement = ManagedIngestMeasurementV4.model_validate(
            {
                **draft.token_operands.model_dump(),
                **{
                    key: value
                    for key, value in values.items()
                    if key in ManagedIngestMeasurementV4.model_fields
                },
                "deployment_id": deployment_id,
            }
        )
        values["v4_measurement"] = measurement.model_dump_json(exclude_none=True)
    else:
        values["v4_measurement"] = None
    connection.execute(_INSERT_MEASUREMENT, values)


def measurement_state_on(*, connection: Connection, version_id: UUID) -> str | None:
    """A version's measurement delivery state, or None before it is measured."""
    return connection.execute(
        _MEASUREMENT_STATE, {"version_id": version_id}
    ).scalar_one_or_none()


@dataclass(frozen=True, slots=True)
class AcceptedTokenMeasurement:
    """Stored conversion approval and whether the provider ledger covers it."""

    measurement: ManagedIngestMeasurementV4
    authorization: ManagedDispatchAuthorization
    cost_scoped: bool


def accepted_token_measurement_on(
    *, connection: Connection, version_id: UUID
) -> AcceptedTokenMeasurement | None:
    """Load the exact approved measurement and dispatch proof for v4 work."""
    row = (
        connection.execute(_ACCEPTED_TOKEN_MEASUREMENT, {"version_id": version_id})
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return AcceptedTokenMeasurement(
        measurement=ManagedIngestMeasurementV4.model_validate(row["v4_measurement"]),
        authorization=ManagedDispatchAuthorization.model_validate(
            row["v4_dispatch_authorization"]
        ),
        cost_scoped=row["cost_scoped"],
    )


def record_v4_conversion_on(
    *, connection: Connection, version_id: UUID, evidence: ManagedConversionEvidence
) -> None:
    """Commit one immutable token/page result along with the conversion output."""
    result = connection.execute(
        _RECORD_V4_CONVERSION, {**evidence.model_dump(), "version_id": version_id}
    )
    if result.rowcount != 1:
        raise MeterReceiptConflict(
            "canonical conversion conflicts with metering evidence"
        )


class ManagedMeterCatalog:
    """Replay immutable managed receipts and release work after exact admission."""

    def __init__(
        self,
        *,
        engine: Engine,
        deployment_id: UUID,
        receipts: MeterReceiptPort,
        readiness: PipelineReadinessCatalog,
        deliver_provider_cost: Callable[[ProviderCostAttestation], None] | None = None,
    ) -> None:
        """Bind the spine, control-plane adapter, and exact profile readiness.

        ``deployment_id`` is the serving deployment's identity from its
        settings; a replayed v3 receipt names it, because the stored
        measurement row does not (D182).
        """
        self._engine = engine
        self._deployment_id = deployment_id
        self._receipts = receipts
        self._readiness = readiness
        self._deliver_cost = deliver_provider_cost

    def drain_once(self, *, limit: int = 100) -> MeterDrainResult:
        """Run one bounded measurement, terminalization, and outcome replay pass."""
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        accepted, parked = self._deliver_measurements(limit=limit)
        created = self._materialize_outcomes(limit=limit)
        recover_shared_normalizations(engine=self._engine, limit=limit)
        outcomes = self._deliver_outcomes(limit=limit)
        if self._deliver_cost is not None:
            close_ready_provider_costs(engine=self._engine, limit=limit)
        return MeterDrainResult(
            measurements_accepted=accepted,
            measurements_parked=parked,
            outcomes_created=created,
            outcomes_accepted=outcomes,
            costs_accepted=self._deliver_provider_costs(limit=limit),
        )

    def _deliver_measurements(self, *, limit: int) -> tuple[int, int]:
        """Replay due measurements and release parked convert only after approval."""
        with self._engine.connect() as connection:
            rows = (
                connection.execute(_DUE_MEASUREMENTS, {"limit": limit}).mappings().all()
            )
        accepted = 0
        parked = 0
        for row in rows:
            receipt = _measurement_from_row(
                deployment_id=self._deployment_id, row=dict(row)
            )
            is_upgrade = isinstance(receipt, ManagedLayerUpgradeMeasurementV1)
            is_token_receipt = isinstance(
                receipt, (ManagedIngestMeasurementV4, ManagedLayerUpgradeMeasurementV1)
            )
            attempts = row["delivery_attempts"]
            try:
                if is_token_receipt:
                    # Keep the source live across the bounded meter request.
                    # Forget takes the conflicting lineage lock before hiding it.
                    with self._engine.begin() as connection:
                        if is_upgrade:
                            live = connection.execute(
                                _V4_UPGRADE_ADMISSION_STILL_LIVE,
                                {
                                    "measurement_id": receipt.measurement_id,
                                    "embed_version": _embed_version(),
                                },
                            ).scalar_one()
                        else:
                            live = connection.execute(
                                _V4_ADMISSION_STILL_LIVE,
                                {"measurement_id": receipt.measurement_id},
                            ).scalar_one()
                        if not live:
                            continue
                        decision = self._receipts.admit_measurement(measurement=receipt)
                else:
                    decision = self._receipts.admit_measurement(measurement=receipt)
                authorization = _dispatch_authorization(
                    measurement=receipt, decision=decision
                )
                quote = decision.pending_processing_quote
                retired = decision.retired_processing_quote
                reference = quote or retired
                if reference is not None and (
                    not is_token_receipt
                    or reference.measurement_digest
                    != v4_receipt_digest(receipt=receipt)
                ):
                    raise MeterReceiptUnavailable(
                        "quote decision does not bind the exact measurement"
                    )
            except MeterReceiptConflict:
                self._quarantine_measurement(
                    measurement_id=receipt.measurement_id,
                    reason_code="receipt_conflict",
                    doc_id=row["doc_id"],
                    is_upgrade=is_upgrade,
                )
                _logger.error(
                    "managed meter measurement quarantined reason=receipt_conflict",
                    exc_info=True,
                    extra={
                        "error_code": "meter_measurement_quarantined",
                        "measurement_id": str(receipt.measurement_id),
                    },
                )
                parked += 1
                continue
            except MeterReceiptUnauthorized:
                self._record_measurement_retry(
                    measurement_id=receipt.measurement_id,
                    attempts=attempts,
                    reason_code="producer_credential_rejected",
                )
                _logger.error(
                    "managed meter measurement rejected: producer credential refused",
                    exc_info=True,
                    extra={
                        "error_code": "meter_receipt_unauthorized",
                        "measurement_id": str(receipt.measurement_id),
                    },
                )
                parked += 1
                continue
            except MeterReceiptUnavailable:  # error-contract: expected retry
                _logger.warning(
                    "managed meter measurement deferred: control plane unavailable",
                    extra={
                        "error_code": "meter_receipt_retry",
                        "measurement_id": str(receipt.measurement_id),
                    },
                )
                self._record_measurement_retry(
                    measurement_id=receipt.measurement_id,
                    attempts=attempts,
                    reason_code="control_plane_unavailable",
                )
                parked += 1
                continue
            if decision.decision == "parked":
                self._record_measurement_retry(
                    measurement_id=receipt.measurement_id,
                    attempts=attempts,
                    reason_code=decision.reason_code or "admission_parked",
                    quote=quote,
                    retired=retired,
                )
                parked += 1
                continue
            acceptance = {
                "measurement_id": receipt.measurement_id,
                "processing_hold_id": decision.processing_hold_id,
                "storage_growth_hold_id": decision.storage_growth_hold_id,
                "v4_dispatch_authorization": (
                    authorization.model_dump_json()
                    if authorization is not None
                    else None
                ),
            }
            with self._engine.begin() as connection:
                if is_upgrade:
                    # Canonical lock order (D143/D184): layer fence -> lineage -> measurement.
                    lock_lineage_for_layers_on(
                        connection=connection, doc_id=row["doc_id"]
                    )
                current = (
                    connection.execute(
                        _LOCK_MEASUREMENT,
                        {
                            "measurement_id": receipt.measurement_id,
                            "embed_version": _embed_version(),
                        },
                    )
                    .mappings()
                    .one_or_none()
                )
                if current is None:
                    continue
                if current["delivery_state"] == "accepted":
                    continue
                version_status = current["version_status"]
                if (
                    isinstance(receipt, ManagedIngestMeasurementV4)
                    and version_status not in {"failed", "deleted"}
                    and connection.execute(
                        _LOCK_MEASURED_CONVERT,
                        {"measurement_id": receipt.measurement_id},
                    ).scalar_one_or_none()
                    == "dead_letter"
                ):
                    version_status = "failed"
                upgrade_cancel_reason: str | None = None
                if is_upgrade:
                    cfg = layer_configuration_on(connection=connection)
                    if version_status == "deleted":
                        upgrade_cancel_reason = "source_forgotten"
                    elif (
                        version_status == "failed"
                        or current["delivery_state"] == "cancelled"
                    ):
                        upgrade_cancel_reason = "pipeline_terminal_failure"
                    elif current["lineage_archived"]:
                        upgrade_cancel_reason = "source_archived"
                    elif current["claims_gap_discharged"]:
                        upgrade_cancel_reason = "gap_discharged"
                    elif not current["claims_gap_open"]:
                        upgrade_cancel_reason = "upgrade_cancelled"
                    elif not current["embed_current"]:
                        upgrade_cancel_reason = "processing_profile_changed"
                    elif not (cfg.claims_enabled and cfg.facts_enabled):
                        upgrade_cancel_reason = "processing_profile_changed"
                if upgrade_cancel_reason is not None or (
                    not is_upgrade
                    and (
                        current["delivery_state"] == "cancelled"
                        or version_status == "deleted"
                        or (
                            isinstance(receipt, ManagedIngestMeasurementV4)
                            and version_status == "failed"
                        )
                    )
                ):
                    reason_code = upgrade_cancel_reason or (
                        "source_forgotten"
                        if version_status == "deleted"
                        else "pipeline_terminal_failure"
                    )
                    if is_token_receipt:
                        # The remote holds settle by receipt digest. Keeping out
                        # the late grant also keeps the local version off the wire.
                        connection.execute(
                            _CANCEL_UNADMITTED,
                            {
                                "measurement_id": receipt.measurement_id,
                                "reason_code": reason_code,
                            },
                        )
                    else:
                        connection.execute(_ACCEPT_MEASUREMENT, acceptance)
                    persist_managed_terminal_on(
                        connection=connection,
                        measurement_id=receipt.measurement_id,
                        version_id=str(current["target_version_id"]),
                        outcome="failed",
                        completed_at=datetime.now(timezone.utc),
                        reason_code=reason_code,
                    )
                    if is_upgrade:
                        _advance_upgrade_lineage_on(
                            connection=connection, doc_id=current["doc_id"]
                        )
                    accepted += 1
                    continue
                if is_upgrade:
                    connection.execute(_ACCEPT_MEASUREMENT, acceptance)
                    advance_on(
                        connection=connection,
                        doc_id=current["doc_id"],
                        layer=ProcessingLayer.CLAIMS,
                    )
                else:
                    release_admission_on(
                        connection=connection, version_id=current["target_version_id"]
                    )
                    connection.execute(_ACCEPT_MEASUREMENT, acceptance)
            accepted += 1
        return accepted, parked

    def _quarantine_measurement(
        self,
        *,
        measurement_id: UUID,
        reason_code: str,
        doc_id: UUID | None = None,
        is_upgrade: bool = False,
    ) -> None:
        """Durably stop replaying a contradictory canonical receipt."""
        with self._engine.begin() as connection:
            if is_upgrade and doc_id is not None:
                # Canonical lock order (D143/D184): layer fence -> lineage -> measurement.
                lock_lineage_for_layers_on(connection=connection, doc_id=doc_id)
            updated = connection.execute(
                _QUARANTINE_MEASUREMENT,
                {"measurement_id": measurement_id, "reason_code": reason_code[:64]},
            )
            if is_upgrade and doc_id is not None and updated.rowcount:
                _advance_upgrade_lineage_on(connection=connection, doc_id=doc_id)

    def _record_measurement_retry(
        self,
        *,
        measurement_id: UUID,
        attempts: int,
        reason_code: str,
        quote: ManagedPendingProcessingQuote | None = None,
        retired: ManagedRetiredProcessingQuote | None = None,
    ) -> None:
        """Retry delivery and replace the reference only with an authoritative reply."""
        retry = {
            "measurement_id": measurement_id,
            "attempts": attempts,
            "reason_code": reason_code[:64],
            "next_attempt_at": _next_attempt(attempts=attempts),
        }
        reference = quote or retired
        with self._engine.begin() as connection:
            if reference is not None or reason_code == "source_terminal":
                # Sample the expiry in the next statement, after waiting for
                # the receipt row. A response can expire during that wait.
                previous = (
                    connection.execute(
                        _LOCK_PARKED_DECISION, {"measurement_id": measurement_id}
                    )
                    .mappings()
                    .one_or_none()
                )
                if previous is None:
                    return
                quote_sequences = previous["quote_sequences"] or {}
                prior_issuance = None
                if reference is not None:
                    quote_id = str(reference.quote_id)
                    prior_issuance = quote_sequences.get(quote_id)
                    if prior_issuance is None:
                        connection.execute(
                            _REMEMBER_QUOTE_ISSUANCE,
                            {
                                "measurement_id": measurement_id,
                                "quote_sequence_patch": json.dumps(
                                    {quote_id: reference.quote_sequence}
                                ),
                            },
                        )
                if (
                    reference is not None
                    and previous["last_quote_sequence"] is not None
                ):
                    prior_sequence = previous["last_quote_sequence"]
                    prior_quote_id = previous["pending_quote_id"]
                    # A refusal and its quote share an issuance sequence. Retiring
                    # that issuance wins, regardless of response order.
                    same_id = reference.quote_id == previous["last_quote_id"]
                    matches = same_id
                    if quote is not None:
                        matches = (
                            matches
                            and quote.quote_id == prior_quote_id
                            and quote.quote_digest == previous["pending_quote_digest"]
                            and quote.expires_at == previous["pending_quote_expires_at"]
                        )
                    reused_id = (
                        prior_issuance is not None
                        and reference.quote_sequence != prior_issuance
                    )
                    if (
                        reused_id
                        or reference.quote_sequence < prior_sequence
                        or (reference.quote_sequence == prior_sequence and not matches)
                    ):
                        retry["reason_code"] = "quote_reference_unavailable"
                        connection.execute(_RETRY_MEASUREMENT, retry)
                        return
                written = connection.execute(
                    _PARK_MEASUREMENT,
                    {
                        **retry,
                        "quote_id": quote.quote_id if quote is not None else None,
                        "quote_digest": quote.quote_digest
                        if quote is not None
                        else None,
                        "quote_expires_at": quote.expires_at
                        if quote is not None
                        else None,
                        "quote_sequence": reference.quote_sequence
                        if reference is not None
                        else None,
                        "last_quote_id": reference.quote_id
                        if reference is not None
                        else None,
                    },
                )
                if written.rowcount or quote is None:
                    return
                retry["reason_code"] = "quote_reference_unavailable"
            connection.execute(_RETRY_MEASUREMENT, retry)

    def _materialize_outcomes(self, *, limit: int) -> int:
        """Turn exact pipeline readiness or terminal failure into durable receipts."""
        embed_version = _embed_version()
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    _AWAITING_OUTCOMES, {"limit": limit, "embed_version": embed_version}
                )
                .mappings()
                .all()
            )
        created = 0
        for row in rows:
            version_id = UUID(str(row["version_id"]))
            is_upgrade = row["measurement_scope"] == "layer_upgrade"
            recheck_normalization = False
            projection_failure_component = None
            archived_before_entry = False
            embed_incompatible_before_entry = False
            upgrade_expired_stalled = False
            if row["version_status"] in {"failed", "deleted"}:
                outcome = "failed"
                completed_at = datetime.now(timezone.utc)
                reason_code = (
                    "source_forgotten"
                    if row["version_status"] == "deleted"
                    else "pipeline_terminal_failure"
                )
                sequence = None
            elif (
                is_upgrade
                and row["delivery_state"] != "accepted"
                and (
                    row["lineage_archived"]
                    or row["claims_gap_discharged"]
                    or not row["embed_current"]
                )
            ):
                outcome = "failed"
                completed_at = datetime.now(timezone.utc)
                if row["lineage_archived"]:
                    reason_code = "source_archived"
                elif row["claims_gap_discharged"]:
                    reason_code = "gap_discharged"
                else:
                    reason_code = "processing_profile_changed"
                sequence = None
            else:
                # D143 §4.5: certify the profile the version was measured
                # under, whatever the deployment is configured for now.
                measured_layers = profile_layers(
                    processing_profile_id=str(row["processing_profile_id"])
                )
                report = self._readiness.inspect(
                    version_ids=(version_id,),
                    require=ReadinessRequirements(
                        pipeline=True, p1=False, live_graph=False, p3=False
                    ),
                    layers=measured_layers,
                    # Certify only stages that ran: a discharged layer's
                    # stages keep their real status here, never ``skipped``.
                    discharged_as_skipped=False,
                )
                version = report.versions[0]
                failures = [
                    stage for stage in version.stages if stage.status == "dead_letter"
                ]
                unreachable_layers = (
                    measured_layers - {ProcessingLayer.SOURCES}
                    if is_upgrade
                    else measured_layers
                )
                profile_changed = self._profile_unreachable(
                    version_id=version_id, measured_layers=unreachable_layers
                )
                claims_never_started = not any(
                    stage.stage == PipelineStage.EXTRACT_CLAIMS
                    and stage.status != "missing"
                    for stage in version.stages
                )
                archived_before_entry = (
                    is_upgrade
                    and bool(row["lineage_archived"])
                    and not version.ready
                    and claims_never_started
                )
                embed_incompatible_before_entry = (
                    is_upgrade
                    and not bool(row["embed_current"])
                    and not version.ready
                    and claims_never_started
                )
                upgrade_expired_stalled = (
                    is_upgrade
                    and bool(row["upgrade_dispatch_expired"])
                    and not version.ready
                    and not any(
                        stage.status in {"pending", "running"}
                        for stage in version.stages
                    )
                )
                if archived_before_entry:
                    outcome = "failed"
                    completed_at = datetime.now(timezone.utc)
                    reason_code = "source_archived"
                    sequence = None
                elif embed_incompatible_before_entry:
                    outcome = "failed"
                    completed_at = datetime.now(timezone.utc)
                    reason_code = "processing_profile_changed"
                    sequence = None
                elif upgrade_expired_stalled:
                    outcome = "failed"
                    completed_at = datetime.now(timezone.utc)
                    reason_code = "dispatch_authorization_expired"
                    sequence = None
                elif profile_changed:
                    outcome = "failed"
                    completed_at = datetime.now(timezone.utc)
                    reason_code = "processing_profile_changed"
                    sequence = None
                elif failures:
                    if row["cost_scoped"] and len(failures) == 1:
                        stage = failures[0]
                        recheck_normalization = (
                            stage.stage == PipelineStage.NORMALIZE_RELATIONS
                        )
                        if stage.stage == PipelineStage.LABEL_RELATION:
                            projection_failure_component = stage.component_version
                    outcome = "failed"
                    completed_at = max(
                        (
                            stage.finished_at
                            for stage in version.stages
                            if stage.finished_at is not None
                        ),
                        default=datetime.now(timezone.utc),
                    )
                    reason_code = "pipeline_terminal_failure"
                    sequence = None
                elif version.ready:
                    outcome = "succeeded"
                    stage_times = [
                        stage.finished_at
                        for stage in version.stages
                        if stage.finished_at is not None
                        and (
                            not is_upgrade
                            or processing_stage_layer(
                                stage=PipelineStage(stage.stage),
                                facts_expected=ProcessingLayer.FACTS in measured_layers,
                            )
                            is not ProcessingLayer.SOURCES
                        )
                    ]
                    completed_at = max(
                        stage_times
                        or [
                            stage.finished_at
                            for stage in version.stages
                            if stage.finished_at is not None
                        ]
                    )
                    reason_code = None
                    with self._engine.connect() as connection:
                        sequence = int(
                            connection.execute(_NEXT_COMMIT_SEQUENCE).scalar_one()
                        )
                else:
                    self._record_outcome_check_retry(
                        measurement_id=UUID(str(row["measurement_id"]))
                    )
                    continue
            with self._engine.begin() as connection:
                if (
                    recheck_normalization
                    and not self._readiness.normalization_failed_on(
                        connection=connection, version_id=version_id
                    )
                ):
                    continue
                if is_upgrade:
                    # Canonical lock order (D143/D184): layer fence -> lineage -> measurement.
                    lock_lineage_for_layers_on(
                        connection=connection, doc_id=row["doc_id"]
                    )
                    current = (
                        connection.execute(
                            _LOCK_MEASUREMENT,
                            {
                                "measurement_id": row["measurement_id"],
                                "embed_version": embed_version,
                            },
                        )
                        .mappings()
                        .one_or_none()
                    )
                    if current is None:
                        continue
                    if row["delivery_state"] != "accepted":
                        if current["delivery_state"] not in {"pending", "parked"}:
                            continue
                        if current["version_status"] == "deleted":
                            reason_code = "source_forgotten"
                        elif current["version_status"] == "failed":
                            reason_code = "pipeline_terminal_failure"
                        elif current["lineage_archived"]:
                            reason_code = "source_archived"
                        elif current["claims_gap_discharged"]:
                            reason_code = "gap_discharged"
                        elif not current["embed_current"]:
                            reason_code = "processing_profile_changed"
                        else:
                            # State recovered before lock (e.g. unarchived); do not cancel.
                            continue
                        cancelled = connection.execute(
                            _CANCEL_UNADMITTED,
                            {
                                "measurement_id": row["measurement_id"],
                                "reason_code": reason_code,
                            },
                        )
                        if cancelled.rowcount != 1:
                            continue
                    else:
                        if current["delivery_state"] != "accepted":
                            continue
                        if archived_before_entry and not (
                            current["lineage_archived"] and current["claims_gap_open"]
                        ):
                            continue
                        if embed_incompatible_before_entry and not (
                            not current["embed_current"] and current["claims_gap_open"]
                        ):
                            continue
                        if upgrade_expired_stalled and not (
                            current["upgrade_dispatch_expired"]
                            and not current["has_active_work"]
                        ):
                            continue
                elif row["delivery_state"] != "accepted":
                    cancelled = connection.execute(
                        _CANCEL_UNADMITTED,
                        {
                            "measurement_id": row["measurement_id"],
                            "reason_code": reason_code,
                        },
                    )
                    if cancelled.rowcount != 1:
                        continue
                created += persist_managed_terminal_on(
                    connection=connection,
                    measurement_id=UUID(str(row["measurement_id"])),
                    version_id=str(version_id),
                    outcome=outcome,
                    completed_at=completed_at,
                    reason_code=reason_code,
                    sequence=sequence,
                    projection_failure_component=projection_failure_component,
                    is_upgrade=is_upgrade,
                )
                if is_upgrade and outcome == "failed":
                    _advance_upgrade_lineage_on(
                        connection=connection, doc_id=row["doc_id"]
                    )
        return created

    def _profile_unreachable(
        self, *, version_id: UUID, measured_layers: frozenset[ProcessingLayer]
    ) -> bool:
        """Whether the version can no longer complete its measured profile.

        True for a discharged gap in a measured layer, or a gap never entered in
        a measured layer that is now disabled (D143 §4.5); an entered gap drains
        to completion. Success is certified separately, from stages that ran.
        """
        with self._engine.connect() as connection:
            configuration = layer_configuration_on(connection=connection)
            for row in connection.execute(
                _VERSION_GAPS, {"version_id": version_id}
            ).mappings():
                layer = ProcessingLayer(str(row["layer"]))
                if layer not in measured_layers:
                    continue
                if row["discharged_at"] is not None:
                    return True
                if row["entered_at"] is None and not configuration.enabled(layer=layer):
                    return True
        return False

    def _record_outcome_check_retry(self, *, measurement_id: UUID) -> None:
        """Back off a non-terminal readiness check to prevent head blocking."""
        with self._engine.begin() as connection:
            attempts = int(
                connection.execute(
                    _OUTCOME_CHECK_ATTEMPTS, {"measurement_id": measurement_id}
                ).scalar_one()
            )
            connection.execute(
                _RETRY_OUTCOME_CHECK,
                {
                    "measurement_id": measurement_id,
                    "next_attempt_at": _next_attempt(attempts=attempts),
                },
            )

    def _deliver_outcomes(self, *, limit: int) -> int:
        """Replay terminal receipts until the control plane acknowledges them."""
        with self._engine.connect() as connection:
            rows = connection.execute(_DUE_OUTCOMES, {"limit": limit}).mappings().all()
        accepted = 0
        for row in rows:
            receipt = _outcome_from_row(row=dict(row))
            try:
                self._receipts.acknowledge_outcome(outcome=receipt)
            except (
                MeterReceiptConflict,
                MeterReceiptUnauthorized,
                MeterReceiptUnavailable,
            ) as error:
                # Unauthorized subclasses Unavailable, so it is tested first.
                if isinstance(error, MeterReceiptUnauthorized):
                    _logger.error(
                        "managed meter outcome rejected: producer credential refused",
                        exc_info=error,
                        extra={
                            "error_code": "meter_receipt_unauthorized",
                            "measurement_id": str(receipt.measurement_id),
                        },
                    )
                elif isinstance(error, MeterReceiptConflict):
                    _logger.error(
                        "managed meter outcome conflicts with the recorded receipt",
                        exc_info=error,
                        extra={
                            "error_code": "meter_receipt_conflict",
                            "measurement_id": str(receipt.measurement_id),
                        },
                    )
                elif not isinstance(error, MeterReceiptAwaitingCustody):
                    _logger.warning(
                        "managed meter outcome deferred: control plane unavailable",
                        extra={
                            "error_code": "meter_receipt_retry",
                            "measurement_id": str(receipt.measurement_id),
                        },
                    )
                with self._engine.begin() as connection:
                    attempts = int(
                        connection.execute(
                            _OUTCOME_ATTEMPTS,
                            {"measurement_id": receipt.measurement_id},
                        ).scalar_one()
                    )
                    connection.execute(
                        _RETRY_OUTCOME,
                        {
                            "measurement_id": receipt.measurement_id,
                            "next_attempt_at": datetime.now(timezone.utc)
                            + timedelta(minutes=5)
                            if isinstance(error, MeterReceiptAwaitingCustody)
                            else _next_attempt(attempts=attempts),
                        },
                    )
                continue
            with self._engine.begin() as connection:
                result = connection.execute(
                    _ACCEPT_OUTCOME, {"measurement_id": receipt.measurement_id}
                )
                if int(result.rowcount or 0) > 0:
                    accepted += 1
        return accepted

    def _deliver_provider_costs(self, *, limit: int) -> int:
        """Only send proofs whose ordinary v4 outcomes are already acknowledged."""
        deliver = self._deliver_cost
        if deliver is None:
            return 0
        with self._engine.connect() as connection:
            rows = (
                connection.execute(_DUE_PROVIDER_COSTS, {"limit": limit})
                .mappings()
                .all()
            )
        accepted = 0
        for row in rows:
            measurement_id = row["measurement_id"]
            state = "accepted"
            try:
                deliver(ProviderCostAttestation.model_validate_json(bytes(row["body"])))
            except MeterReceiptUnauthorized:
                state = "retry"
                _logger.error(
                    "managed provider cost proof credential refused",
                    extra={
                        "measurement_id": str(measurement_id),
                        "error_code": "meter_receipt_unauthorized",
                    },
                )
            except MeterReceiptConflict:
                state = "rejected"
                _logger.error(
                    "managed provider cost proof rejected",
                    extra={
                        "measurement_id": str(measurement_id),
                        "error_code": "provider_cost_proof_rejected",
                    },
                )
            except MeterReceiptUnavailable:  # error-contract: expected retry
                state = "retry"
                _logger.warning(
                    "managed provider cost proof deferred",
                    extra={
                        "measurement_id": str(measurement_id),
                        "error_code": "provider_cost_proof_retry",
                    },
                )
            with self._engine.begin() as connection:
                result = connection.execute(
                    _UPDATE_PROVIDER_COST,
                    {
                        "measurement_id": measurement_id,
                        "state": state,
                        "next_attempt_at": _next_attempt(
                            attempts=row["delivery_attempts"]
                        ),
                    },
                )
                if state == "accepted":
                    accepted += max(0, result.rowcount or 0)
        return accepted


def _next_attempt(*, attempts: int) -> datetime:
    """Return a bounded exponential replay time without random content metadata."""
    seconds = min(300, 2 ** min(max(attempts, 0), 8))
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def managed_opaque_identities(
    *, identity_key: SecretStr, deployment_id: UUID, doc_id: UUID, version_id: UUID
) -> tuple[str, str]:
    """Derive canonical ``(opaque_lineage_id, opaque_source_version_id)`` (D185).

    Uses the exact same HMAC domain separation as ``record_managed_measurement_on``
    so a ``files_only`` storage-only confirmation and a later promoted v4
    ``ingest_measurement.v4`` always emit identical opaque identifiers.
    """
    raw_key = identity_key.get_secret_value().encode("utf-8")
    return (
        _opaque_identity(
            identity_key=raw_key,
            domain="lineage",
            deployment_id=deployment_id,
            local_id=doc_id,
        ),
        _opaque_identity(
            identity_key=raw_key,
            domain="source-version",
            deployment_id=deployment_id,
            local_id=version_id,
        ),
    )


def _opaque_identity(
    *, identity_key: bytes, domain: str, deployment_id: UUID, local_id: UUID
) -> str:
    """Derive an unlinkable stable identifier under deployment-local custody."""
    message = (
        b"rememberstack-meter-identity-v1\x00"
        + domain.encode("ascii")
        + b"\x00"
        + deployment_id.bytes
        + local_id.bytes
    )
    digest = hmac.new(identity_key, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _dispatch_authorization(
    *, measurement: MeasurementReceipt, decision: MeterAdmissionResult
) -> ManagedDispatchAuthorization | None:
    if (
        not isinstance(
            measurement, (ManagedIngestMeasurementV4, ManagedLayerUpgradeMeasurementV1)
        )
        or decision.decision != "approved"
    ):
        return None
    authorization = decision.dispatch_authorization
    if authorization is None or authorization.measurement_digest != v4_receipt_digest(
        receipt=measurement
    ):
        raise MeterReceiptConflict("v4 approval does not bind the exact measurement")
    return authorization


def persist_managed_terminal_on(
    *,
    connection: Connection,
    measurement_id: UUID,
    version_id: str,
    outcome: Literal["succeeded", "failed"],
    completed_at: datetime,
    reason_code: str | None,
    sequence: int | None = None,
    projection_failure_component: str | None = None,
    is_upgrade: bool = False,
) -> int:
    """Persist the original version's terminal body, once."""
    # Read the conversion proof after readiness. A due-list read can precede
    # both the commit of that proof and the success observed by readiness.
    proof = (
        connection.execute(
            _TERMINAL_MEASUREMENT_PROOF, {"measurement_id": measurement_id}
        )
        .mappings()
        .one()
    )
    if outcome == "succeeded":
        status = lock_source_status_on(
            connection=connection, version_id=UUID(version_id)
        )
        if status is None:
            return 0
        if status in {"deleted", "failed"}:
            outcome = "failed"
            completed_at = datetime.now(timezone.utc)
            reason_code = (
                "source_forgotten"
                if status == "deleted"
                else "pipeline_terminal_failure"
            )
            sequence = None
    if proof["provider_cost_tariffs"] is not None and (
        outcome == "succeeded" or projection_failure_component is not None
    ):
        lock_projection_dependencies_on(connection=connection)
    if projection_failure_component is not None:
        projection = managed_projection_statuses_on(
            connection=connection, version_ids=(UUID(version_id),)
        ).get(UUID(version_id))
        if (projection is None or projection["status"] != "dead_letter") and not (
            connection.execute(
                _TERMINAL_VERSION_LABEL,
                {
                    "version_id": version_id,
                    "component_version": projection_failure_component,
                },
            ).scalar_one()
        ):
            return 0
    if outcome == "succeeded" and proof["provider_cost_tariffs"] is not None:
        projection_status, projection_finished = provider_projections_on(
            connection=connection, measurement_id=measurement_id
        )
        if projection_status != "complete":
            return 0
        if projection_finished is not None:
            completed_at = max(completed_at, projection_finished)
    v4_outcome = None
    measurement = None
    if proof["v4_measurement"] is not None:
        measurement = parse_token_measurement(raw=proof["v4_measurement"])
        final_tokens = proof["v4_final_tokens"]
        completed_pages = proof["v4_completed_pages"]
        if outcome == "succeeded" and not measurement.matches_conversion(
            final_tokens=final_tokens, completed_pages=completed_pages
        ):
            outcome = "failed"
            reason_code = "invalid_conversion_proof"
            sequence = None
        v4_outcome = ManagedDocumentVersionOutcomeV4(
            measurement_id=measurement_id,
            measurement_digest=v4_receipt_digest(receipt=measurement),
            document_version_id=(
                None
                if outcome == "failed" and proof["v4_dispatch_authorization"] is None
                else version_id
            ),
            outcome=outcome,
            completed_at=completed_at,
            reason_code=reason_code,
            profile_complete=outcome == "succeeded",
            version_commit_sequence=sequence,
            final_tokens=final_tokens if outcome == "succeeded" else None,
            completed_pages=completed_pages if outcome == "succeeded" else None,
        )
    result = connection.execute(
        _INSERT_OUTCOME,
        {
            "measurement_id": measurement_id,
            "document_version_id": version_id,
            "outcome": outcome,
            "completed_at": completed_at,
            "reason_code": reason_code,
            "profile_complete": outcome == "succeeded",
            "version_commit_sequence": sequence,
            "v4_outcome": (
                v4_outcome.model_dump_json(exclude_none=True)
                if v4_outcome is not None
                else None
            ),
        },
    )
    inserted = max(0, result.rowcount or 0)
    if inserted and is_upgrade and outcome == "succeeded":
        connection.execute(
            _MARK_VERSION_PROCESSING_FULL, {"version_id": UUID(version_id)}
        )
    if (
        inserted
        and measurement is not None
        and v4_outcome is not None
        and proof["provider_cost_tariffs"] is not None
        and (
            v4_outcome.outcome == "succeeded"
            or proof["v4_dispatch_authorization"] is not None
        )
    ):
        seal_provider_cost_on(
            connection=connection,
            measurement=measurement,
            authorization=ManagedDispatchAuthorization.model_validate(
                proof["v4_dispatch_authorization"]
            ),
            outcome=v4_outcome,
        )
    return inserted


def _measurement_from_row(
    *, deployment_id: UUID, row: dict[str, Any]
) -> MeasurementReceipt:
    """Reconstruct the exact immutable wire receipt from local columns.

    The v3 receipt names the deployment; the row does not, so the caller
    supplies the serving deployment's identity.
    """
    if row.get("v4_measurement") is not None:
        return parse_token_measurement(raw=row["v4_measurement"])
    return ManagedIngestMeasurement.model_validate(
        {
            "measurement_id": row["measurement_id"],
            "ingest_attempt_id": row["ingest_attempt_id"],
            "org_id": row["org_id"],
            "project_id": row["project_id"],
            "deployment_id": deployment_id,
            "opaque_lineage_id": row["opaque_lineage_id"],
            "opaque_source_version_id": row["opaque_source_version_id"],
            "format_family": row["format_family"],
            "cost_class": row["cost_class"],
            "native_quantity": row["native_quantity"],
            "unit": row["unit"],
            "canonical_source_bytes": row["canonical_source_bytes"],
            "classifier_version": row["classifier_version"],
            "measurement_algorithm_version": row["measurement_algorithm_version"],
            "processing_profile_id": row["processing_profile_id"],
            "measured_at": row["measured_at"],
        }
    )


def _outcome_from_row(*, row: dict[str, Any]) -> OutcomeReceipt:
    """Reconstruct the exact immutable terminal wire receipt from local columns."""
    if row.get("v4_outcome") is not None:
        return ManagedDocumentVersionOutcomeV4.model_validate(row["v4_outcome"])
    return ManagedDocumentVersionOutcome.model_validate(
        {
            "measurement_id": row["measurement_id"],
            "document_version_id": row["document_version_id"],
            "outcome": row["outcome"],
            "completed_at": row["completed_at"],
            "reason_code": row["reason_code"],
            "profile_complete": row["profile_complete"],
            "version_commit_sequence": row["version_commit_sequence"],
        }
    )


_INSERT_MEASUREMENT = text(
    """
    INSERT INTO managed_ingest_measurements (
      measurement_id, doc_id, version_id, ingest_attempt_id,
      org_id, project_id, opaque_lineage_id, opaque_source_version_id,
      format_family, cost_class, native_quantity, unit, canonical_source_bytes,
      classifier_version, measurement_algorithm_version, processing_profile_id,
      measured_at, convert_component_version, lane, v4_measurement, provider_cost_tariffs,
      provider_dispatch_profile
    ) VALUES (
      :measurement_id, :doc_id, :version_id, :ingest_attempt_id,
      :org_id, :project_id, :opaque_lineage_id, :opaque_source_version_id,
      :format_family, :cost_class, :native_quantity, :unit,
      :canonical_source_bytes, :classifier_version,
      :measurement_algorithm_version, :processing_profile_id, :measured_at,
      :convert_component_version, CAST(:lane AS processing_lane), CAST(:v4_measurement AS jsonb),
      CAST(:provider_cost_tariffs AS jsonb), :provider_dispatch_profile
    )
    ON CONFLICT (version_id) DO NOTHING
    """
)

_MEASUREMENT_STATE = text(
    "SELECT delivery_state FROM managed_ingest_measurements "
    "WHERE version_id = :version_id AND measurement_scope = 'ingest'"
)

_ACCEPTED_TOKEN_MEASUREMENT = text(
    """
    SELECT v4_measurement, v4_dispatch_authorization,
           provider_cost_tariffs IS NOT NULL AS cost_scoped
    FROM managed_ingest_measurements
    WHERE version_id = :version_id AND measurement_scope = 'ingest'
      AND delivery_state = 'accepted' AND v4_measurement IS NOT NULL
    """
)

_RECORD_V4_CONVERSION = text(
    """
    UPDATE managed_ingest_measurements
    SET v4_final_tokens = :final_tokens, v4_completed_pages = :completed_pages
    WHERE version_id = :version_id AND measurement_id = :measurement_id
      AND measurement_scope = 'ingest'
      AND delivery_state = 'accepted' AND v4_measurement IS NOT NULL
      AND (v4_final_tokens IS NULL OR
           (v4_final_tokens = :final_tokens AND
            v4_completed_pages IS NOT DISTINCT FROM CAST(:completed_pages AS integer)))
    """
)

_INSERT_OUTCOME = text(
    """
    INSERT INTO managed_ingest_outcomes (
      measurement_id, document_version_id, outcome, completed_at, reason_code,
      profile_complete, version_commit_sequence, v4_outcome
    ) VALUES (
      :measurement_id, :document_version_id, :outcome, :completed_at, :reason_code,
      :profile_complete, :version_commit_sequence, CAST(:v4_outcome AS jsonb)
    )
    ON CONFLICT (measurement_id) DO NOTHING
    """
)

_DUE_MEASUREMENTS = text(
    """
    SELECT measurement_id, measurement_scope, doc_id, ingest_attempt_id, org_id, project_id,
           opaque_lineage_id, opaque_source_version_id, format_family,
           cost_class, native_quantity, unit, canonical_source_bytes,
           classifier_version, measurement_algorithm_version,
           processing_profile_id, measured_at, v4_measurement, delivery_attempts
    FROM managed_ingest_measurements
    WHERE delivery_state IN ('pending', 'parked')
      AND decision_reason IS DISTINCT FROM 'source_terminal'
      AND (next_attempt_at IS NULL OR next_attempt_at <= statement_timestamp())
    ORDER BY created_at, measurement_id
    LIMIT :limit
    """
)

_V4_ADMISSION_STILL_LIVE = text(
    f"""
    SELECT EXISTS (
      SELECT 1
      FROM managed_ingest_measurements m
      JOIN document_versions v USING (doc_id, version_id)
      JOIN documents d USING (doc_id)
      JOIN processing_state c ON {MEASURED_CONVERT_MATCH}
      WHERE m.measurement_id = :measurement_id
        AND m.measurement_scope = 'ingest'
        AND m.delivery_state IN ('pending', 'parked')
        AND m.decision_reason IS DISTINCT FROM 'source_terminal'
        AND v.deleted_at IS NULL AND v.status NOT IN ('failed', 'deleted') AND d.deleted_at IS NULL
        AND c.status <> 'dead_letter'
      FOR SHARE OF v, d, c SKIP LOCKED
    )
    """
)

_V4_UPGRADE_ADMISSION_STILL_LIVE = text(
    """
    SELECT EXISTS (
      SELECT 1
      FROM managed_ingest_measurements m
      JOIN document_versions v
        ON v.doc_id = m.doc_id AND v.version_id = m.upgrade_version_id
      JOIN documents d ON d.doc_id = v.doc_id
      JOIN processing_layer_gaps g
        ON g.version_id = m.upgrade_version_id AND g.layer = 'claims'
      JOIN deployment_processing_layers cfg ON cfg.singleton
      WHERE m.measurement_id = :measurement_id
        AND m.measurement_scope = 'layer_upgrade'
        AND m.delivery_state IN ('pending', 'parked')
        AND m.decision_reason IS DISTINCT FROM 'source_terminal'
        AND v.deleted_at IS NULL AND v.status NOT IN ('failed', 'deleted')
        AND d.deleted_at IS NULL AND d.archived_at IS NULL
        AND g.entered_at IS NULL AND g.discharged_at IS NULL
        AND cfg.claims_enabled AND cfg.facts_enabled
        AND EXISTS (
          SELECT 1
          FROM processing_state ps
          WHERE ps.target_kind = 'document_version'
            AND ps.target_id = m.upgrade_version_id
            AND ps.stage = 'embed_chunk'
            AND ps.component_version = :embed_version
            AND ps.status = 'succeeded'
        )
      FOR SHARE OF v, d SKIP LOCKED
    )
    """
)

_LINEAGE_EXISTS = text(
    """
    SELECT EXISTS (
      SELECT 1 FROM documents WHERE doc_id = :doc_id
    )
    """
)

_LOCK_MEASURED_CONVERT = text(
    f"""
    SELECT c.status
    FROM managed_ingest_measurements m
    JOIN processing_state c ON {MEASURED_CONVERT_MATCH}
    WHERE m.measurement_id = :measurement_id
    FOR SHARE OF c
    """
)

_LOCK_MEASUREMENT = text(
    """
    SELECT m.*,
           COALESCE(m.version_id, m.upgrade_version_id) AS target_version_id,
           -- D159: a forgotten version's row is erased; its receipt keeps the
           -- version UUID as billing metadata and reports it deleted.
           COALESCE((SELECT CASE WHEN v.deleted_at IS NOT NULL OR lineage.deleted_at IS NOT NULL
                                 THEN 'deleted' ELSE v.status::text END
                     FROM document_versions v JOIN documents lineage USING (doc_id)
                     WHERE v.version_id = COALESCE(m.version_id, m.upgrade_version_id) FOR UPDATE OF v),
                    'deleted') AS version_status,
           COALESCE((SELECT lineage.archived_at IS NOT NULL
                     FROM documents lineage
                     WHERE lineage.doc_id = m.doc_id),
                    false) AS lineage_archived,
           EXISTS (
             SELECT 1 FROM processing_layer_gaps g
             WHERE g.version_id = COALESCE(m.version_id, m.upgrade_version_id) AND g.layer = 'claims'
               AND g.entered_at IS NULL AND g.discharged_at IS NULL
           ) AS claims_gap_open,
           EXISTS (
             SELECT 1 FROM processing_layer_gaps g
             WHERE g.version_id = COALESCE(m.version_id, m.upgrade_version_id) AND g.layer = 'claims'
               AND g.discharged_at IS NOT NULL
           ) AS claims_gap_discharged,
           EXISTS (
             SELECT 1 FROM processing_state ps
             WHERE ps.target_kind = 'document_version'
               AND ps.target_id = COALESCE(m.version_id, m.upgrade_version_id)
               AND ps.stage = 'embed_chunk'
               AND ps.component_version = :embed_version
               AND ps.status = 'succeeded'
           ) AS embed_current,
           COALESCE(
             CAST(m.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz),
             '-infinity'
           ) <= statement_timestamp() AS upgrade_dispatch_expired,
           (
             EXISTS (
               SELECT 1 FROM processing_state ps
               WHERE ps.target_kind = 'document_version'
                 AND ps.target_id = COALESCE(m.version_id, m.upgrade_version_id)
                 AND ps.stage NOT IN ('convert', 'structure', 'chunk', 'embed_chunk')
                 AND ps.status IN ('pending', 'running')
             )
             OR EXISTS (
               SELECT 1 FROM processing_state ps
               JOIN chunks c ON c.chunk_id = ps.target_id
               WHERE ps.target_kind = 'chunk'
                 AND c.version_id = COALESCE(m.version_id, m.upgrade_version_id)
                 AND ps.status IN ('pending', 'running')
             )
           ) AS has_active_work
    FROM managed_ingest_measurements m
    WHERE m.measurement_id = :measurement_id
    FOR UPDATE OF m
    """
)

_ACCEPT_MEASUREMENT = text(
    """
    UPDATE managed_ingest_measurements
    SET delivery_state = 'accepted', decision_reason = NULL,
        processing_hold_id = :processing_hold_id,
        storage_growth_hold_id = :storage_growth_hold_id,
        v4_dispatch_authorization = CAST(:v4_dispatch_authorization AS jsonb),
        pending_quote_id = NULL, pending_quote_digest = NULL,
        pending_quote_expires_at = NULL,
        delivery_attempts = delivery_attempts + 1,
        last_attempt_at = statement_timestamp(), next_attempt_at = NULL,
        accepted_at = statement_timestamp()
    WHERE measurement_id = :measurement_id AND delivery_state <> 'accepted'
    """
)

_LOCK_PARKED_DECISION = text(
    """
    SELECT pending_quote_id, pending_quote_digest, pending_quote_expires_at,
           last_quote_sequence, last_quote_id, quote_sequences
    FROM managed_ingest_measurements
    WHERE measurement_id = :measurement_id
      AND delivery_state IN ('pending', 'parked')
      AND decision_reason IS DISTINCT FROM 'source_terminal'
    FOR UPDATE
    """
)

_REMEMBER_QUOTE_ISSUANCE = text(
    """
    UPDATE managed_ingest_measurements
    SET quote_sequences = COALESCE(quote_sequences, '{}'::jsonb)
                          || CAST(:quote_sequence_patch AS jsonb)
    WHERE measurement_id = :measurement_id
    """
)

_PARK_MEASUREMENT = text(
    """
    UPDATE managed_ingest_measurements
    SET delivery_state = 'parked', decision_reason = :reason_code,
        pending_quote_id = CASE WHEN offer.live THEN CAST(:quote_id AS uuid) END,
        pending_quote_digest = CASE WHEN offer.live THEN CAST(:quote_digest AS text) END,
        pending_quote_expires_at = CASE WHEN offer.live THEN offer.expires_at END,
        last_quote_sequence = COALESCE(CAST(:quote_sequence AS bigint), last_quote_sequence),
        last_quote_id = COALESCE(CAST(:last_quote_id AS uuid), last_quote_id),
        delivery_attempts = delivery_attempts + 1,
        last_attempt_at = statement_timestamp(), next_attempt_at = :next_attempt_at
    FROM (
      SELECT CAST(:quote_expires_at AS timestamptz) AS expires_at,
             CAST(:quote_expires_at AS timestamptz) > statement_timestamp() AS live
    ) AS offer
    WHERE measurement_id = :measurement_id
      AND (offer.expires_at IS NULL OR offer.live OR last_quote_sequence IS NULL
           OR last_quote_sequence < CAST(:quote_sequence AS bigint))
    """
)

# Transport failures and expired replays carry no new quote decision. They may
# schedule a retry without fencing a valid response from a concurrent drain.
_RETRY_MEASUREMENT = text(
    """
    UPDATE managed_ingest_measurements
    SET delivery_state = 'parked', decision_reason = :reason_code,
        delivery_attempts = delivery_attempts + 1,
        last_attempt_at = statement_timestamp(), next_attempt_at = :next_attempt_at
    WHERE measurement_id = :measurement_id
      AND delivery_state IN ('pending', 'parked')
      AND decision_reason IS DISTINCT FROM 'source_terminal'
      AND delivery_attempts = :attempts
    """
)

_QUARANTINE_MEASUREMENT = text(
    """
    UPDATE managed_ingest_measurements
    SET delivery_state = 'quarantined', decision_reason = :reason_code,
        pending_quote_id = NULL, pending_quote_digest = NULL,
        pending_quote_expires_at = NULL,
        delivery_attempts = delivery_attempts + 1,
        last_attempt_at = statement_timestamp(), next_attempt_at = NULL
    WHERE measurement_id = :measurement_id
      AND delivery_state IN ('pending', 'parked')
    """
)

_AWAITING_OUTCOMES = text(
    f"""
    SELECT m.measurement_id, m.measurement_scope, m.doc_id,
           COALESCE(m.version_id, m.upgrade_version_id) AS version_id,
           m.processing_profile_id, m.provider_cost_tariffs IS NOT NULL AS cost_scoped,
           state.version_status, m.delivery_state,
           (lineage.archived_at IS NOT NULL) AS lineage_archived,
           (claims_gap.discharged_at IS NOT NULL) AS claims_gap_discharged,
           (embed_state.status = 'succeeded') AS embed_current,
           (COALESCE(
              CAST(m.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz),
              '-infinity'
            ) <= statement_timestamp()) AS upgrade_dispatch_expired
    FROM managed_ingest_measurements m
    LEFT JOIN document_versions v
      ON v.version_id = COALESCE(m.version_id, m.upgrade_version_id)
    LEFT JOIN documents lineage ON lineage.doc_id = v.doc_id
    LEFT JOIN processing_state c ON m.measurement_scope = 'ingest' AND {MEASURED_CONVERT_MATCH}
    LEFT JOIN processing_state embed_state
      ON embed_state.target_kind = 'document_version'
     AND embed_state.target_id = COALESCE(m.version_id, m.upgrade_version_id)
     AND embed_state.stage = 'embed_chunk'
     AND embed_state.component_version = :embed_version
    LEFT JOIN processing_layer_gaps claims_gap
      ON claims_gap.version_id = COALESCE(m.version_id, m.upgrade_version_id)
     AND claims_gap.layer = 'claims'
    LEFT JOIN managed_ingest_outcomes o ON o.measurement_id = m.measurement_id
    CROSS JOIN LATERAL (
        SELECT CASE WHEN v.deleted_at IS NOT NULL OR lineage.deleted_at IS NOT NULL OR v.version_id IS NULL
                    THEN 'deleted'
                    WHEN m.measurement_scope = 'ingest' AND m.v4_measurement IS NOT NULL AND c.status = 'dead_letter'
                    THEN 'failed' ELSE v.status::text END AS version_status
    ) state
    WHERE (m.delivery_state = 'accepted' OR (
        m.delivery_state IN ('pending', 'parked')
        AND m.v4_measurement IS NOT NULL
        AND m.decision_reason IS DISTINCT FROM 'source_terminal'
        AND (
            state.version_status IN ('failed', 'deleted')
            OR (m.measurement_scope = 'layer_upgrade'
                AND (lineage.archived_at IS NOT NULL
                     OR claims_gap.discharged_at IS NOT NULL
                     OR embed_state.status IS DISTINCT FROM 'succeeded'))
        )
    ))
      AND o.measurement_id IS NULL
      AND (m.outcome_next_attempt_at IS NULL
           OR m.outcome_next_attempt_at <= statement_timestamp()
           OR state.version_status IN ('failed', 'deleted')
           OR (m.measurement_scope = 'layer_upgrade'
               AND m.delivery_state IN ('pending', 'parked')
               AND (lineage.archived_at IS NOT NULL
                    OR claims_gap.discharged_at IS NOT NULL
                    OR embed_state.status IS DISTINCT FROM 'succeeded'))
           OR (m.measurement_scope = 'layer_upgrade'
               AND m.delivery_state = 'accepted'
               AND (COALESCE(
                      CAST(m.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz),
                      '-infinity'
                    ) <= statement_timestamp()
                    OR (claims_gap.entered_at IS NULL
                        AND embed_state.status IS DISTINCT FROM 'succeeded'))))
    ORDER BY m.accepted_at NULLS FIRST, m.measurement_id
    LIMIT :limit
    """
)

_CANCEL_UNADMITTED = text(
    """
    UPDATE managed_ingest_measurements
    SET delivery_state = 'cancelled', decision_reason = :reason_code,
        next_attempt_at = NULL, pending_quote_id = NULL, pending_quote_digest = NULL,
        pending_quote_expires_at = NULL,
        -- A parked source has no local provider-call authority to close.
        provider_cost_closed_at = CASE WHEN provider_cost_tariffs IS NOT NULL
                                      THEN statement_timestamp() END,
        provider_cost_close_reason = CASE WHEN provider_cost_tariffs IS NOT NULL
                                         THEN 'source_failed' END
    WHERE measurement_id = :measurement_id AND delivery_state IN ('pending', 'parked')
    """
)

_TERMINAL_MEASUREMENT_PROOF = text(
    """
    SELECT v4_measurement, v4_final_tokens, v4_completed_pages,
           v4_dispatch_authorization, provider_cost_tariffs
    FROM managed_ingest_measurements WHERE measurement_id = :measurement_id
    FOR NO KEY UPDATE
    """
)

_TERMINAL_VERSION_LABEL = text("""
    SELECT EXISTS (
        SELECT 1 FROM processing_state
        WHERE target_kind='document_version' AND target_id=:version_id AND stage='label_relation'
          AND component_version=:component_version AND status='dead_letter'
    )
""")

_VERSION_GAPS = text(
    """
    SELECT layer, entered_at, discharged_at
    FROM processing_layer_gaps
    WHERE version_id = :version_id
    """
)

_DUE_PROVIDER_COSTS = text("""
    SELECT c.measurement_id, c.body, c.delivery_attempts
    FROM managed_provider_cost_attestations c JOIN managed_ingest_outcomes o USING (measurement_id)
    WHERE o.delivery_state = 'accepted' AND c.accepted_at IS NULL AND c.rejected_at IS NULL
      AND (c.next_attempt_at IS NULL OR c.next_attempt_at <= statement_timestamp())
    ORDER BY c.next_attempt_at NULLS FIRST, c.measurement_id
    LIMIT :limit
""")

_UPDATE_PROVIDER_COST = text("""
    UPDATE managed_provider_cost_attestations
    SET delivery_attempts = delivery_attempts + 1,
        accepted_at = CASE WHEN :state = 'accepted' THEN statement_timestamp() END,
        rejected_at = CASE WHEN :state = 'rejected' THEN statement_timestamp() END,
        next_attempt_at = :next_attempt_at
    WHERE measurement_id = :measurement_id AND accepted_at IS NULL AND rejected_at IS NULL
""")

_OUTCOME_CHECK_ATTEMPTS = text(
    "SELECT outcome_check_attempts FROM managed_ingest_measurements "
    "WHERE measurement_id = :measurement_id FOR UPDATE"
)

_RETRY_OUTCOME_CHECK = text(
    """
    UPDATE managed_ingest_measurements
    SET outcome_check_attempts = outcome_check_attempts + 1,
        outcome_last_checked_at = statement_timestamp(),
        outcome_next_attempt_at = :next_attempt_at
    WHERE measurement_id = :measurement_id
    """
)

_NEXT_COMMIT_SEQUENCE = text("SELECT nextval('managed_version_commit_sequence_seq')")

_MARK_VERSION_PROCESSING_FULL = text(
    """
    UPDATE document_versions
    SET processing = 'full'
    WHERE version_id = :version_id
      AND processing = 'sources'
    """
)

_DUE_OUTCOMES = text(
    """
    SELECT o.* FROM managed_ingest_outcomes o
    JOIN managed_ingest_measurements m USING (measurement_id)
    WHERE m.delivery_state IN ('accepted', 'cancelled')
      AND o.delivery_state <> 'accepted'
      AND (o.next_attempt_at IS NULL OR o.next_attempt_at <= statement_timestamp())
    ORDER BY o.created_at, o.measurement_id
    LIMIT :limit
    """
)

_OUTCOME_ATTEMPTS = text(
    "SELECT delivery_attempts FROM managed_ingest_outcomes WHERE measurement_id = :measurement_id FOR UPDATE"
)

_RETRY_OUTCOME = text(
    """
    UPDATE managed_ingest_outcomes
    SET delivery_attempts = delivery_attempts + 1,
        last_attempt_at = statement_timestamp(), next_attempt_at = :next_attempt_at
    WHERE measurement_id = :measurement_id AND delivery_state <> 'accepted'
    """
)

_ACCEPT_OUTCOME = text(
    """
    UPDATE managed_ingest_outcomes
    SET delivery_state = 'accepted', delivery_attempts = delivery_attempts + 1,
        last_attempt_at = statement_timestamp(), next_attempt_at = NULL,
        accepted_at = statement_timestamp()
    WHERE measurement_id = :measurement_id AND delivery_state <> 'accepted'
    """
)
