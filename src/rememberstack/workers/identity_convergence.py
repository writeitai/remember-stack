"""The ``converge_identities`` stage (D166 §4).

Each claimed row is one cadence slot. The handler runs the identity
convergence loop once; the run's own final check decides whether a later
slot is needed, so a successful slot never re-enqueues itself blindly.
"""

from collections.abc import Callable
from uuid import UUID

from rememberstack.model import ClaimedWork
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.workers.base import HandlerOutcome


class ConvergeIdentitiesHandler:
    """Run one identity convergence pass for the deployment."""

    def __init__(
        self, *, build: Callable[[], IdentityConvergence], deployment_id: UUID
    ) -> None:
        """Bind a builder, so a missing System One account fails the task, not the worker.

        The builder composes the primary Jev client when a slot runs. A
        deployment whose System One account or routing cannot be resolved
        fails that task (and retries under the ledger's policy) while the
        worker class keeps serving every other stage. ``deployment_id`` comes
        from the deployment's settings; the run derives the target ids of the
        cadence slots it arms from it.
        """
        self._build = build
        self._deployment_id = deployment_id
        self._convergence: IdentityConvergence | None = None

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Run the loop; Jev failures back off per request instead of failing."""
        if self._convergence is None:
            self._convergence = self._build()
        self._convergence.run(
            deployment_id=self._deployment_id,
            meter=meter,
            processing_id=work.processing_id,
        )
        return HandlerOutcome()
