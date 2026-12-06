"""Self-host composition root for the optional local operational commands."""

from datetime import datetime
from typing import Self
from uuid import UUID

import sqlalchemy
from sqlalchemy.engine import Engine

from rememberstack.adapters.selfhost import SelfHostTaskQueue
from rememberstack.model import DeadLetterReplayResult
from rememberstack.model import OperationalReport
from rememberstack.model import ProcessingLane
from rememberstack.spine import OperationalCatalog
from rememberstack.spine import OperationalSettings
from rememberstack.spine import WorkLedger
from rememberstack.spine import WorkLedgerSettings
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import IdentitySettleResult
from rememberstack.spine.settings import load_database_settings
from rememberstack.workers import DeadLetterReplayer


class SelfHostOperations:
    """Compose local adapters around one explicitly owned database engine."""

    def __init__(self, *, engine: Engine) -> None:
        """Take ownership of an engine created for one CLI invocation."""
        self._engine = engine

    @classmethod
    def from_settings(cls) -> Self:
        """Create the local composition from the typed database setting."""
        return cls(
            engine=sqlalchemy.create_engine(load_database_settings().sqlalchemy_url())
        )

    def close(self) -> None:
        """Dispose the command-owned connection pool."""
        self._engine.dispose()

    def inspect(self, *, deployment_id: UUID) -> OperationalReport:
        """Build one bounded typed report."""
        return OperationalCatalog(
            engine=self._engine,
            settings=OperationalSettings(),
            identity_settings=IdentityConvergenceSettings.model_validate({}),
        ).inspect(deployment_id=deployment_id)

    def resume_no_route(self, *, deployment_id: UUID) -> tuple[UUID, ...]:
        """Release parked conversions covered by validated local routes (D117)."""
        from rememberstack.adapters.converters import build_conversion_routes
        from rememberstack.profiles.selfhost import SelfHostSettings

        settings = SelfHostSettings.model_validate({})
        routes = build_conversion_routes(route_names=settings.conversion_routes)
        return WorkLedger(
            engine=self._engine, settings=WorkLedgerSettings()
        ).resume_no_route(deployment_id=deployment_id, routable_mimes=frozenset(routes))

    def forget_reapply(self, *, deployment_id: UUID) -> tuple[UUID, ...]:
        """Re-run every forget record's sweeps after a restore (D159 §3.8)."""
        from rememberstack.spine import ForgetCatalog
        from rememberstack.workers import ForgetService

        return ForgetService(
            engine=self._engine, catalog=ForgetCatalog(engine=self._engine)
        ).reapply(deployment_id=deployment_id)

    def converge_identities(
        self,
        *,
        deployment_id: UUID,
        until_settled: bool,
        retry_parked: bool,
        max_wait_s: float,
    ) -> IdentitySettleResult:
        """Run identity convergence in-process (D166 §10).

        Composes this container's deployment profile for the primary Jev
        client and records every provider call on the operational
        surface-cost ledger, like the setup profile backfill. The stored
        facts-layer gate is checked first, so a held deployment is refused
        before any profile or Jev client is composed.
        """
        from rememberstack.profiles.selfhost import EngineSettings
        from rememberstack.profiles.selfhost import SelfHostProfile
        from rememberstack.spine.identity_convergence import converge_identities
        from rememberstack.spine.identity_convergence import identity_convergence_held
        from rememberstack.spine.identity_convergence import (
            IdentityConvergenceHeldError,
        )

        if identity_convergence_held(engine=self._engine, deployment_id=deployment_id):
            raise IdentityConvergenceHeldError(deployment_id=deployment_id)
        from rememberstack.spine.surface_cost import open_surface_scope
        from rememberstack.spine.surface_cost import SqlSurfaceCostRecorder
        from rememberstack.spine.surface_cost import SurfaceCallSite
        from rememberstack.spine.surface_cost import SurfaceCostKind
        from rememberstack.spine.surface_cost import SurfaceCostMeter

        settings = EngineSettings.from_env()
        if settings.deployment.deployment_id != deployment_id:
            raise ValueError(
                f"this container serves deployment {settings.deployment.deployment_id},"
                f" not {deployment_id}"
            )
        profile = SelfHostProfile.from_settings(settings)
        try:
            meter = SurfaceCostMeter(
                recorder=SqlSurfaceCostRecorder(
                    engine=self._engine, deployment_id=deployment_id
                ),
                deployment_id=deployment_id,
                call_site=SurfaceCallSite.IDENTITY_CONVERGENCE,
            )
            with open_surface_scope(surface=SurfaceCostKind.OPERATION):
                return converge_identities(
                    convergence=profile.identity_convergence(),
                    deployment_id=deployment_id,
                    meter=meter,
                    until_settled=until_settled,
                    retry_parked=retry_parked,
                    max_wait_s=max_wait_s,
                )
        finally:
            profile.close()

    def replay(
        self,
        *,
        deployment_id: UUID,
        processing_id: UUID,
        attempt_allowance: int,
        lane: ProcessingLane | None,
        not_before: datetime | None,
    ) -> DeadLetterReplayResult:
        """Compose the authoritative replay transition with local delivery."""
        ledger = WorkLedger(engine=self._engine, settings=WorkLedgerSettings())
        return DeadLetterReplayer(
            ledger=ledger, queue=SelfHostTaskQueue(ledger=ledger)
        ).replay(
            deployment_id=deployment_id,
            processing_id=processing_id,
            attempt_allowance=attempt_allowance,
            lane=lane,
            not_before=not_before,
        )
