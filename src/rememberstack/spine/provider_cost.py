"""Exact provider dispatch custody for managed v4 processing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from decimal import localcontext
import hashlib
import json
from uuid import UUID
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping

from rememberstack.core.metering import canonical_cost_attestation
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model.metering import ManagedDispatchAuthorization
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ProviderCostAttestation
from rememberstack.model.processing import ClaimedWork
from rememberstack.model.provider_cost import ProviderDispatchDenied
from rememberstack.model.provider_cost import SupplierTariff


def _decimal_text(value: Decimal) -> str:
    if not value:
        return "0"
    plain = format(value, "f")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


_RESULT_FIELDS = ("native_id_digest", "cost_usd", "billable_units", "tariff_digest")


@dataclass(frozen=True, slots=True)
class _ProviderCall:
    """One dispatch slot; its result can survive the worker losing its lease."""

    engine: Engine
    slot_id: UUID
    measurement_id: UUID
    provider: str
    tariff: SupplierTariff | None

    def unbilled(self) -> None:
        """Resolve an explicitly unbilled request."""
        self._resolve(disposition="unbilled")

    def record(
        self, *, native_id: str, cost_usd: Decimal, billable_units: int | None = None
    ) -> None:
        """Keep exact, deduplicated supplier evidence."""
        if (
            not native_id.strip()
            or not cost_usd.is_finite()
            or cost_usd < 0
            or ((self.tariff is None) != (billable_units is None))
            or (billable_units is not None and not 0 <= billable_units < 2**63)
        ):
            raise ProviderDispatchDenied("invalid managed provider accounting")
        if self.tariff is not None and billable_units is not None:
            cost_usd = self.tariff.cost(units=billable_units)
        self._resolve(
            disposition="cost",
            native_id_digest=hashlib.sha256(native_id.encode()).hexdigest(),
            cost_usd=cost_usd.copy_abs(),
            billable_units=billable_units,
        )

    def _resolve(
        self,
        *,
        disposition: str,
        native_id_digest: str | None = None,
        cost_usd: Decimal | None = None,
        billable_units: int | None = None,
    ) -> None:
        values = {
            "slot_id": self.slot_id,
            "provider": self.provider,
            "measurement_id": self.measurement_id,
            "native_id_digest": native_id_digest,
            "cost_usd": cost_usd,
            "billable_units": billable_units,
            "tariff_digest": self.tariff.digest
            if billable_units is not None and self.tariff
            else None,
        }
        with self.engine.begin() as connection:
            _lock_measurement(connection=connection, measurement_id=self.measurement_id)
            current = connection.execute(_SLOT, values).mappings().one()
            if current["disposition"] is not None:
                if all(current[key] == values[key] for key in _RESULT_FIELDS):
                    return
                digest = hashlib.sha256(
                    json.dumps(
                        [
                            native_id_digest,
                            _decimal_text(cost_usd) if cost_usd is not None else None,
                            billable_units,
                            values["tariff_digest"],
                        ],
                        default=str,
                        separators=(",", ":"),
                        ensure_ascii=True,
                    ).encode("ascii")
                ).hexdigest()
                connection.execute(
                    _INSERT_CONFLICT, dict(values, evidence_digest=digest)
                )
                return
            if _has_outcome(connection=connection, measurement_id=self.measurement_id):
                disposition = "late"
            elif native_id_digest is not None:
                connection.execute(_LOCK_NATIVE, values)
                prior = (
                    connection.execute(_NATIVE_COST, values).mappings().one_or_none()
                )
                if prior is not None:
                    disposition = (
                        "duplicate"
                        if all(
                            prior[key] == values[key]
                            for key in (
                                "measurement_id",
                                "cost_usd",
                                "billable_units",
                                "tariff_digest",
                            )
                        )
                        else "conflict"
                    )
            connection.execute(_RESOLVE, dict(values, disposition=disposition))


@dataclass(frozen=True, slots=True)
class ManagedProviderDispatch:
    """The one admitted source and running attempt eligible to open call slots."""

    engine: Engine
    work: ClaimedWork
    version_id: UUID
    measurement_id: UUID | None
    authorization: ManagedDispatchAuthorization | None
    tariffs: tuple[SupplierTariff, ...]

    def issue(self, *, provider: str, model: str, unit: str | None) -> _ProviderCall:
        """Lock the admission, verify current authority, then commit a slot."""
        measurement_id = self.measurement_id
        if measurement_id is None or self.authorization is None:
            raise ProviderDispatchDenied(
                "managed provider dispatch has no admitted measurement"
            )
        tariff = next(
            (
                item
                for item in self.tariffs
                if (item.provider, item.model, item.unit) == (provider, model, unit)
            ),
            None,
        )
        if unit is not None and tariff is None:
            raise ProviderDispatchDenied("managed provider tariff is unqualified")
        slot_id = uuid4()
        with self.engine.begin() as connection:
            row = _lock_measurement(
                connection=connection, measurement_id=measurement_id
            )
            work_source = _work_source_on(connection=connection, work=self.work)
            if (
                work_source is None
                or work_source["target_mismatch"]
                or work_source["measurement_id"] != measurement_id
                or work_source["version_status"] in {"deleted", "failed"}
                or row["deployment_id"] != self.work.deployment_id
                or row["version_id"] != self.version_id
                or row["provider_cost_tariffs"] is None
                or self.tariffs
                != tuple(
                    SupplierTariff.model_validate(item)
                    for item in row["provider_cost_tariffs"]
                )
                or row["delivery_state"] != "accepted"
                or row["v4_dispatch_authorization"] is None
                or ManagedDispatchAuthorization.model_validate(
                    row["v4_dispatch_authorization"]
                )
                != self.authorization
                or self.authorization.dispatch_expires_at
                <= connection.execute(_NOW).scalar_one()
                or _has_outcome(connection=connection, measurement_id=measurement_id)
            ):
                raise ProviderDispatchDenied(
                    "managed provider admission is unavailable"
                )
            running = connection.execute(
                _RUNNING,
                {
                    "deployment_id": self.work.deployment_id,
                    "processing_id": self.work.processing_id,
                    "attempt": self.work.attempt,
                    "target_kind": self.work.target_kind.value,
                    "target_id": self.work.target_id,
                    "stage": self.work.stage.value,
                    "payload": json.dumps(self.work.payload)
                    if self.work.payload is not None
                    else None,
                },
            ).scalar_one_or_none()
            if running is None:
                raise ProviderDispatchDenied("managed provider attempt lost its lease")
            connection.execute(
                _ISSUE,
                {
                    "slot_id": slot_id,
                    "measurement_id": measurement_id,
                    "processing_id": self.work.processing_id,
                    "attempt": self.work.attempt,
                    "provider": provider,
                    "model": model,
                },
            )
        return _ProviderCall(self.engine, slot_id, measurement_id, provider, tariff)


def dispatch_for_work(
    *, engine: Engine, work: ClaimedWork, enabled: bool = True
) -> ManagedProviderDispatch | None:
    """Resolve source ownership from persisted targets, never from a time window."""
    with engine.connect() as connection:
        source = _work_source_on(connection=connection, work=work)
    if source is None:
        return None
    tariffs = source["provider_cost_tariffs"]
    if not enabled:
        if tariffs is not None:
            raise ProviderDispatchDenied(
                "managed provider evidence worker configuration changed"
            )
        return None
    if source["target_mismatch"]:
        raise ProviderDispatchDenied(
            "managed provider work source does not match its target"
        )
    raw_authorization = source["v4_dispatch_authorization"]
    authorization = (
        ManagedDispatchAuthorization.model_validate(raw_authorization)
        if raw_authorization is not None
        else None
    )
    if authorization is not None:
        measurement = ManagedIngestMeasurementV4.model_validate(
            source["v4_measurement"]
        )
        if (
            authorization.measurement_digest != v4_receipt_digest(receipt=measurement)
            or source["outcome"] is not None
            or source["version_status"] in {"deleted", "failed"}
            or authorization.dispatch_expires_at <= source["checked_at"]
        ):
            raise ProviderDispatchDenied(
                "managed provider work is outside its admitted quote"
            )
        if tariffs is None:
            # Historically admitted work cannot attest its earlier dispatches.
            return None
    elif source["delivery_state"] == "accepted" and source["v4_measurement"] is None:
        return None
    return ManagedProviderDispatch(
        engine=engine,
        work=work,
        version_id=source["version_id"],
        measurement_id=source["measurement_id"],
        authorization=authorization,
        tariffs=tuple(SupplierTariff.model_validate(item) for item in (tariffs or ())),
    )


def _work_source_on(*, connection: Connection, work: ClaimedWork) -> RowMapping | None:
    return (
        connection.execute(
            _SOURCE,
            {
                "deployment_id": work.deployment_id,
                "target_kind": work.target_kind.value,
                "target_id": work.target_id,
                "stage": work.stage.value,
                "representation_id": (work.payload or {}).get("representation_id"),
                "claimed_version": (work.payload or {}).get("version_id"),
            },
        )
        .mappings()
        .one_or_none()
    )


def application_source_on(
    *, connection: Connection, deployment_id: UUID, application_id: UUID
) -> UUID | None:
    """Resolve the current incoming application membership before it is retired."""
    versions = (
        connection.execute(
            _APPLICATION_VERSIONS,
            {"deployment_id": deployment_id, "application_id": application_id},
        )
        .scalars()
        .all()
    )
    return versions[0] if len(versions) == 1 else None


def bind_projection_source_on(
    *, connection: Connection, deployment_id: UUID, application_id: UUID
) -> None:
    """Keep the incoming source binding with the queued application projection."""
    version_id = application_source_on(
        connection=connection,
        deployment_id=deployment_id,
        application_id=application_id,
    )
    if version_id is not None:
        connection.execute(
            _BIND_PROJECTION,
            {
                "version_id": version_id,
                "deployment_id": deployment_id,
                "application_id": application_id,
            },
        )


def provider_projections_on(
    *, connection: Connection, deployment_id: UUID, measurement_id: UUID
) -> str:
    """Keep a source open until its admitted fact projection attempts finish."""
    return connection.execute(
        _PROJECTION_STATE,
        {"deployment_id": deployment_id, "measurement_id": measurement_id},
    ).scalar_one()


def seal_provider_cost_on(
    *,
    connection: Connection,
    measurement: ManagedIngestMeasurementV4,
    authorization: ManagedDispatchAuthorization,
    outcome: ManagedDocumentVersionOutcomeV4,
) -> None:
    """Seal once with the terminal receipt, under the same lock as slot issuance."""
    measurement_id = measurement.measurement_id
    rows = (
        connection.execute(_CLOSED_ROWS, {"measurement_id": measurement_id})
        .mappings()
        .all()
    )
    reason = None
    if outcome.outcome == "failed":
        reason = "source_failed"
    elif (
        provider_projections_on(
            connection=connection,
            deployment_id=measurement.deployment_id,
            measurement_id=measurement_id,
        )
        != "complete"
    ):
        reason = "provider_projection_incomplete"
    elif any(
        row["disposition"] not in {"cost", "unbilled", "duplicate"} for row in rows
    ):
        reason = "unresolved_or_conflicting_call"
    elif connection.execute(
        _HAS_CONFLICT, {"measurement_id": measurement_id}
    ).scalar_one():
        reason = "unresolved_or_conflicting_call"
    if reason is not None:
        connection.execute(
            _CLOSE_REASON, {"measurement_id": measurement_id, "reason": reason}
        )
        return
    charged = [row for row in rows if row["disposition"] == "cost"]
    with localcontext(prec=90):
        total = sum((row["cost_usd"] for row in charged), Decimal(0))
    ledger_bytes = json.dumps(
        [
            dict(
                row,
                cost_usd=_decimal_text(row["cost_usd"])
                if row["cost_usd"] is not None
                else None,
            )
            for row in rows
        ],
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
        default=str,
    ).encode("ascii")
    assert outcome.document_version_id is not None
    try:
        evidence = ProviderCostAttestation(
            org_id=measurement.org_id,
            project_id=measurement.project_id,
            deployment_id=measurement.deployment_id,
            measurement_id=measurement_id,
            measurement_digest=authorization.measurement_digest,
            ingest_attempt_id=measurement.ingest_attempt_id,
            quote_id=authorization.quote_id,
            quote_digest=authorization.quote_digest,
            document_version_id=outcome.document_version_id,
            outcome_digest=v4_receipt_digest(receipt=outcome),
            call_count=len(charged),
            provider_cost_usd=_decimal_text(total),
            supplier_tariff_digests=tuple(
                sorted(
                    {
                        row["tariff_digest"]
                        for row in charged
                        if row["tariff_digest"] is not None
                    }
                )
            ),
            ledger_digest=hashlib.sha256(ledger_bytes).hexdigest(),
        )
    except ValidationError:
        connection.execute(
            _CLOSE_REASON,
            {"measurement_id": measurement_id, "reason": "proof_outside_wire_bounds"},
        )
        return
    connection.execute(
        _INSERT_PROOF,
        {
            "measurement_id": measurement_id,
            "body": canonical_cost_attestation(evidence=evidence),
        },
    )


def _lock_measurement(*, connection: Connection, measurement_id: UUID) -> RowMapping:
    return (
        connection.execute(_MEASUREMENT, {"measurement_id": measurement_id})
        .mappings()
        .one()
    )


def _has_outcome(*, connection: Connection, measurement_id: UUID) -> bool:
    return bool(
        connection.execute(
            _HAS_OUTCOME, {"measurement_id": measurement_id}
        ).scalar_one()
    )


_NOW = text("SELECT clock_timestamp()")
_MEASUREMENT = text("""
    SELECT deployment_id, version_id, delivery_state,
           v4_dispatch_authorization, provider_cost_tariffs
    FROM managed_ingest_measurements WHERE measurement_id = :measurement_id FOR UPDATE
