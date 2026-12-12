"""The harness's limit profiles (D180 §8.3), patched in for the harness only.

The work run counts the work of a slow read instead of stopping it, so it
runs under the benchmark limits profile: the interactive limits with a
120-second statement timeout, operation deadline and transaction timeout,
every shorter per-path limit raised to the same 120 seconds (the sandbox's
five-second clamp on graph helpers, the live graph's statement and
transaction timeouts and its traversal time budget), and no rate quota.
The latency run keeps every production per-read limit; its principal is only
exempt from the rate quota, which limits how often a principal reads, not
how long one read takes.

Neither profile is a production setting: each is a context manager that
patches the engine's own limit values in this process and restores them on
exit.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextlib import ExitStack
from dataclasses import replace
from typing import Final
from unittest.mock import patch
from uuid import UUID

from rememberstack.surfaces import graph_queries
from rememberstack.surfaces.query_sandbox import executor
from rememberstack.surfaces.query_sandbox.audit import KillSwitches
from rememberstack.surfaces.query_sandbox.limits import LimitTier
from rememberstack.surfaces.query_sandbox.limits import TIER_LIMITS

#: Statement timeout, operation deadline and transaction timeout of the work run.
BENCHMARK_TIMEOUT_S: Final = 120
_BENCHMARK_TIMEOUT_MS: Final = BENCHMARK_TIMEOUT_S * 1_000


@contextmanager
def benchmark_limits(*, principal: str) -> Iterator[None]:
    """The work run's limits: 120 seconds everywhere, no rate quota."""
    interactive = TIER_LIMITS[LimitTier.INTERACTIVE]
    raised = replace(
        interactive,
        statement_timeout_ms_default=_BENCHMARK_TIMEOUT_MS,
        statement_timeout_ms_hard=_BENCHMARK_TIMEOUT_MS,
        idle_transaction_ms=_BENCHMARK_TIMEOUT_MS,
    )
    graph_timeout = graph_queries._deadline_timeout_ms

    def raised_graph_timeout(*, default_ms: int, deadline: float | None) -> int:
        """The live graph's statement and transaction timeouts, raised."""
        del default_ms
        return graph_timeout(default_ms=_BENCHMARK_TIMEOUT_MS, deadline=deadline)

    def unclamped(*, uses_graph_helper: bool, requested_timeout_ms: int) -> int:
        """The sandbox's graph-helper clamp, lifted to the request's timeout."""
        del uses_graph_helper
        return requested_timeout_ms

    with ExitStack() as stack:
        stack.enter_context(patch.dict(TIER_LIMITS, {LimitTier.INTERACTIVE: raised}))
        stack.enter_context(
            patch.object(executor, "_effective_statement_timeout_ms", unclamped)
        )
        stack.enter_context(
            patch.object(graph_queries, "_deadline_timeout_ms", raised_graph_timeout)
        )
        stack.enter_context(
            patch.object(graph_queries, "DEFAULT_TIME_BUDGET_MS", _BENCHMARK_TIMEOUT_MS)
        )
        stack.enter_context(exempt_from_rate_quota(principal=principal))
        yield


@contextmanager
def exempt_from_rate_quota(*, principal: str) -> Iterator[None]:
    """Never charge this principal's statement-seconds to the rolling quotas."""
    exempt = principal
    record_spend = KillSwitches.record_spend

    def charge_others(
        self: KillSwitches, *, deployment_id: UUID, principal: str, seconds: float
    ) -> None:
        if principal != exempt:
            record_spend(
                self, deployment_id=deployment_id, principal=principal, seconds=seconds
            )

    with patch.object(KillSwitches, "record_spend", charge_others):
        yield
