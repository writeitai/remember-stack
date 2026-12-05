"""Verified reads and provider-cost custody across a by-URL route (D170).

A by-URL route (D147) converts a source in another process, for example a
credential-free convert service, so the worker never reads the customer's
bytes. Metered v4 processing needs two guarantees that local conversion gets
for free:

- **Which bytes were read.** The route returns the byte length and SHA-256 of
  the object it actually read (:class:`VerifiedRead`). The convert worker
  compares them with the source version's recorded size and content hash, so
  a page count or reading of any other object can never be admitted or
  billed.
- **Which paid requests were made.** Before the route runs, the worker commits
  one durable provider-call slot per paid request the route declares
  (:class:`ProviderCallSpec`) and hands the route a short handle for each
  (:class:`ProviderCallGrant`). The other process binds
  :func:`capture_provider_calls`, so the engine's own provider adapters (for
  example Mistral OCR) take exactly those handles through the ordinary
  :func:`~rememberstack.model.provider_cost.issue_provider_call` and refuse a
  request that has none. The route returns what each adapter recorded
  (:class:`ProviderCallEvidence`), and the worker resolves the durable slots
  from it (:class:`RouteProviderCustody`). A slot with no returned evidence
  stays unresolved: a lost response is missing evidence, never zero cost.
"""

from __future__ import annotations

from collections.abc import Iterator
from collections.abc import Sequence
from contextlib import contextmanager
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
import hashlib
from pathlib import Path
import threading
from typing import Literal
from typing import Protocol
from typing import Self
from uuid import UUID
from uuid import uuid4

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator
from pydantic import ValidationError

from rememberstack.model.conversion import ConversionError
from rememberstack.model.conversion import ConversionResult
from rememberstack.model.provider_cost import bind_provider_dispatch
from rememberstack.model.provider_cost import has_provider_dispatch_scope
from rememberstack.model.provider_cost import issue_provider_call
from rememberstack.model.provider_cost import IssuedProviderCall
from rememberstack.model.provider_cost import ProviderCostEvidenceRejected
from rememberstack.model.provider_cost import ProviderDispatchDenied

SOURCE_CHANGED_ERROR = "d123_canonical_source_changed"
"""The reason a version fails when the object read is not its recorded bytes."""

_READ_CHUNK_BYTES = 1 << 20


class VerifiedRead(BaseModel):
    """The byte length and SHA-256 of the object a by-URL route actually read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    byte_size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @classmethod
    def of_bytes(cls, content: bytes) -> Self:
        """Measure bytes already in memory."""
        return cls(byte_size=len(content), sha256=hashlib.sha256(content).hexdigest())

    @classmethod
    def of_file(cls, path: Path) -> Self:
        """Measure a downloaded file without holding it in memory."""
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as file:
            while chunk := file.read(_READ_CHUNK_BYTES):
                digest.update(chunk)
                size += len(chunk)
        return cls(byte_size=size, sha256=digest.hexdigest())

    def require(self, *, byte_size: int | None, sha256: str) -> None:
        """Refuse an object other than the recorded source version.

        The convert worker calls this on every answer. A route should also
        call it after its download and before any provider request, so a
        wrong object is refused before it costs anything.
        """
        if byte_size is None or self.byte_size != byte_size or self.sha256 != sha256:
            raise ConversionError(SOURCE_CHANGED_ERROR)


class VerifiedPageCount(BaseModel):
    """A paged source's structural page count and the object it was read from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read: VerifiedRead
    pages: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class VerifiedConversion:
    """A by-URL route's reading and the object it was read from.

    ``result`` must arrive complete. ``ConversionResult.ocr_page_text`` is
    excluded from ``model_dump``, so a route that rebuilds the result from a
    wire format carries that field explicitly: without it a v4 PDF has no
    page evidence and fails ``d123_incomplete_ocr_page_coverage``.
    """

    read: VerifiedRead
    result: ConversionResult