""")
_HAS_OUTCOME = text("""
    SELECT EXISTS (SELECT 1 FROM managed_ingest_outcomes WHERE measurement_id = :measurement_id)
""")
_RUNNING = text("""
    SELECT 1 FROM processing_state
    WHERE deployment_id = :deployment_id AND processing_id = :processing_id
      AND status = 'running' AND attempts = :attempt AND lease_until > clock_timestamp()
      AND target_kind::text = :target_kind AND target_id = :target_id AND stage::text = :stage
      AND payload IS NOT DISTINCT FROM CAST(:payload AS jsonb)
    FOR SHARE
""")
_ISSUE = text("""
    INSERT INTO managed_provider_calls
      (slot_id, measurement_id, processing_id, attempt, provider, model)
    VALUES (:slot_id, :measurement_id, :processing_id, :attempt, :provider, :model)
""")
_SLOT = text("""
    SELECT disposition, native_id_digest, cost_usd, billable_units, tariff_digest
    FROM managed_provider_calls WHERE slot_id = :slot_id
""")
_LOCK_NATIVE = text("""
    SELECT pg_advisory_xact_lock(hashtextextended(:provider || ':' || :native_id_digest, 0))
""")
_NATIVE_COST = text("""
    SELECT measurement_id, cost_usd, billable_units, tariff_digest
    FROM managed_provider_calls
    WHERE provider = :provider AND native_id_digest = :native_id_digest
      AND disposition = 'cost'
