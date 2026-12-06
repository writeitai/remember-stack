"""Receipts recorded while a database session is held are written after it."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from decimal import Decimal
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.engine import Engine

from rememberstack.model import ProviderCallUsage
from rememberstack.spine.surface_cost import open_surface_scope
from rememberstack.spine.surface_cost import receipts_after_release
from rememberstack.spine.surface_cost import SqlSurfaceCostRecorder
from rememberstack.spine.surface_cost import SurfaceCallSite
from rememberstack.spine.surface_cost import SurfaceCostKind
from rememberstack.spine.surface_cost import SurfaceCostOutcome
from rememberstack.spine.surface_cost import SurfaceCostUnrecordedError

_DEPLOYMENT = uuid4()


class _Recorder(SqlSurfaceCostRecorder):
    """Record ``persist`` calls instead of writing them."""

    def __init__(self, *, fail: set[int] | None = None) -> None:
        """Bind to a deployment without a database."""
        super().__init__(engine=cast(Engine, MagicMock()), deployment_id=_DEPLOYMENT)
        self.persisted: list[int] = []
        self._fail = fail or set()

    def persist(self, *, parameters: dict[str, object]) -> None:
        """Note the receipt's ordinal; fail the configured ones."""
        ordinal = cast(int, parameters["ordinal"])
        self.persisted.append(ordinal)
        if ordinal in self._fail:
            raise SurfaceCostUnrecordedError("no durable loss signal")


def _record(recorder: SqlSurfaceCostRecorder) -> None:
    """Record one successful provider call."""
    recorder.record(
        usage=ProviderCallUsage(
            model_name="toy",
            tokens_in=1,
            tokens_out=0,
            cost_usd=Decimal("0"),
            latency_ms=1,
        ),
        outcome=SurfaceCostOutcome.OK,
        call_site=SurfaceCallSite.SEARCH_CLAIMS,
        deployment_id=_DEPLOYMENT,
    )


def test_receipts_wait_for_the_outermost_release() -> None:
    """Nothing is written while any holder is open; all of it right after."""
    recorder = _Recorder()
    with open_surface_scope(surface=SurfaceCostKind.SEARCH):
        _record(recorder)
        assert recorder.persisted == [1]
        with receipts_after_release():
            _record(recorder)
            with receipts_after_release():
                _record(recorder)
            assert recorder.persisted == [1]
        assert recorder.persisted == [1, 2, 3]
        _record(recorder)
    assert recorder.persisted == [1, 2, 3, 4]


def test_a_receipt_after_the_release_is_written_at_once() -> None:
    """A context that outlived its holder never parks a receipt forever."""
    recorder = _Recorder()
    with open_surface_scope(surface=SurfaceCostKind.SEARCH):
        with receipts_after_release():
            inherited = copy_context()
        inherited.run(_record, recorder)
    assert recorder.persisted == [1]


def test_every_held_receipt_is_tried_before_the_failure_is_raised() -> None:
    """An unrecordable receipt fails the request, after the others are written."""
    recorder = _Recorder(fail={1})
    with open_surface_scope(surface=SurfaceCostKind.SEARCH):
        with pytest.raises(SurfaceCostUnrecordedError):
            with receipts_after_release():
                _record(recorder)
                _record(recorder)
    assert recorder.persisted == [1, 2]


def test_held_receipts_are_written_when_the_body_fails() -> None:
    """A failing read still pays for the provider calls it made."""
    recorder = _Recorder()
    with open_surface_scope(surface=SurfaceCostKind.SEARCH):
        with pytest.raises(ValueError, match="read failed"):
            with receipts_after_release():
                _record(recorder)
                raise ValueError("read failed")
    assert recorder.persisted == [1]


def test_inherited_threads_record_into_the_open_holder() -> None:
    """Sibling worker threads of one read share the holder's buffer."""
    recorder = _Recorder()
    with open_surface_scope(surface=SurfaceCostKind.SEARCH):
        with receipts_after_release():
            with ThreadPoolExecutor(max_workers=3) as pool:
                for future in [
                    pool.submit(copy_context().run, _record, recorder) for _ in range(3)
                ]:
                    future.result()
            assert recorder.persisted == []
        assert sorted(recorder.persisted) == [1, 2, 3]


def test_an_unrecordable_receipt_fails_the_read_even_when_the_read_failed() -> None:
    """Fail closed: the accounting failure is what the caller sees."""
    recorder = _Recorder(fail={1})
    with open_surface_scope(surface=SurfaceCostKind.SEARCH):
        with pytest.raises(SurfaceCostUnrecordedError) as raised:
            with receipts_after_release():
                _record(recorder)
                raise ValueError("read failed")
    assert isinstance(raised.value.__context__, ValueError)
    assert recorder.persisted == [1]
