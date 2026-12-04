"""Qualified unit tariffs and provider dispatch evidence."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from decimal import localcontext
import hashlib
import json
from typing import Literal
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from rememberstack.model.processing import NonRetryableHandlerError


class SupplierTariff(BaseModel):
    """One qualified unit price, keyed by supplier, requested model and unit."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    provider: Literal["mistral_ocr", "typesafe"]
    model: str = Field(min_length=1, max_length=128)
    unit: Literal["page", "input_token"]
    usd_per_unit: Decimal = Field(ge=0, max_digits=24, decimal_places=18)

    @property
    def digest(self) -> str:
        """Hash the complete, canonical tariff pinned at admission."""
        return hashlib.sha256(
            json.dumps(
                self.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
        ).hexdigest()

    def cost(self, *, units: int) -> Decimal:
        """Apply the tariff without money rounding."""
        with localcontext(prec=90):
            return self.usd_per_unit * units


class ProviderDispatchDenied(NonRetryableHandlerError):
    """There is no valid paid dispatch or publication authority for this work."""


class IssuedProviderCall(Protocol):
    """The durable slot for one physical provider request."""

    def record(
        self, *, native_id: str, cost_usd: Decimal, billable_units: int | None = None
    ) -> None:
        """Record one provider-reported cost or its exact tariff operands."""
        ...

    def unbilled(self) -> None:
        """Resolve a slot with an explicit unbilled decision."""
        ...


class ProviderDispatchScope(Protocol):
    """Acquire one durable slot before crossing a paid provider boundary."""

    @property
    def version_id(self) -> UUID:
        """Return the exact admitted source version."""
        ...

    def issue(
        self, *, provider: str, model: str, unit: str | None
    ) -> IssuedProviderCall | None:
        """Refuse dispatch if source, tariff, attempt or quote cannot be bound."""
        ...


_dispatch_scope: ContextVar[ProviderDispatchScope | None] = ContextVar(
    "provider_dispatch_scope", default=None
)


@contextmanager
def bind_provider_dispatch(*, scope: ProviderDispatchScope | None) -> Iterator[None]:
    """Carry one worker attempt to its paid transport boundaries."""
    token = _dispatch_scope.set(scope)
    try:
        yield
    finally:
        _dispatch_scope.reset(token)


def issue_provider_call(
    *, provider: str, model: str, unit: str | None = None
) -> IssuedProviderCall | None:
    """Acquire a slot when the engine runs quote-bound processing."""
    scope = _dispatch_scope.get()
    return (
        None
        if scope is None
        else scope.issue(provider=provider, model=model, unit=unit)
    )


def has_provider_dispatch_scope() -> bool:
    """Whether the current worker attempt has commercial dispatch custody."""
    return _dispatch_scope.get() is not None


def current_provider_dispatch() -> ProviderDispatchScope | None:
    """Return the guard bound to this worker attempt."""
    return _dispatch_scope.get()


@contextmanager
def attribute_provider_source(*, version_id: UUID | None) -> Iterator[None]:
    """Keep shared provider work outside a single source's proof."""
    scope = _dispatch_scope.get()
    if scope is not None and scope.version_id != version_id:
        with bind_provider_dispatch(scope=None):
            yield
    else:
        yield