""")
_RESOLVE = text("""
    UPDATE managed_provider_calls
    SET disposition = :disposition, native_id_digest = :native_id_digest, cost_usd = :cost_usd,
        billable_units = :billable_units, tariff_digest = :tariff_digest
    WHERE slot_id = :slot_id
""")
_INSERT_CONFLICT = text("""
    INSERT INTO managed_provider_cost_conflicts
      (slot_id, evidence_digest, native_id_digest, cost_usd, billable_units, tariff_digest)
    VALUES (:slot_id, :evidence_digest, :native_id_digest, :cost_usd, :billable_units, :tariff_digest)
    ON CONFLICT DO NOTHING
""")
_HAS_CONFLICT = text("""
    SELECT EXISTS (
      SELECT 1 FROM managed_provider_calls call
      JOIN managed_provider_cost_conflicts conflict USING (slot_id)
      WHERE call.measurement_id = :measurement_id
    )
""")
_CLOSED_ROWS = text("""
    SELECT slot_id, processing_id, attempt, provider, model, disposition, native_id_digest,
           cost_usd, billable_units, tariff_digest
    FROM managed_provider_calls WHERE measurement_id = :measurement_id
    ORDER BY slot_id
""")
_CLOSE_REASON = text("""
    UPDATE managed_ingest_measurements SET provider_cost_close_reason = :reason
    WHERE measurement_id = :measurement_id
