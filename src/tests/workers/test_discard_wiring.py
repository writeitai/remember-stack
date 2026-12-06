"""D165 discard work: profile wiring, capture grammar, announcements, diagnostics."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import datetime
from datetime import UTC
from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

from fastapi import HTTPException
import pytest

from rememberstack.model import ClaimedWork
from rememberstack.model import ExpiredLease
from rememberstack.model import NonRetryableHandlerError
from rememberstack.model import ObjectStoreUnavailableError
from rememberstack.model import PipelineStage
from rememberstack.model import ProcessingTarget
from rememberstack.model import QueueRoute
from rememberstack.model import RunResultOutcome
from rememberstack.profiles.managed_storage_capture import _RAW_ATTEMPT
from rememberstack.spine.new_work import NewWork
from rememberstack.spine.new_work import record_new_work
from rememberstack.spine.work_ledger import WorkLedger
from rememberstack.workers.base import HandlerRegistry
from rememberstack.workers.base import Worker
from rememberstack.workers.discard import DiscardObjectHandler
from rememberstack.workers.discard import PERMANENT_FAILURE_ATTEMPTS

_OWNER = "6a3f0c2e-0000-4000-8000-000000000001"
_HASH = "ab" * 32


def test_storage_capture_classifies_a_fresh_key_as_an_unregistered_original() -> None:
    assert _RAW_ATTEMPT.fullmatch(f"{_OWNER}/{_HASH}/original.md")
    assert _RAW_ATTEMPT.fullmatch(f"{_OWNER}/{_HASH}/{'0f' * 16}/original.md")
    assert _RAW_ATTEMPT.fullmatch(f"{_OWNER}/{_HASH}/{'0f' * 16}/original")
    assert not _RAW_ATTEMPT.fullmatch(f"{_OWNER}/{_HASH}/{'0F' * 16}/original.md")
    assert not _RAW_ATTEMPT.fullmatch(f"{_OWNER}/{_HASH}/extra/original.md")


def test_the_self_host_profile_serves_discard_items_over_its_raw_store() -> None:
    import sqlalchemy

    from rememberstack.adapters.openrouter import OpenRouterSettings
    from rememberstack.profiles.selfhost import SelfHostProfile
    from rememberstack.profiles.selfhost import SelfHostSettings
    from rememberstack.profiles.selfhost import WORKER_CLASSES

    assert PipelineStage.DISCARD_OBJECT in WORKER_CLASSES["llm"]
    engine = sqlalchemy.create_engine("postgresql+psycopg://unused@127.0.0.1:1/none")
    raw = MagicMock()
    try:
        profile = SelfHostProfile(
            settings=SelfHostSettings(deployment_id=uuid4()),
            engine=engine,
            raw_store=raw,
            artifact_store=MagicMock(),
            corpusfs_store=MagicMock(),
            model_provider=MagicMock(),
            model_provider_settings=OpenRouterSettings(api_key="unused"),
        )
        handler = profile._handler(stage=PipelineStage.DISCARD_OBJECT)  # noqa: SLF001
    finally:
        engine.dispose()
    assert isinstance(handler, DiscardObjectHandler)
    assert handler._raw_store is raw  # noqa: SLF001


def test_work_a_refusal_committed_is_announced_when_the_route_raises() -> None:
    """A refusal commits its discard item, then raises; the item is announced."""
    from rememberstack.surfaces.http_api import _announce_new_work

    queue = MagicMock()
    item = uuid4()

    async def serve() -> None:
        requests = cast(
            AsyncGenerator[None],
            _announce_new_work(cast(Any, SimpleNamespace(task_queue=queue))),
        )
        await anext(requests)
        record_new_work(
            work=NewWork(
                processing_id=item,
                route=QueueRoute(
                    deployment_id=UUID(int=1),
                    stage=PipelineStage.DISCARD_OBJECT,
                    lane=None,
                ),
                not_before=None,
            )
        )
        with pytest.raises(HTTPException):
            await requests.athrow(HTTPException(status_code=409))

    asyncio.run(serve())
    queue.announce.assert_called_once()
    assert queue.announce.call_args.kwargs["processing_id"] == item


class _Ledger:
    lease_renewal_interval_s = 3600.0

    def __init__(self) -> None:
        self.error: str | None = None
        self.failed: dict[str, object] = {}

    def fail(self, **kwargs: object) -> datetime | None:
        self.error = cast(str, kwargs["error"])
        self.failed = kwargs
        # The real ledger dead-letters a non-retryable failure (returns None).
        return datetime(2026, 12, 1, tzinfo=UTC) if kwargs["retryable"] else None

    def reap_expired_leases(self, **_: object) -> tuple[ExpiredLease, ...]:
        return ()


class _Denied:
    def handle(self, **_: object) -> Any:
        raise PermissionError("cannot delete 6a3f/secret-plan.privateextension")


def test_a_non_outage_discard_failure_keeps_only_its_class() -> None:
    """D158 Rule 4: a provider message quoting the key never reaches the ledger."""
    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.DISCARD_OBJECT, handler=cast(Any, _Denied()))
    ledger = _Ledger()
    worker = Worker(ledger=cast(WorkLedger, ledger), registry=registry)
    result = worker.run_claimed(
        claimed=ClaimedWork(
            processing_id=uuid4(),
            deployment_id=UUID(int=1),
            target_kind=ProcessingTarget.RAW_OBJECT,
            target_id=uuid4(),
            stage=PipelineStage.DISCARD_OBJECT,
            component_version="discard-v1/x",
            content_hash="",
            lane=None,
            attempt=1,
            payload={"key": "6a3f/secret-plan.privateextension"},
        ),
        started_ns=0,
    )
    assert result.outcome is RunResultOutcome.RETRY_SCHEDULED
    assert ledger.error is not None
    assert ledger.error.startswith("PermissionError")
    assert "secret-plan" not in ledger.error
    assert "Traceback" not in ledger.error


class _KeptCatalog:
    def __init__(self) -> None:
        self.cleared: list[UUID] = []

    def raw_object_registered(self, *, deployment_id: UUID, key: str) -> bool:
        return True

    def clear_discard_key(self, *, processing_id: UUID) -> None:
        self.cleared.append(processing_id)


def test_a_kept_key_is_never_deleted_and_is_reported_without_the_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A previous release may keep a discarded key during a rolling upgrade."""
    catalog = _KeptCatalog()
    store = MagicMock()
    handler = DiscardObjectHandler(catalog=cast(Any, catalog), raw_store=store)
    work = ClaimedWork(
        processing_id=uuid4(),
        deployment_id=UUID(int=1),
        target_kind=ProcessingTarget.RAW_OBJECT,
        target_id=uuid4(),
        stage=PipelineStage.DISCARD_OBJECT,
        component_version="discard-v1/x",
        content_hash="",
        lane=None,
        attempt=1,
        payload={"key": f"{_OWNER}/{_HASH}/original.privateextension"},
    )
    with caplog.at_level("ERROR", logger="rememberstack"):
        handler.handle(work=work, meter=MagicMock())
    store.purge_objects.assert_not_called()
    assert catalog.cleared == [work.processing_id]
    (record,) = caplog.records
    assert record.__dict__["error_code"] == "discard_object_key_kept"
    assert record.__dict__["processing_id"] == str(work.processing_id)
    assert "privateextension" not in caplog.text


