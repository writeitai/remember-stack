"""Exact provider dispatch custody for managed v4 processing."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from typing import Any
from uuid import UUID
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine
from sqlalchemy.engine import RowMapping

from rememberstack.core.metering import canonical_cost_attestation
from rememberstack.core.metering import v4_receipt_digest
from rememberstack.model import WorkNotRunningError
from rememberstack.model.client import ProcessingLayer
from rememberstack.model.metering import ManagedDispatchAuthorization
from rememberstack.model.metering import ManagedDocumentVersionOutcomeV4
from rememberstack.model.metering import ManagedIngestMeasurementV4
from rememberstack.model.metering import ProviderCostAttestation
from rememberstack.model.processing import ClaimedWork
from rememberstack.model.processing_layers import processing_stage_layer
from rememberstack.model.processing_layers import profile_layers
from rememberstack.model.provider_cost import bind_provider_dispatch
from rememberstack.model.provider_cost import current_provider_dispatch
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from rememberstack.model.provider_cost import ProviderDispatchDenied
from rememberstack.model.provider_cost import SupplierTariff
from rememberstack.model.queue import PipelineStage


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
        self,
        *,
        native_id: str,
        cost_usd: Decimal,
        billable_units: int | None = None,
        serving_model: str | None = None,
    ) -> None:
        """Keep exact, deduplicated supplier evidence."""
        if (
            not native_id.strip()
            or not cost_usd.is_finite()
            or cost_usd < 0
            or ((self.tariff is None) != (billable_units is None))
            or (billable_units is not None and not 0 <= billable_units < 2**63)
        ):
            raise ProviderCostEvidenceRejected("invalid managed provider accounting")
        if self.tariff is not None and billable_units is not None:
            if serving_model != (self.tariff.serving_model or self.tariff.model):
                raise ProviderCostEvidenceRejected(
                    "managed provider tariff does not match the serving model"
                )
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
            admission = _lock_measurement(
                connection=connection, measurement_id=self.measurement_id
            )
            current = connection.execute(_SLOT, values).mappings().one()
            if current["disposition"] is not None:
                if all(current[key] == values[key] for key in _RESULT_FIELDS):
                    return
                if native_id_digest is not None:
                    connection.execute(_LOCK_NATIVE, values)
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
            if admission["provider_cost_closed_at"] is not None:
                disposition = "late"
            if native_id_digest is not None:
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
    dispatch_profile: str | None
    chargeable: bool = True

    def issue(self, *, provider: str, model: str, unit: str | None) -> _ProviderCall:
        if not self.chargeable:
            raise ProviderDispatchDenied("shared projection requires operator custody")
        call = self._issue(
            provider=provider, model=model, unit=unit, application_id=None
        )
        assert call is not None
        return call

    def _issue(
        self,
        *,
        provider: str,
        model: str,
        unit: str | None,
        application_id: UUID | None,
        operator: bool = False,
    ) -> _ProviderCall | None:
        """Lock the admission and live attempt before committing a physical call."""
        measurement_id = self.measurement_id
        if measurement_id is None or self.authorization is None:
            raise ProviderDispatchDenied(
                "managed provider dispatch has no admitted measurement"
            )
        slot_id = uuid4()
        with self.engine.begin() as connection:
            source = _work_source_on(connection=connection, work=self.work)
            _require_same_projection_authority(scope=self, source=source)
            if source is None or source["measurement_id"] != measurement_id:
                raise ProviderDispatchDenied(
                    "managed provider admission is unavailable"
                )
            _require_running_on(connection=connection, work=self.work)
            application_versions = (
                _require_application_on(
                    connection=connection, scope=self, application_id=application_id
                )
                if application_id is not None
                else ()
            )
            row = _lock_measurement(
                connection=connection, measurement_id=measurement_id
            )
            source = _work_source_on(connection=connection, work=self.work)
            _require_same_projection_authority(scope=self, source=source)
            if (
                source is None
                or source["target_mismatch"]
                or source["measurement_id"] != measurement_id
                or source["version_status"] in {"deleted", "failed"}
                or row["deployment_id"] != self.work.deployment_id
                or row["version_id"] != self.version_id
                or row["provider_cost_tariffs"] is None
                or row["provider_dispatch_profile"] != self.dispatch_profile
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
                or not _allows_dispatch(source=source, work=self.work)
            ):
                raise ProviderDispatchDenied(
                    "managed provider admission is unavailable"
                )
            status = lock_source_status_on(
                connection=connection,
                deployment_id=self.work.deployment_id,
                version_id=self.version_id,
            )
            if status is None:
                raise SourceAuthorityBusy(
                    "managed provider source authority is being updated"
                )
            if status in {"deleted", "failed"}:
                raise ProviderDispatchDenied(
                    "managed provider admission is unavailable"
                )
            if not _profile_allows_stage(
                processing_profile_id=source["processing_profile_id"],
                stage=self.work.stage,
            ):
                raise ProviderDispatchDenied(
                    "managed provider stage is outside the admitted processing profile"
                )
            now = _require_running_on(connection=connection, work=self.work)
            if (
                self.work.target_kind.value == "fact_application"
                and self.authorization.dispatch_expires_at <= now
            ):
                _require_same_projection_authority(
                    scope=self,
                    source=_work_source_on(connection=connection, work=self.work),
                )
            _require_current_quotes(
                scope=self, application_versions=application_versions, now=now
            )
            if (
                operator
                or not self.chargeable
                or (application_id is not None and len(application_versions) != 1)
            ):
                return None
            admission = application_versions[0] if application_versions else row
            if admission["provider_cost_tariffs"] is None:
                # The exact incoming application belongs to a historical v4 admission.
                return None
            tariff = next(
                (
                    candidate
                    for candidate in (
                        SupplierTariff.model_validate(item)
                        for item in admission["provider_cost_tariffs"]
                    )
                    if (candidate.provider, candidate.model, candidate.unit)
                    == (provider, model, unit)
                ),
                None,
            )
            if unit is not None and tariff is None:
                raise ProviderDispatchDenied("managed provider tariff is unqualified")
            issued_measurement_id = admission["measurement_id"]
            connection.execute(
                _ISSUE,
                {
                    "slot_id": slot_id,
                    "measurement_id": issued_measurement_id,
                    "processing_id": self.work.processing_id,
                    "attempt": self.work.attempt,
                    "provider": provider,
                    "model": model,
                    "application_id": application_id,
                },
            )
        return _ProviderCall(
            self.engine, slot_id, issued_measurement_id, provider, tariff
        )


@dataclass(frozen=True, slots=True)
class _ApplicationDispatch:
    """Bind one physical model call to the current incoming application membership."""

    parent: ManagedProviderDispatch
    application_id: UUID

    @property
    def version_id(self) -> UUID:
        return self.parent.version_id

    def issue(
        self, *, provider: str, model: str, unit: str | None
    ) -> _ProviderCall | None:
        return self.parent._issue(
            provider=provider,
            model=model,
            unit=unit,
            application_id=self.application_id,
        )


@dataclass(frozen=True, slots=True)
class _OperatorDispatch:
    """Retain the quote and lease guard for a shared profile refresh."""

    parent: ManagedProviderDispatch

    @property
    def version_id(self) -> UUID:
        return self.parent.version_id

    def issue(self, *, provider: str, model: str, unit: str | None) -> None:
        self.parent._issue(
            provider=provider,
            model=model,
            unit=unit,
            application_id=None,
            operator=True,
        )


def has_chargeable_projection() -> bool:
    """A managed projection may be protected by a quote at operator expense."""
    scope = current_provider_dispatch()
    return isinstance(scope, ManagedProviderDispatch) and scope.chargeable


@contextmanager
def operator_provider_work() -> Iterator[None]:
    """Record shared work on the existing operator ledger under an active quote."""
    scope = current_provider_dispatch()
    if isinstance(scope, ManagedProviderDispatch):
        with bind_provider_dispatch(scope=_OperatorDispatch(parent=scope)):
            yield
    else:
        yield


def _require_same_projection_authority(
    *, scope: ManagedProviderDispatch, source: RowMapping | None
) -> None:
    if (
        source is not None
        and scope.work.target_kind.value == "fact_application"
        and source["measurement_id"] != scope.measurement_id
        and source["dispatch_expires_at"] is not None
        and source["dispatch_expires_at"] > source["checked_at"]
        and source["delivery_state"] == "accepted"
        and source["version_status"] not in {"failed", "deleted"}
        and source["provider_dispatch_profile"] == scope.dispatch_profile
        and _allows_dispatch(source=source, work=scope.work)
    ):
        raise ProjectionAuthorityChanged("shared projection authority changed")


class ProjectionAuthorityChanged(RuntimeError):
    """Retry a projection against its newly selected source admission."""


class SourceAuthorityBusy(RuntimeError):
    """Retry after the source or lineage releases its lifecycle locks."""


class ApplicationQuoteEnded(ProviderDispatchDenied):
    """A selected application must leave the eligible stream before another is chosen."""


def require_current_provider_quote() -> None:
    """Refuse an entity unit whose own quote expired while it drained the stream."""
    scope = current_provider_dispatch()
    if isinstance(scope, ManagedProviderDispatch) and scope.authorization is not None:
        with scope.engine.connect() as connection:
            _require_current_quotes(
                scope=scope,
                application_versions=(),
                now=connection.execute(_NOW).scalar_one(),
            )


def _require_current_quotes(
    *,
    scope: ManagedProviderDispatch,
    application_versions: tuple[RowMapping, ...],
    now: datetime,
) -> None:
    if scope.authorization is None or scope.authorization.dispatch_expires_at <= now:
        raise ProviderDispatchDenied("managed provider dispatch quote expired")
    for version in application_versions:
        if version["provider_cost_tariffs"] is None:
            continue
        authorization = ManagedDispatchAuthorization.model_validate(
            version["v4_dispatch_authorization"]
        )
        if authorization.dispatch_expires_at <= now:
            if version["version_id"] == scope.version_id:
                raise ProviderDispatchDenied("managed provider dispatch quote expired")
            raise ApplicationQuoteEnded(
                "incoming application is outside an admitted quote"
            )


@contextmanager
def attribute_application(*, application_id: UUID) -> Iterator[None]:
    """Carry the incoming application to Jev and Luna transport boundaries."""
    scope = current_provider_dispatch()
    if isinstance(scope, ManagedProviderDispatch):
        with bind_provider_dispatch(
            scope=_ApplicationDispatch(parent=scope, application_id=application_id)
        ):
            yield
    else:
        yield


def lock_managed_application_stream_on(
    *, connection: Connection, deployment_id: UUID
) -> None:
    """Order membership retirement before any affected work or application locks."""
    connection.execute(
        _LOCK_MANAGED_APPLICATION_STREAM, {"deployment_id": deployment_id}
    )


def lock_application_attempt_on(*, connection: Connection) -> None:
    """Hold the active observation attempt before touching application rows."""
    scope = current_provider_dispatch()
    if isinstance(scope, ManagedProviderDispatch):
        lock_managed_application_stream_on(
            connection=connection, deployment_id=scope.work.deployment_id
        )
        _require_running_on(connection=connection, work=scope.work)


def require_application_authority_on(
    *, connection: Connection, application_id: UUID
) -> None:
    """Hold the incoming source authorities through the fact publication transaction."""
    scope = current_provider_dispatch()
    if isinstance(scope, ManagedProviderDispatch):
        _require_running_on(connection=connection, work=scope.work)
        versions = _require_application_on(
            connection=connection, scope=scope, application_id=application_id
        )
        now = _require_running_on(connection=connection, work=scope.work)
        _require_current_quotes(scope=scope, application_versions=versions, now=now)


def _require_application_on(
    *, connection: Connection, scope: ManagedProviderDispatch, application_id: UUID
) -> tuple[RowMapping, ...]:
    # New memberships take a foreign-key lock on the application row.
    # Hold the row through issuer validation and result publication.
    if (
        connection.execute(
            _LOCK_APPLICATION,
            {
                "deployment_id": scope.work.deployment_id,
                "application_id": application_id,
            },
        ).scalar_one_or_none()
        is None
    ):
        raise ApplicationQuoteEnded("incoming application was already retired")
    versions = _application_versions_on(
        connection=connection,
        deployment_id=scope.work.deployment_id,
        application_id=application_id,
    )
    if not versions:
        raise ApplicationQuoteEnded("incoming application lacks an admitted source")
    guarded = sorted(set((*versions, scope.version_id)))
    rows = (
        connection.execute(
            _LOCK_APPLICATION_MEASUREMENTS,
            {"deployment_id": scope.work.deployment_id, "versions": guarded},
        )
        .mappings()
        .all()
    )
    now = connection.execute(_NOW).scalar_one()
    available = {row["version_id"] for row in rows}
    if scope.version_id not in available:
        raise ProviderDispatchDenied("managed application lacks its worker admission")
    if available != set(guarded):
        raise ApplicationQuoteEnded("incoming application lacks an admitted source")
    for row in rows:
        status = lock_source_status_on(
            connection=connection,
            deployment_id=scope.work.deployment_id,
            version_id=row["version_id"],
        )
        if status is None:
            raise SourceAuthorityBusy(
                "managed application source authority is being updated"
            )
        unavailable = row["delivery_state"] != "accepted" or status in {
            "deleted",
            "failed",
        }
        if row["provider_cost_tariffs"] is None:
            # Historical memberships can still do operator work after their receipt.
            if unavailable:
                raise ApplicationQuoteEnded(
                    "incoming historical application is unavailable"
                )
            continue
        raw_authorization = row["v4_dispatch_authorization"]
        authorization = (
            ManagedDispatchAuthorization.model_validate(raw_authorization)
            if raw_authorization is not None
            else None
        )
        if (
            unavailable
            or authorization is None
            or authorization.dispatch_expires_at <= now
            or not _profile_allows_stage(
                processing_profile_id=row["processing_profile_id"],
                stage=PipelineStage.ADJUDICATE_OBSERVATIONS,
            )
            or row["provider_cost_closed_at"] is not None
            or _has_outcome(connection=connection, measurement_id=row["measurement_id"])
        ):
            if row["version_id"] != scope.version_id:
                raise ApplicationQuoteEnded(
                    "incoming application is outside an admitted quote"
                )
            raise ProviderDispatchDenied(
                "managed application is outside an admitted quote"
            )
        measurement = ManagedIngestMeasurementV4.model_validate(row["v4_measurement"])
        if (
            authorization.measurement_digest != v4_receipt_digest(receipt=measurement)
            or row["provider_dispatch_profile"] != scope.dispatch_profile
        ):
            raise ProviderDispatchDenied(
                "managed application admission does not match the quote"
            )
    return tuple(row for row in rows if row["version_id"] in versions)


def lock_source_status_on(
    *, connection: Connection, deployment_id: UUID, version_id: UUID
) -> str | None:
    """Hold the source and lineage through dispatch or a terminal outcome."""
    return connection.execute(
        _LOCK_SOURCE_STATUS, {"deployment_id": deployment_id, "version_id": version_id}
    ).scalar_one_or_none()


def _require_running_on(*, connection: Connection, work: ClaimedWork) -> datetime:
    running = connection.execute(
        _RUNNING,
        {
            "deployment_id": work.deployment_id,
            "processing_id": work.processing_id,
            "attempt": work.attempt,
            "target_kind": work.target_kind.value,
            "target_id": work.target_id,
            "stage": work.stage.value,
            "payload": json.dumps(work.payload),
        },
    ).scalar_one_or_none()
    now = connection.execute(_NOW).scalar_one()
    if running is None or running <= now:
        raise WorkNotRunningError("managed provider attempt lost its lease")
    return now


def dispatch_for_work(
    *,
    engine: Engine,
    work: ClaimedWork,
    enabled: bool = True,
    dispatch_profile: str | None = None,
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
    if tariffs is None and source["measurement_id"] is not None:
        # Keep historically admitted jobs on their previous dispatch path.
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
            or not _allows_dispatch(source=source, work=work)
            or source["version_status"] in {"deleted", "failed"}
            or authorization.dispatch_expires_at <= source["checked_at"]
            or source["provider_dispatch_profile"] != dispatch_profile
        ):
            raise ProviderDispatchDenied(
                "managed provider work is outside its admitted quote"
            )
        if not _profile_allows_stage(
            processing_profile_id=source["processing_profile_id"], stage=work.stage
        ):
            raise ProviderDispatchDenied(
                "managed provider stage is outside the admitted processing profile"
            )
    elif work.stage.value != "convert" and (
        source["measurement_id"] is not None
        or source["representation_route"] not in {None, "card"}
    ):
        raise ProviderDispatchDenied("managed source has no approved processing quote")
    return ManagedProviderDispatch(
        engine=engine,
        work=work,
        version_id=source["version_id"],
        measurement_id=source["measurement_id"],
        authorization=authorization,
        tariffs=tuple(SupplierTariff.model_validate(item) for item in (tariffs or ())),
        dispatch_profile=dispatch_profile,
        chargeable=source["chargeable"],
    )


def _profile_allows_stage(*, processing_profile_id: str, stage: PipelineStage) -> bool:
    layers = profile_layers(processing_profile_id=processing_profile_id)
    return (
        processing_stage_layer(
            stage=stage, facts_expected=ProcessingLayer.FACTS in layers
        )
        in layers
    )


def _allows_dispatch(*, source: RowMapping, work: ClaimedWork) -> bool:
    if source["provider_cost_closed_at"] is not None:
        return False
    return source["outcome"] is None or (
        source["outcome"] == "succeeded"
        and work.target_kind.value == "fact_application"
        and work.stage.value == "label_relation"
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


def _application_versions_on(
    *, connection: Connection, deployment_id: UUID, application_id: UUID
) -> tuple[UUID, ...]:
    """Resolve the current incoming application membership before it is retired."""
    versions = (
        connection.execute(
            _APPLICATION_VERSIONS,
            {"deployment_id": deployment_id, "application_id": application_id},
        )
        .scalars()
        .all()
    )
    return tuple(versions)


def lock_projection_dependencies_on(
    *, connection: Connection, deployment_id: UUID
) -> None:
    """Fence enrollment of projection prerequisites against ordinary terminal receipts."""
    connection.execute(_LOCK_PROJECTION_DEPENDENCIES, {"deployment_id": deployment_id})


def bind_projection_source_on(
    *, connection: Connection, deployment_id: UUID, application_id: UUID
) -> None:
    """Keep all admitted source prerequisites, with at most one billable owner."""
    versions = _application_versions_on(
        connection=connection,
        deployment_id=deployment_id,
        application_id=application_id,
    )
    if versions:
        lock_projection_dependencies_on(
            connection=connection, deployment_id=deployment_id
        )
        connection.execute(
            _BIND_PROJECTION,
            {
                "deployment_id": deployment_id,
                "application_id": application_id,
                "version_ids": list(versions),
                "chargeable": len(versions) == 1,
            },
        )

        connection.execute(
            _BIND_NEW_ASSERTION_SUPPORT,
            {"deployment_id": deployment_id, "application_id": application_id},
        )


def fact_projection_lock_keys(
    *,
    deployment_id: UUID,
    relation_ids: tuple[UUID, ...],
    observation_ids: tuple[UUID, ...],
) -> list[str]:
    """Take shared projection/mutation locks in a stable fact order."""
    return sorted(
        {f"{deployment_id}:label-fact:relation:{item}" for item in relation_ids}
        | {f"{deployment_id}:label-fact:observation:{item}" for item in observation_ids}
    )


def lock_fact_projection_inputs_on(
    *, connection: Connection, deployment_id: UUID, snapshot: dict[str, Any]
) -> None:
    """Prevent replacement of prepared fact revisions during a paid projection."""
    fact_ids = tuple(UUID(str(fact["fact_id"])) for fact in snapshot["facts"])
    if (
        fact_ids
        and connection.execute(
            _HAS_PROJECTION_CUSTODY, {"deployment_id": deployment_id}
        ).scalar_one()
    ):
        for key in fact_projection_lock_keys(
            deployment_id=deployment_id,
            relation_ids=fact_ids if snapshot["kind"] == "relation" else (),
            observation_ids=fact_ids if snapshot["kind"] == "observation" else (),
        ):
            connection.execute(_LOCK_FACT_PROJECTION, {"key": key})


def bind_projection_facts_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    application_id: UUID,
    kind: str,
    fact_ids: tuple[UUID, ...],
) -> None:
    """Track projection revisions, including operator repairs in managed deployments."""
    if not fact_ids:
        return
    params = {
        "deployment_id": deployment_id,
        "application_id": application_id,
        "kind": kind,
        "fact_ids": list(fact_ids),
    }
    if (
        not isinstance(current_provider_dispatch(), ManagedProviderDispatch)
        and not connection.execute(
            _HAS_PROJECTION_CUSTODY, {"deployment_id": deployment_id}
        ).scalar_one()
    ):
        return
    lock_projection_dependencies_on(connection=connection, deployment_id=deployment_id)
    connection.execute(_FOLLOW_REPLACED_PROJECTIONS, params)
    table = "relations" if kind == "relation" else "observations"
    connection.execute(
        text(f"""
            INSERT INTO managed_provider_projection_facts (
                deployment_id, kind, fact_id, application_id, revision_digest
            )
            SELECT fact.deployment_id, :kind, fact.{kind}_id, :application_id,
                   {FACT_PROJECTION_REVISION}
            FROM {table} fact
            WHERE fact.deployment_id=:deployment_id AND fact.{kind}_id=ANY(:fact_ids)
            ON CONFLICT (deployment_id, kind, fact_id) DO UPDATE SET
                application_id=EXCLUDED.application_id, revision_digest=EXCLUDED.revision_digest
        """),
        params,
    )


def register_reused_projection_dependencies_on(
    *,
    connection: Connection,
    deployment_id: UUID,
    version_ids: list[UUID],
    normalizer_version: str,
) -> None:
    """Enroll reused fact revisions after all sibling staging writes."""
    parameters = {
        "deployment_id": deployment_id,
        "version_ids": version_ids,
        "normalizer_version": normalizer_version,
    }
    if (
        not version_ids
        or not connection.execute(_HAS_REUSED_PROJECTION_FACTS, parameters).scalar_one()
    ):
        return
    lock_projection_dependencies_on(connection=connection, deployment_id=deployment_id)
    connection.execute(_BIND_REUSED_PROJECTIONS, parameters)


def managed_projection_statuses_on(
    *, connection: Connection, deployment_id: UUID, version_ids: tuple[UUID, ...]
) -> dict[UUID, RowMapping]:
    """Read the exact version's application projection prerequisites for readiness."""
    return {
        row["version_id"]: row
        for row in connection.execute(
            _VERSION_PROJECTION_STATES,
            {"deployment_id": deployment_id, "version_ids": list(version_ids)},
        ).mappings()
    }