""")
_APPLICATION_VERSIONS = text("""
    SELECT DISTINCT version_id FROM normalize_observation_staging
    WHERE deployment_id = :deployment_id AND application_id = :application_id
    LIMIT 2
""")
_BIND_PROJECTION = text("""
    INSERT INTO managed_provider_projection_sources (application_id, measurement_id)
    SELECT :application_id, measurement_id
    FROM managed_ingest_measurements
    WHERE deployment_id = :deployment_id AND version_id = :version_id
      AND delivery_state = 'accepted' AND provider_cost_tariffs IS NOT NULL
    ON CONFLICT (application_id) DO NOTHING
""")
_PROJECTION_STATE = text("""
    SELECT CASE
        WHEN bool_or(work.status = 'dead_letter') THEN 'failed'
        WHEN bool_or(work.status IS NULL OR work.status NOT IN ('succeeded', 'skipped'))
            THEN 'pending'
        ELSE 'complete' END
    FROM managed_provider_projection_sources source
    LEFT JOIN processing_state work
      ON work.deployment_id = :deployment_id
      AND work.target_kind = 'fact_application' AND work.target_id = source.application_id
      AND work.stage = 'label_relation'
    WHERE source.measurement_id = :measurement_id
""")
_INSERT_PROOF = text("""
    INSERT INTO managed_provider_cost_attestations (measurement_id, body)
    VALUES (:measurement_id, :body)