class _UnkeptCatalog:
    def __init__(self) -> None:
        self.cleared: list[UUID] = []

    def raw_object_registered(self, *, deployment_id: UUID, key: str) -> bool:
        return False

    def clear_discard_key(self, *, processing_id: UUID) -> None:
        self.cleared.append(processing_id)


class _RefusingStore:
    """A raw store whose delete fails the same way on every attempt."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def purge_objects(self, **_: object) -> int:
        self.calls += 1
        raise self.error


def _discard_work(*, attempt: int) -> ClaimedWork:
    return ClaimedWork(
        processing_id=uuid4(),
        deployment_id=UUID(int=1),
        target_kind=ProcessingTarget.RAW_OBJECT,
        target_id=uuid4(),
        stage=PipelineStage.DISCARD_OBJECT,
        component_version="discard-v1/x",
        content_hash="",
        lane=None,
        attempt=attempt,
        payload={"key": f"{_OWNER}/{_HASH}/original.privateextension"},
    )


def _denied() -> PermissionError:
    return PermissionError("DeleteObjectVersion denied for original.privateextension")


def _outage() -> ObjectStoreUnavailableError:
    return ObjectStoreUnavailableError(
        operation="DeleteObjects",
        cause_type="ClientError",
        provider_code="SlowDown",
        provider_status_code=503,
    )


def test_a_permanent_discard_failure_is_retried_before_its_third_attempt() -> None:
    """The first attempts keep the ordinary retry; the key stays on the item."""
    assert PERMANENT_FAILURE_ATTEMPTS == 3
    catalog = _UnkeptCatalog()
    for attempt in range(1, PERMANENT_FAILURE_ATTEMPTS):
        handler = DiscardObjectHandler(
            catalog=cast(Any, catalog), raw_store=cast(Any, _RefusingStore(_denied()))
        )
        with pytest.raises(PermissionError):
            handler.handle(work=_discard_work(attempt=attempt), meter=MagicMock())
    assert catalog.cleared == []


@pytest.mark.parametrize("attempt", [PERMANENT_FAILURE_ATTEMPTS, 40])
def test_a_permanent_discard_failure_dead_letters_from_its_third_attempt(
    attempt: int, caplog: pytest.LogCaptureFixture
) -> None:
    """The owner's rule: no weeks of once-a-minute retries for a refused delete.

    The worker dead-letters it and records only exception classes; the key
    stays on the item for a forget or an operator replay.
    """
    catalog = _UnkeptCatalog()
    handler = DiscardObjectHandler(
        catalog=cast(Any, catalog), raw_store=cast(Any, _RefusingStore(_denied()))
    )
    with pytest.raises(NonRetryableHandlerError) as caught:
        handler.handle(work=_discard_work(attempt=attempt), meter=MagicMock())
    assert isinstance(caught.value.__cause__, PermissionError)
    assert catalog.cleared == []

    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.DISCARD_OBJECT, handler=handler)
    ledger = _Ledger()
    worker = Worker(ledger=cast(WorkLedger, ledger), registry=registry)
    with caplog.at_level("WARNING", logger="rememberstack"):
        result = worker.run_claimed(
            claimed=_discard_work(attempt=attempt), started_ns=0
        )
    assert result.outcome is RunResultOutcome.DEAD_LETTERED
    assert ledger.failed["retryable"] is False
    assert ledger.error == (
        'NonRetryableHandlerError: {"cause_type": "PermissionError"}'
    )
    assert "privateextension" not in caplog.text
    (record,) = caplog.records
    assert record.levelname == "ERROR"
    assert record.__dict__["error_code"] == "worker_item_failed"


@pytest.mark.parametrize("attempt", [1, PERMANENT_FAILURE_ATTEMPTS, 400])
def test_an_outage_keeps_its_dependency_backoff_on_every_attempt(attempt: int) -> None:
    """An outage never dead-letters a discard: it only delays the delete."""
    handler = DiscardObjectHandler(
        catalog=cast(Any, _UnkeptCatalog()),
        raw_store=cast(Any, _RefusingStore(_outage())),
    )
    with pytest.raises(ObjectStoreUnavailableError):
        handler.handle(work=_discard_work(attempt=attempt), meter=MagicMock())

    registry = HandlerRegistry()
    registry.register(stage=PipelineStage.DISCARD_OBJECT, handler=handler)
    ledger = _Ledger()
    worker = Worker(ledger=cast(WorkLedger, ledger), registry=registry)
    result = worker.run_claimed(claimed=_discard_work(attempt=attempt), started_ns=0)
    assert result.outcome is RunResultOutcome.RETRY_SCHEDULED
    assert ledger.failed["retryable"] is True
    assert ledger.failed["dependency_unavailable"] is True
