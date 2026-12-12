"""The ``reconcile_stored_values`` stage (D180 §5.2.3, D181 §8)."""

from rememberstack.model import ClaimedWork
from rememberstack.ports.cost_meter import CostMeterPort
from rememberstack.spine.stored_values import StoredValueReconciler
from rememberstack.workers.base import HandlerOutcome


class ReconcileStoredValuesHandler:
    """One daily run: seed the runs after it first, then reconcile."""

    def __init__(self, *, reconciler: StoredValueReconciler) -> None:
        """Bind the deployment's reconciler."""
        self._reconciler = reconciler

    def handle(self, *, work: ClaimedWork, meter: CostMeterPort) -> HandlerOutcome:
        """Seed in a committed transaction of its own, so a failure keeps the cadence."""
        self._reconciler.schedule(deployment_id=work.deployment_id)
        self._reconciler.reconcile(deployment_id=work.deployment_id)
        return HandlerOutcome()