""")
_SOURCE = text("""
    WITH owned AS (
        SELECT v.version_id
        FROM document_versions v
        WHERE :target_kind = 'document_version'
          AND :stage IN ('convert', 'structure', 'chunk', 'embed_chunk', 'extract_claims',
              'ground_claims', 'embed_claim', 'normalize_relations',
              'adjudicate_supersession', 'reconcile', 'label_relation')
          AND v.deployment_id = :deployment_id AND v.version_id = :target_id
        UNION
        SELECT c.version_id
        FROM chunks c
        WHERE :target_kind = 'chunk'
          AND c.deployment_id = :deployment_id AND c.chunk_id = :target_id
        UNION
        SELECT c.version_id
        FROM chunks c JOIN chunk_claims cc USING (deployment_id, chunk_id)
        WHERE :target_kind = 'claim' AND :stage = 'normalize_relations'
          AND cc.deployment_id = :deployment_id AND cc.claim_id = :target_id
          AND c.representation_id = CAST(:representation_id AS uuid)
        UNION
        SELECT u.version_id
        FROM obs_flush_entity_units u
        WHERE :target_kind = 'entity' AND :stage = 'adjudicate_observations'
          AND u.deployment_id = :deployment_id AND u.unit_id = :target_id
        UNION
        SELECT m.version_id
        FROM managed_provider_projection_sources projected
        JOIN managed_ingest_measurements m USING (measurement_id)
        WHERE :target_kind = 'fact_application' AND :stage = 'label_relation'
          AND m.deployment_id = :deployment_id AND projected.application_id = :target_id
    )
    SELECT owned.version_id, m.measurement_id, m.v4_measurement, m.v4_dispatch_authorization,
           m.provider_cost_tariffs, m.delivery_state, o.outcome, clock_timestamp() AS checked_at,
           v.status::text AS version_status,
           ((CAST(:claimed_version AS uuid) IS NOT NULL AND
             CAST(:claimed_version AS uuid) <> owned.version_id)
            OR (CAST(:representation_id AS uuid) IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM document_representations r
              WHERE r.deployment_id = :deployment_id AND r.version_id = owned.version_id
                AND r.representation_id = CAST(:representation_id AS uuid)
            ))) AS target_mismatch
    FROM owned
    JOIN document_versions v ON v.deployment_id = :deployment_id AND v.version_id = owned.version_id
    LEFT JOIN managed_ingest_measurements m
      ON m.deployment_id = :deployment_id AND m.version_id = owned.version_id
    LEFT JOIN managed_ingest_outcomes o USING (measurement_id)
""")