def provider_projections_on(
    *, connection: Connection, deployment_id: UUID, measurement_id: UUID
) -> tuple[str, datetime | None]:
    """Read the exact managed fact projection status and completion boundary."""
    row = (
        connection.execute(
            _PROJECTION_STATE,
            {"deployment_id": deployment_id, "measurement_id": measurement_id},
        )
        .mappings()
        .one()
    )
    return row["status"], row["finished_at"]


def close_ready_provider_costs(*, engine: Engine, limit: int) -> None:
    """Seal after remaining source-bound projections finish, independently of v4."""
    with engine.begin() as connection:
        rows = connection.execute(_DUE_COST_CLOSE, {"limit": limit}).mappings().all()
        for row in rows:
            seal_provider_cost_on(
                connection=connection,
                measurement=ManagedIngestMeasurementV4.model_validate(
                    row["v4_measurement"]
                ),
                authorization=ManagedDispatchAuthorization.model_validate(
                    row["v4_dispatch_authorization"]
                ),
                outcome=ManagedDocumentVersionOutcomeV4.model_validate(
                    row["v4_outcome"]
                ),
            )


def seal_provider_cost_on(
    *,
    connection: Connection,
    measurement: ManagedIngestMeasurementV4,
    authorization: ManagedDispatchAuthorization,
    outcome: ManagedDocumentVersionOutcomeV4,
) -> None:
    """Seal once with the terminal receipt, under the same lock as slot issuance."""
    measurement_id = measurement.measurement_id
    projections = "failed"
    if outcome.outcome == "succeeded":
        projections, _ = provider_projections_on(
            connection=connection,
            deployment_id=measurement.deployment_id,
            measurement_id=measurement_id,
        )
    if projections == "pending":
        return
    rows = (
        connection.execute(_CLOSED_ROWS, {"measurement_id": measurement_id})
        .mappings()
        .all()
    )
    reason = None
    if outcome.outcome == "failed":
        reason = "source_failed"
    elif projections != "complete":
        reason = "provider_projection_incomplete"
    elif any(
        row["disposition"] not in {"cost", "unbilled", "duplicate"} for row in rows
    ):
        reason = "unresolved_or_conflicting_call"
    else:
        # A conflicting report may own a different measurement lock. Serialize
        # its native identity with certification of this source.
        connection.execute(
            _LOCK_CLOSED_NATIVE_IDENTITIES, {"measurement_id": measurement_id}
        )
        if connection.execute(
            _HAS_CONFLICT, {"measurement_id": measurement_id}
        ).scalar_one():
            reason = "unresolved_or_conflicting_call"
    if reason is not None:
        connection.execute(
            _CLOSE_REASON, {"measurement_id": measurement_id, "reason": reason}
        )
        return
    charged = [row for row in rows if row["disposition"] == "cost"]
    total = connection.execute(
        _EXACT_TOTAL, {"measurement_id": measurement_id}
    ).scalar_one()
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
    connection.execute(
        _CLOSE_REASON, {"measurement_id": measurement_id, "reason": None}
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
_LOCK_APPLICATION = text("""
    SELECT application_id FROM fact_applications
    WHERE deployment_id = :deployment_id AND application_id = :application_id AND applied_at IS NULL
    FOR UPDATE
""")
_LOCK_APPLICATION_MEASUREMENTS = text("""
    SELECT m.measurement_id, m.version_id, m.delivery_state, m.v4_dispatch_authorization,
           m.v4_measurement, m.provider_cost_tariffs, m.provider_cost_closed_at,
           m.provider_dispatch_profile, m.processing_profile_id
    FROM managed_ingest_measurements m
    JOIN document_versions v USING (deployment_id, version_id)
    WHERE m.deployment_id = :deployment_id AND m.version_id = ANY(CAST(:versions AS uuid[]))
    ORDER BY m.version_id FOR NO KEY UPDATE OF m
""")
_MEASUREMENT = text("""
    SELECT measurement_id, deployment_id, version_id, delivery_state,
           v4_dispatch_authorization, provider_cost_tariffs, provider_cost_closed_at,
           provider_dispatch_profile
    FROM managed_ingest_measurements WHERE measurement_id = :measurement_id FOR NO KEY UPDATE
""")
_HAS_OUTCOME = text("""
    SELECT EXISTS (SELECT 1 FROM managed_ingest_outcomes WHERE measurement_id = :measurement_id)
""")
_LOCK_SOURCE_STATUS = text("""
    SELECT CASE WHEN version.deleted_at IS NOT NULL OR lineage.deleted_at IS NOT NULL
                THEN 'deleted' ELSE version.status::text END
    FROM document_versions version JOIN documents lineage USING (deployment_id, doc_id)
    WHERE version.deployment_id=:deployment_id AND version.version_id=:version_id
    FOR SHARE OF version, lineage SKIP LOCKED
""")
_RUNNING = text("""
    SELECT lease_until FROM processing_state
    WHERE deployment_id = :deployment_id AND processing_id = :processing_id
      AND status = 'running' AND attempts = :attempt
      AND target_kind::text = :target_kind AND target_id = :target_id AND stage::text = :stage
      AND COALESCE(payload, 'null'::jsonb) = CAST(:payload AS jsonb)
    FOR SHARE
""")
_ISSUE = text("""
    INSERT INTO managed_provider_calls
      (slot_id, measurement_id, processing_id, attempt, provider, model, application_id)
    VALUES (:slot_id, :measurement_id, :processing_id, :attempt, :provider, :model, :application_id)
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
      AND disposition IN ('cost', 'late')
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
      UNION ALL
      SELECT 1 FROM managed_provider_calls call
      JOIN managed_provider_calls conflict USING (provider, native_id_digest)
      WHERE call.measurement_id = :measurement_id AND call.disposition = 'cost'
        AND conflict.disposition = 'conflict'
      UNION ALL
      SELECT 1 FROM managed_provider_calls call
      JOIN managed_provider_cost_conflicts conflict USING (native_id_digest)
      JOIN managed_provider_calls origin ON origin.slot_id = conflict.slot_id
      WHERE call.measurement_id = :measurement_id AND call.disposition = 'cost'
        AND call.provider = origin.provider
    )
""")
FACT_PROJECTION_REVISION = """
    sha256(convert_to(jsonb_build_array(
        extract(epoch FROM fact.valid_from), extract(epoch FROM fact.valid_until),
        fact.valid_precision::text
    )::text, 'UTF8'))
"""
_EXACT_TOTAL = text("""
    SELECT COALESCE(sum(cost_usd), 0)
    FROM managed_provider_calls
    WHERE measurement_id = :measurement_id AND disposition = 'cost'
""")
_LOCK_CLOSED_NATIVE_IDENTITIES = text("""
    SELECT pg_advisory_xact_lock(identity)
    FROM (
      SELECT DISTINCT hashtextextended(provider || ':' || native_id_digest, 0) AS identity
      FROM managed_provider_calls
      WHERE measurement_id = :measurement_id AND disposition = 'cost'
      ORDER BY identity
    ) native
""")
_CLOSED_ROWS = text("""
    SELECT slot_id, processing_id, attempt, provider, model, application_id, disposition, native_id_digest,
           cost_usd, billable_units, tariff_digest
    FROM managed_provider_calls WHERE measurement_id = :measurement_id
    ORDER BY slot_id
""")
_CLOSE_REASON = text("""
    UPDATE managed_ingest_measurements
    SET provider_cost_close_reason = :reason, provider_cost_closed_at = clock_timestamp()
    WHERE measurement_id = :measurement_id
""")
_APPLICATION_VERSIONS = text("""
    SELECT DISTINCT version_id FROM normalize_observation_staging
    WHERE deployment_id = :deployment_id AND application_id = :application_id
    ORDER BY version_id
""")
_BIND_PROJECTION = text("""
    INSERT INTO managed_provider_projection_sources
        (application_id, measurement_id, chargeable)
    SELECT :application_id, m.measurement_id, :chargeable AND m.provider_cost_tariffs IS NOT NULL
    FROM managed_ingest_measurements m
    WHERE m.deployment_id=:deployment_id AND m.version_id=ANY(:version_ids)
      AND m.delivery_state='accepted'
      AND NOT EXISTS (
          SELECT 1 FROM managed_ingest_outcomes outcome WHERE outcome.measurement_id=m.measurement_id
      )
    ON CONFLICT (application_id, measurement_id) DO NOTHING
""")
_LOCK_MANAGED_APPLICATION_STREAM = text("""
    SELECT pg_advisory_xact_lock(
        hashtextextended('managed-application-stream:' || CAST(:deployment_id AS text), 0)
    )
""")
_LOCK_PROJECTION_DEPENDENCIES = text("""
    SELECT pg_advisory_xact_lock(hashtextextended(
        'managed-projection-dependencies:' || CAST(:deployment_id AS text), 0
    ))
""")
_HAS_PROJECTION_CUSTODY = text("""
    SELECT EXISTS (SELECT 1 FROM managed_provider_projection_facts WHERE deployment_id=:deployment_id)
        OR EXISTS (
            SELECT 1 FROM managed_ingest_measurements WHERE deployment_id=:deployment_id
              AND provider_cost_tariffs IS NOT NULL AND provider_cost_closed_at IS NULL
        )
""")
_LOCK_FACT_PROJECTION = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")
_FOLLOW_REPLACED_PROJECTIONS = text("""
    INSERT INTO managed_provider_projection_reuse
        (deployment_id, kind, coordinate_id, follows_support, measurement_id)
    SELECT revision.deployment_id, revision.kind, revision.fact_id, false, original.measurement_id
    FROM managed_provider_projection_facts revision
    JOIN managed_provider_projection_sources original USING (application_id)
    JOIN managed_ingest_measurements measurement USING (measurement_id)
    LEFT JOIN managed_ingest_outcomes outcome USING (measurement_id)
    WHERE revision.deployment_id=:deployment_id AND revision.kind=:kind
      AND revision.fact_id=ANY(:fact_ids) AND revision.application_id<>:application_id
      AND measurement.delivery_state='accepted'
      AND measurement.provider_cost_closed_at IS NULL AND outcome.measurement_id IS NULL
    ON CONFLICT (deployment_id, kind, coordinate_id, follows_support, measurement_id) DO NOTHING
""")
_REUSED_PROJECTION_APPLICATIONS_SQL = """
    SELECT app.application_id, app.output_kind, m.measurement_id,
           COALESCE(app.support_relation_id, app.support_observation_id) AS support_fact_id
    FROM normalize_observation_staging staged
    JOIN fact_applications app USING (deployment_id, application_id)
    JOIN managed_ingest_measurements m USING (deployment_id, version_id)
    WHERE staged.deployment_id=:deployment_id AND staged.version_id=ANY(:version_ids)
      AND staged.normalizer_version=:normalizer_version AND app.applied_at IS NOT NULL
      AND m.provider_cost_tariffs IS NOT NULL AND m.provider_cost_closed_at IS NULL
      AND m.processing_profile_id NOT LIKE ALL(ARRAY['%-claims-v1','%-sources-v1'])
      AND NOT EXISTS (
          SELECT 1 FROM managed_ingest_outcomes outcome WHERE outcome.measurement_id=m.measurement_id
      )
      AND NOT EXISTS (
          SELECT 1 FROM managed_provider_projection_sources original
          WHERE original.application_id=app.application_id AND original.measurement_id=m.measurement_id
      )
"""
_HAS_REUSED_PROJECTION_FACTS = text(
    f"SELECT EXISTS ({_REUSED_PROJECTION_APPLICATIONS_SQL})"
)
_INSERT_ASSERTION_SUPPORT_SQL = """
    INSERT INTO managed_provider_projection_reuse
        (deployment_id, kind, coordinate_id, follows_support, measurement_id, repair_only_application_id)
    SELECT :deployment_id, reused.output_kind, reused.application_id, true, reused.measurement_id,
           CASE WHEN bool_and(work.status='dead_letter') THEN current.application_id END
    FROM reused
    LEFT JOIN managed_provider_projection_facts current ON current.deployment_id=:deployment_id
      AND current.kind=reused.output_kind AND current.fact_id=reused.support_fact_id
    LEFT JOIN processing_state work ON work.deployment_id=:deployment_id
      AND work.target_kind='fact_application'
      AND work.target_id=current.application_id AND work.stage='label_relation'
    GROUP BY reused.output_kind, reused.application_id, reused.measurement_id, current.application_id
    ON CONFLICT (deployment_id, kind, coordinate_id, follows_support, measurement_id) DO NOTHING
"""
_BIND_REUSED_PROJECTIONS = text(f"""
    WITH reused AS ({_REUSED_PROJECTION_APPLICATIONS_SQL})
    {_INSERT_ASSERTION_SUPPORT_SQL}
""")
_BIND_NEW_ASSERTION_SUPPORT = text(f"""
    WITH reused AS (
        SELECT app.application_id, app.output_kind, source.measurement_id,
               COALESCE(app.support_relation_id, app.support_observation_id) AS support_fact_id
        FROM managed_provider_projection_sources source
        JOIN fact_applications app USING (application_id)
        JOIN managed_ingest_measurements measurement USING (measurement_id)
        WHERE app.deployment_id=:deployment_id AND app.application_id=:application_id
          AND app.applied_at IS NOT NULL AND measurement.provider_cost_tariffs IS NOT NULL
    )
    {_INSERT_ASSERTION_SUPPORT_SQL}
""")
# Reused assertions follow their current support through splits. Original
# sources also follow subsequent revisions of the projections they funded.
_PROJECTION_DEPENDENCIES = """
    SELECT application_id, measurement_id, chargeable, false AS repair_only
    FROM managed_provider_projection_sources
    UNION ALL
    SELECT current.application_id, reuse.measurement_id, false AS chargeable,
           current.application_id IS NOT DISTINCT FROM reuse.repair_only_application_id
    FROM managed_provider_projection_reuse reuse
    LEFT JOIN fact_applications assertion ON reuse.follows_support
      AND assertion.deployment_id=reuse.deployment_id AND assertion.application_id=reuse.coordinate_id
    JOIN managed_provider_projection_facts current
      ON current.deployment_id=reuse.deployment_id AND current.kind=reuse.kind
      AND current.fact_id=CASE WHEN reuse.follows_support
          THEN COALESCE(assertion.support_relation_id, assertion.support_observation_id)
          ELSE reuse.coordinate_id END
    WHERE NOT EXISTS (
        SELECT 1 FROM managed_provider_projection_sources original
        WHERE original.application_id=current.application_id AND original.measurement_id=reuse.measurement_id
    )
"""
_VERSION_PROJECTION_STATES = text(f"""
    WITH dependencies AS ({_PROJECTION_DEPENDENCIES})
    SELECT m.version_id,
        CASE
          WHEN bool_or(work.status='dead_letter') THEN 'dead_letter'
          WHEN bool_or(work.status IS NULL OR work.status NOT IN ('succeeded','skipped')) THEN 'pending'
          ELSE 'succeeded'
        END AS status,
        max(work.finished_at) AS finished_at
    FROM managed_ingest_measurements m
    JOIN dependencies source USING (measurement_id)
    LEFT JOIN processing_state work
      ON work.deployment_id=m.deployment_id
      AND work.target_kind='fact_application' AND work.target_id=source.application_id
      AND work.stage='label_relation'
    WHERE m.deployment_id=:deployment_id AND m.version_id=ANY(:version_ids)
      AND (NOT source.repair_only OR work.status IS DISTINCT FROM 'dead_letter')
    GROUP BY m.version_id
""")
_PROJECTION_STATE = text(f"""
    WITH dependencies AS ({_PROJECTION_DEPENDENCIES})
    SELECT CASE
        WHEN bool_or(work.status IS NULL OR work.status NOT IN ('succeeded', 'skipped', 'dead_letter'))
            THEN 'pending'
        WHEN bool_or(work.status = 'dead_letter') THEN 'failed'
        ELSE 'complete' END AS status,
        max(work.finished_at) AS finished_at
    FROM dependencies source
    LEFT JOIN processing_state work
      ON work.deployment_id = :deployment_id
      AND work.target_kind = 'fact_application' AND work.target_id = source.application_id
      AND work.stage = 'label_relation'
    WHERE source.measurement_id = :measurement_id
      AND (NOT source.repair_only OR work.status IS DISTINCT FROM 'dead_letter')
""")
_DUE_COST_CLOSE = text(f"""
    WITH dependencies AS ({_PROJECTION_DEPENDENCIES})
    SELECT m.v4_measurement, m.v4_dispatch_authorization, o.v4_outcome
    FROM managed_ingest_measurements m
    JOIN managed_ingest_outcomes o USING (measurement_id)
    WHERE m.provider_cost_tariffs IS NOT NULL AND m.provider_cost_closed_at IS NULL
      AND NOT EXISTS (
        SELECT 1 FROM dependencies source
        LEFT JOIN processing_state work
          ON work.deployment_id = m.deployment_id
          AND work.target_kind = 'fact_application' AND work.target_id = source.application_id
          AND work.stage = 'label_relation'
        WHERE source.measurement_id = m.measurement_id
          AND (work.status IS NULL OR work.status NOT IN ('succeeded', 'skipped', 'dead_letter'))
      )
    ORDER BY o.created_at, m.measurement_id
    LIMIT :limit FOR NO KEY UPDATE OF m SKIP LOCKED
""")
_INSERT_PROOF = text("""
    INSERT INTO managed_provider_cost_attestations (measurement_id, body)
    VALUES (:measurement_id, :body)
""")
_SOURCE = text(f"""
    WITH dependencies AS ({_PROJECTION_DEPENDENCIES}), owned AS (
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
        SELECT projection.version_id FROM LATERAL (
          SELECT m.version_id
          FROM dependencies projected
          JOIN managed_ingest_measurements m USING (measurement_id)
          JOIN document_versions v USING (deployment_id, version_id)
          JOIN documents lineage ON lineage.deployment_id=v.deployment_id AND lineage.doc_id=v.doc_id
          LEFT JOIN managed_ingest_outcomes outcome USING (measurement_id)
          WHERE :target_kind = 'fact_application' AND :stage = 'label_relation'
            AND m.deployment_id = :deployment_id AND projected.application_id = :target_id
            AND m.provider_cost_tariffs IS NOT NULL
            AND m.processing_profile_id NOT LIKE ALL(ARRAY['%-claims-v1','%-sources-v1'])
          ORDER BY (m.delivery_state='accepted' AND m.provider_cost_closed_at IS NULL
                    AND v.status NOT IN ('failed','deleted')
                    AND v.deleted_at IS NULL AND lineage.deleted_at IS NULL
                    AND outcome.outcome IS DISTINCT FROM 'failed'
                    AND COALESCE(CAST(m.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz),
                                 '-infinity') > clock_timestamp()) DESC,
                   projected.chargeable DESC, m.version_id
          LIMIT 1
        ) projection
    )
    SELECT owned.version_id, m.measurement_id, m.v4_measurement, m.v4_dispatch_authorization,
           m.provider_cost_tariffs, m.delivery_state, m.provider_cost_closed_at,
           m.provider_dispatch_profile, m.processing_profile_id,
           CASE WHEN :target_kind='fact_application' THEN EXISTS (
               SELECT 1 FROM managed_provider_projection_sources projected
               WHERE projected.measurement_id=m.measurement_id
                 AND projected.application_id=:target_id AND projected.chargeable
           ) ELSE true END AS chargeable,
           o.outcome, clock_timestamp() AS checked_at,
           CAST(m.v4_dispatch_authorization->>'dispatch_expires_at' AS timestamptz) AS dispatch_expires_at,
           CASE WHEN v.deleted_at IS NOT NULL OR lineage.deleted_at IS NOT NULL
                THEN 'deleted' ELSE v.status::text END AS version_status,
           representation.route AS representation_route,
           ((CAST(:claimed_version AS uuid) IS NOT NULL AND
             CAST(:claimed_version AS uuid) <> owned.version_id)
            OR (CAST(:representation_id AS uuid) IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM document_representations r
              WHERE r.deployment_id = :deployment_id AND r.version_id = owned.version_id
                AND r.representation_id = CAST(:representation_id AS uuid)
            ))) AS target_mismatch
    FROM owned
    JOIN document_versions v ON v.deployment_id = :deployment_id AND v.version_id = owned.version_id
    JOIN documents lineage ON lineage.deployment_id=v.deployment_id AND lineage.doc_id=v.doc_id
    LEFT JOIN document_representations representation
      ON representation.deployment_id = :deployment_id
      AND representation.version_id = owned.version_id
      AND representation.representation_id = CAST(:representation_id AS uuid)
    LEFT JOIN managed_ingest_measurements m
      ON m.deployment_id = :deployment_id AND m.version_id = owned.version_id
    LEFT JOIN managed_ingest_outcomes o USING (measurement_id)
""")
