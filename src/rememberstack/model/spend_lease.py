"""D46 spend-lease types shared by the HTTP surface and the CP adapter.

A read's lease commit carries legacy embedding usage and can also attest
the total provider cost. FastAPI's tasks and sync handlers inherit the
request's context and share its accumulator across threads.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Context
from decimal import Decimal
from decimal import DecimalException
from decimal import Inexact
from decimal import localcontext
import threading

from rememberstack.model.model_provider import ProviderCallUsage

_MAX_READ_COST_USD = Decimal(1000)
_MAX_READ_COST_LENGTH = 64
_EMBEDDING_FIXED_POINT_SCALE = 128
# The incumbent receiver persists the operand in PostgreSQL NUMERIC.
_EMBEDDING_NUMERIC_MAX_SCALE = 16_383
_EMBEDDING_COST_ARITHMETIC = Context(prec=_EMBEDDING_NUMERIC_MAX_SCALE + 5)
# Keep extra precision for intermediate sums. If exact arithmetic exceeds this
# bound, leave the evidence unavailable instead of rounding it into a charge.
_READ_COST_ARITHMETIC = Context(prec=2 * _MAX_READ_COST_LENGTH)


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
        self._cost_usd = Decimal(0)
        self._embedding_cost_valid = True
        self._tokens = 0
        self._provider_cost_usd = Decimal(0)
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
        with self._lock, localcontext(_EMBEDDING_COST_ARITHMETIC) as arithmetic:
            if exact_embedding_usage:
                arithmetic.traps[Inexact] = True
                try:
                    self._cost_usd += usage.cost_usd
                except DecimalException:
                    self._embedding_cost_valid = False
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
        with self._lock, localcontext(_READ_COST_ARITHMETIC) as arithmetic:
            self._pending_calls -= 1
            if not cost_usd.is_finite() or not 0 <= cost_usd <= _MAX_READ_COST_USD:
                self._provider_cost_valid = False
                return
            arithmetic.traps[Inexact] = True
            try:
                self._provider_cost_usd += cost_usd
            except DecimalException:
                self._provider_cost_valid = False

    @property
    def provider_cost_usd(self) -> str | None:
        """Return a wire-ready exact total only with complete, bounded evidence."""
        with self._lock:
            if self._pending_calls or not self._provider_cost_valid:
                return None
            return _plain_read_cost_usd(cost_usd=self._provider_cost_usd)

    @property
    def cost_usd(self) -> Decimal:
        """Sum of the provider-reported cost, in USD."""
        with self._lock:
            return self._cost_usd

    @property
    def embedding_cost_usd(self) -> str | None:
        """Serialize the incumbent Decimal operand without expanding tiny exponents."""
        with self._lock:
            if not self._embedding_cost_valid:
                return None
            cost = self._cost_usd
        if not cost.is_finite() or not 0 <= cost <= _MAX_READ_COST_USD:
            return None
        if cost.is_zero():
            return "0"
        with localcontext(_EMBEDDING_COST_ARITHMETIC):
            cost = cost.normalize()
        exponent = cost.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -_EMBEDDING_NUMERIC_MAX_SCALE:
            return None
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


def _plain_read_cost_usd(*, cost_usd: Decimal) -> str | None:
    """Validate bounds and format USD without exponent notation or rounding."""
    if not cost_usd.is_finite() or not 0 <= cost_usd <= _MAX_READ_COST_USD:
        return None
    with localcontext(_READ_COST_ARITHMETIC) as arithmetic:
        arithmetic.traps[Inexact] = True
        try:
            total = cost_usd.normalize()
        except DecimalException:
            return None
    if total.is_zero():
        return "0"
    # Bound the formatted length before expanding a small exponent.
    exponent = total.as_tuple().exponent
    if isinstance(exponent, int) and exponent < 2 - _MAX_READ_COST_LENGTH:
        return None
    wire = format(total, "f")
    return wire if len(wire) <= _MAX_READ_COST_LENGTH else None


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