class ProviderCallSpec(BaseModel):
    """One paid provider request a route may make for one conversion.

    ``provider``, ``model`` and ``unit`` are exactly the arguments the route's
    adapter passes to ``issue_provider_call`` (for Mistral OCR:
    ``mistral_ocr``, the configured OCR model, ``page``). A managed tariff
    must exist for that binding, or the slot is refused before the route runs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=128)
    unit: str | None = Field(default=None, min_length=1, max_length=32)


class ProviderCallGrant(ProviderCallSpec):
    """A provider request the worker committed a durable slot for.

    ``call_id`` is a random handle for this attempt only; it is not the
    database slot's identifier and carries no authority by itself.
    """

    call_id: UUID


class ProviderCallEvidence(BaseModel):
    """What the route's adapter recorded against one granted request.

    - ``cost``: the supplier answered. ``native_id`` is its request identity;
      ``cost_usd`` the reported charge, or 0 with ``billable_units`` when a
      pinned unit tariff prices it; ``serving_model`` the model the response
      reported.
    - ``unbilled``: the adapter decided the request was not billed (for
      example an explicit capacity rejection).
    - ``unused``: the route finished, or refused before running, without
      sending this request.

    A granted request that was sent but has no evidence (a timeout, a crash,
    a lost answer) is simply absent from the answer, and its slot stays
    unresolved.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    call_id: UUID
    disposition: Literal["cost", "unbilled", "unused"]
    native_id: str | None = Field(default=None, min_length=1, max_length=256)
    cost_usd: Decimal | None = Field(default=None, ge=0)
    billable_units: int | None = Field(default=None, ge=0, lt=2**63)
    serving_model: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _shape(self) -> Self:
        """Cost evidence carries identity and cost; the others carry nothing."""
        if self.disposition == "cost":
            if (
                self.native_id is None
                or not self.native_id.strip()
                or self.cost_usd is None
            ):
                raise ValueError("cost evidence needs a native id and a cost")
        elif any(
            value is not None
            for value in (
                self.native_id,
                self.cost_usd,
                self.billable_units,
                self.serving_model,
            )
        ):
            raise ValueError(f"{self.disposition} evidence carries no accounting")
        return self


class ProviderCallCustody(Protocol):
    """The worker's side of one by-URL conversion's paid requests."""

    @property
    def grants(self) -> tuple[ProviderCallGrant, ...]:
        """The requests the route may make, each with a committed slot."""
        ...

    def report(self, *, evidence: Sequence[ProviderCallEvidence]) -> None:
        """Resolve the durable slots from the route's answer.

        A route calls this as soon as the other process answers, success or
        failure, before it returns or raises, so billed work is recorded even
        when the conversion itself fails.
        """
        ...


class RouteProviderCustody:
    """Durable slots for one by-URL conversion attempt, resolved from evidence."""

    def __init__(
        self, *, calls: Sequence[tuple[ProviderCallGrant, IssuedProviderCall]]
    ) -> None:
        """Bind each grant's handle to its committed slot."""
        self._calls = {grant.call_id: (grant, call) for grant, call in calls}
        self._grants = tuple(grant for grant, _ in calls)
        self._unused: set[UUID] = set()

    @property
    def grants(self) -> tuple[ProviderCallGrant, ...]:
        """The requests the route may make."""
        return self._grants

    def report(self, *, evidence: Sequence[ProviderCallEvidence]) -> None:
        """Resolve every slot the evidence names; refuse evidence for no slot.

        Every valid item is resolved before a refusal is raised, so one bad
        item cannot hide another request's cost. Repeated evidence for a slot
        goes to the slot's own duplicate and conflict records.
        """
        refused: ProviderCostEvidenceRejected | None = None
        for item in evidence:
            entry = self._calls.get(item.call_id)
            if entry is None:
                refused = refused or ProviderCostEvidenceRejected(
                    "provider evidence names no slot of this conversion"
                )
                continue
            _, call = entry
            try:
                if item.disposition == "cost":
                    assert item.native_id is not None
                    assert item.cost_usd is not None
                    call.record(
                        native_id=item.native_id,
                        cost_usd=item.cost_usd,
                        billable_units=item.billable_units,
                        serving_model=item.serving_model,
                    )
                else:
                    # "unused": no request left the route, so nothing was billed.
                    if item.disposition == "unused":
                        self._unused.add(item.call_id)
                    call.unbilled()
            except ProviderCostEvidenceRejected as error:
                refused = refused or error
        if refused is not None:
            raise refused

    def reported_unused(self) -> bool:
        """Whether the route reported a granted request as never sent.

        A successful paid conversion cannot have skipped its declared request.
        Such a report means a request ran outside the capture scope, so the
        worker refuses the result rather than seal a zero cost.
        """
        return bool(self._unused)


def issue_route_custody(
    *, specs: Sequence[ProviderCallSpec]
) -> RouteProviderCustody | None:
    """Commit one durable slot per declared request before a by-URL route runs.

    Returns None when the attempt has no provider dispatch custody (an
    unmetered or historical deployment): the route then runs as before and
    records nothing. Inside custody every declared request must get a slot.
    If one is refused, the slots already committed are resolved as unbilled,
    because no request was sent against them.
    """
    if not has_provider_dispatch_scope():
        return None
    calls: list[tuple[ProviderCallGrant, IssuedProviderCall]] = []
    try:
        for spec in specs:
            call = issue_provider_call(
                provider=spec.provider, model=spec.model, unit=spec.unit
            )
            if call is None:
                raise ProviderDispatchDenied(
                    "a by-URL route's provider request has no durable slot"
                )
            calls.append(
                (
                    ProviderCallGrant(
                        call_id=uuid4(),
                        provider=spec.provider,
                        model=spec.model,
                        unit=spec.unit,
                    ),
                    call,
                )
            )
    except BaseException:
        for _, call in calls:
            with suppress(Exception):
                call.unbilled()
        raise
    return RouteProviderCustody(calls=calls)


