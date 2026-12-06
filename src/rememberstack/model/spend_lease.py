"""D46 spend-lease types shared by the HTTP surface and the CP adapter.

A read's lease commit carries legacy embedding usage and can also attest
the total provider cost. FastAPI's tasks and sync handlers inherit the
request's context and share its accumulator across threads.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
import heapq
import threading

from rememberstack.model.model_provider import ProviderCallUsage

_MAX_READ_COST_USD = Decimal(1000)
_MAX_READ_COST_LENGTH = 64
_EMBEDDING_FIXED_POINT_SCALE = 128
# The incumbent receiver persists the operand in PostgreSQL NUMERIC.
_EMBEDDING_NUMERIC_MAX_SCALE = 16_383


class SpendLeaseRefused(Exception):
    """The control plane refused or parked the hold."""

    def __init__(self, *, status_code: int, detail: str) -> None:
        """Record the HTTP status the engine should surface."""
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SpendLeaseUnavailable(Exception):
    """Timeout or transport failure talking to the lease API."""


class ReadEmbeddingCost:
    """Request-local provider evidence and the incumbent embedding operands."""

    def __init__(self) -> None:
        """Start with no provider calls and complete evidence for zero."""
        self._lock = threading.Lock()
        self._embedding_costs: list[Decimal] = []
        self._embedding_cost_valid = True
        self._tokens = 0
        self._provider_costs: list[Decimal] = []
        self._pending_calls = 0
        self._provider_cost_valid = True

    def add(
        self,
        *,
        usage: ProviderCallUsage,
        transport_observed: bool = False,
        exact_embedding_usage: bool = True,
    ) -> None:
        """Record legacy embedding usage, independently of transport evidence."""
        with self._lock:
            if exact_embedding_usage:
                self._embedding_costs.append(usage.cost_usd)
            else:
                self._embedding_cost_valid = False
            self._tokens += usage.tokens_in
            if not transport_observed:
                self._provider_cost_valid = False

    def issue_provider_call(self) -> ReadProviderCall:
        """Register an attempt before dispatch, including attempts that error."""
        with self._lock:
            self._pending_calls += 1
        return ReadProviderCall(read=self)

    def _resolve(self, *, cost_usd: Decimal) -> None:
        with self._lock:
            self._pending_calls -= 1
            self._provider_costs.append(cost_usd)

    @property
    def provider_cost_usd(self) -> str | None:
        """Return a wire-ready exact total only with complete, bounded evidence."""
        with self._lock:
            if self._pending_calls or not self._provider_cost_valid:
                return None
            total = _exact_read_cost(
                amounts=self._provider_costs, max_scale=_MAX_READ_COST_LENGTH - 2
            )
        if total is None:
            return None
        wire = format(total, "f")
        return wire if len(wire) <= _MAX_READ_COST_LENGTH else None

    @property
    def cost_usd(self) -> Decimal | None:
        """Exact incumbent embedding cost, when all legacy operands are valid."""
        with self._lock:
            if not self._embedding_cost_valid:
                return None
            return _exact_read_cost(
                amounts=self._embedding_costs, max_scale=_EMBEDDING_NUMERIC_MAX_SCALE
            )

    @property
    def embedding_cost_usd(self) -> str | None:
        """Serialize the incumbent Decimal operand without expanding tiny exponents."""
        cost = self.cost_usd
        if cost is None:
            return None
        exponent = cost.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -_EMBEDDING_FIXED_POINT_SCALE:
            # The incumbent receiver accepts exponent notation. Preserve the
            # amount without letting its scale determine the request size.
            return format(cost, "e")
        return format(cost, "f")

    @property
    def tokens(self) -> int:
        """Sum of the embedded input tokens."""
        with self._lock:
            return self._tokens


def _exact_read_cost(*, amounts: list[Decimal], max_scale: int) -> Decimal | None:
    """Carry decimal digits exactly, regardless of arrival order or exponent gaps."""
    columns: Counter[int] = Counter()
    for amount in amounts:
        if not amount.is_finite() or not 0 <= amount <= _MAX_READ_COST_USD:
            return None
        _, digits, exponent = amount.as_tuple()
        assert isinstance(exponent, int)  # finite amounts have an integer exponent
        for power, digit in enumerate(reversed(digits), start=exponent):
            if digit:
                columns[power] += digit

    positions = list(columns)
    heapq.heapify(positions)
    significant: dict[int, int] = {}
    while positions:
        power = heapq.heappop(positions)
        carry, digit = divmod(columns[power], 10)
        if carry:
            if power + 1 not in columns:
                heapq.heappush(positions, power + 1)
            columns[power + 1] += carry
        if digit:
            if not -max_scale <= power <= _MAX_READ_COST_USD.adjusted():
                return None
            significant[power] = digit

    if not significant:
        return Decimal(0)
    first, last = max(significant), min(significant)
    digits = tuple(significant.get(power, 0) for power in range(first, last - 1, -1))
    total = Decimal((0, digits, last))
    return total if total <= _MAX_READ_COST_USD else None


class ReadProviderCall:
    """Accounting for one physical attempt inside a read."""

    def __init__(self, *, read: ReadEmbeddingCost) -> None:
        self._read = read

    def record(self, *, cost_usd: Decimal) -> None:
        """Resolve this attempt with its reported USD cost."""
        self._read._resolve(cost_usd=cost_usd)

    def unbilled(self) -> None:
        """Resolve an attempt with an explicit unbilled rejection."""
        self.record(cost_usd=Decimal(0))


_READ_EMBEDDING_COST: ContextVar[ReadEmbeddingCost | None] = ContextVar(
    "read_embedding_cost", default=None
)


@contextmanager
def track_read_embedding_cost() -> Iterator[ReadEmbeddingCost]:
    """Collect provider evidence for one read."""
    cost = ReadEmbeddingCost()
    token = _READ_EMBEDDING_COST.set(cost)
    try:
        yield cost
    finally:
        _READ_EMBEDDING_COST.reset(token)


def issue_read_provider_call() -> ReadProviderCall | None:
    """Track a transport attempt when it belongs to a leased read."""
    read = _READ_EMBEDDING_COST.get()
    return None if read is None else read.issue_provider_call()


def record_embedding_usage(
    *,
    usage: ProviderCallUsage,
    transport_observed: bool = False,
    exact_embedding_usage: bool = True,
) -> None:
    """Add the incumbent embedding operands to the current read."""
    cost = _READ_EMBEDDING_COST.get()
    if cost is not None:
        cost.add(
            usage=usage,
            transport_observed=transport_observed,
            exact_embedding_usage=exact_embedding_usage,
        )