class ProviderCallCapture:
    """The other process's dispatch scope: only pre-issued requests may run.

    Bound by :func:`capture_provider_calls`. Each ``issue`` takes the first
    unused grant with the same provider, model and unit, or refuses with
    ``ProviderDispatchDenied`` before the adapter sends anything. Once the
    scope exits or its evidence is read, it refuses every further request, so
    a grant reported ``unused`` can never be taken afterwards. A grant is
    single-use: a route that sends the same conversion again (for example an
    HTTP retry to its service) must not reuse the grants; only a new worker
    attempt, with new slots, may retry.
    """

    def __init__(self, *, grants: Sequence[ProviderCallGrant]) -> None:
        """Start with every grant unused."""
        self._grants = tuple(grants)
        if len({grant.call_id for grant in self._grants}) != len(self._grants):
            raise ValueError("provider call grants must have distinct ids")
        self._issued: set[UUID] = set()
        self._evidence: dict[UUID, ProviderCallEvidence] = {}
        self._closed = False
        self._lock = threading.Lock()

    @property
    def version_id(self) -> UUID:
        """Not known here: the worker bound the slots to its source version."""
        raise ProviderDispatchDenied("captured provider calls carry no source version")

    def issue(self, *, provider: str, model: str, unit: str | None) -> _CapturedCall:
        """Hand out one pre-issued request, or refuse an unslotted one."""
        with self._lock:
            if self._closed:
                raise ProviderDispatchDenied("the provider call capture is closed")
            for grant in self._grants:
                if grant.call_id not in self._issued and (
                    grant.provider,
                    grant.model,
                    grant.unit,
                ) == (provider, model, unit):
                    self._issued.add(grant.call_id)
                    return _CapturedCall(capture=self, call_id=grant.call_id)
        raise ProviderDispatchDenied("provider request has no pre-issued slot")

    def evidence(self) -> tuple[ProviderCallEvidence, ...]:
        """Recorded evidence, plus ``unused`` for every grant never taken.

        A grant that was taken but never recorded (the request was sent and
        its answer lost) is omitted, so its slot stays unresolved. Reading the
        evidence closes the capture.
        """
        with self._lock:
            self._closed = True
            answer: list[ProviderCallEvidence] = []
            for grant in self._grants:
                recorded = self._evidence.get(grant.call_id)
                if recorded is not None:
                    answer.append(recorded)
                elif grant.call_id not in self._issued:
                    answer.append(
                        ProviderCallEvidence(
                            call_id=grant.call_id, disposition="unused"
                        )
                    )
            return tuple(answer)

    def close(self) -> None:
        """Refuse every further request."""
        with self._lock:
            self._closed = True

    def _resolve(self, *, evidence: ProviderCallEvidence) -> None:
        with self._lock:
            prior = self._evidence.get(evidence.call_id)
            if prior is not None and prior != evidence:
                raise ProviderCostEvidenceRejected(
                    "a provider request was resolved twice differently"
                )
            self._evidence[evidence.call_id] = evidence


@dataclass(frozen=True, slots=True)
class _CapturedCall:
    """One taken grant; records what the adapter saw, in memory."""

    capture: ProviderCallCapture
    call_id: UUID

    def record(
        self,
        *,
        native_id: str,
        cost_usd: Decimal,
        billable_units: int | None = None,
        serving_model: str | None = None,
    ) -> None:
        """Keep the supplier's identity, cost and units for the worker."""
        try:
            evidence = ProviderCallEvidence(
                call_id=self.call_id,
                disposition="cost",
                native_id=native_id,
                cost_usd=cost_usd,
                billable_units=billable_units,
                serving_model=serving_model,
            )
        except ValidationError as error:
            raise ProviderCostEvidenceRejected(
                "invalid managed provider accounting"
            ) from error
        self.capture._resolve(evidence=evidence)  # noqa: SLF001 - one owner

    def unbilled(self) -> None:
        """Keep the adapter's explicit unbilled decision."""
        self.capture._resolve(  # noqa: SLF001 - one owner
            evidence=ProviderCallEvidence(call_id=self.call_id, disposition="unbilled")
        )


@contextmanager
def capture_provider_calls(
    *, grants: Sequence[ProviderCallGrant] | None
) -> Iterator[ProviderCallCapture | None]:
    """Run a route's adapters against the worker's pre-issued slots.

    Enter it in the thread that runs the converter (the scope is a context
    variable). ``grants=None`` means the worker has no custody for this
    attempt: no scope is bound and adapters record nothing, as in an
    unmetered deployment. An empty tuple refuses every paid request.
    """
    if grants is None:
        with bind_provider_dispatch(scope=None):
            yield None
        return
    capture = ProviderCallCapture(grants=grants)
    try:
        with bind_provider_dispatch(scope=capture):
            yield capture
    finally:
        capture.close()
