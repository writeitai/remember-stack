"""The slice-6 replay harness without a database (its PostgreSQL proof is in
``tests/spine/test_identity_convergence_pg.py``)."""

import argparse
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

from benchmarks.d166_calibration import __main__ as cli
from benchmarks.d166_calibration import replay
from benchmarks.d166_calibration.replay import _one_closure
from benchmarks.d166_calibration.replay import CallLimitReachedError
from benchmarks.d166_calibration.replay import CappedSystemOne
from benchmarks.d166_calibration.replay import store_labels
import pytest

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.adapters.testing import RecordingSystemOne

_A = UUID("00000000-0000-0000-0000-00000000000a")
_B = UUID("00000000-0000-0000-0000-00000000000b")


class _Answers:
    """A System One client that only counts the calls it receives."""

    def __init__(self) -> None:
        self.calls = 0

    def evaluate(self, **_: Any) -> str:
        self.calls += 1
        return "answer"


def test_capped_client_refuses_every_call_past_the_limit() -> None:
    inner = _Answers()
    capped = CappedSystemOne(client=inner, max_calls=2)  # type: ignore[arg-type]
    assert capped.evaluate(state={}) == "answer"
    assert capped.evaluate(state={}) == "answer"
    with pytest.raises(CallLimitReachedError, match="limit of 2"):
        capped.evaluate(state={})
    assert (capped.calls, inner.calls) == (2, 2)
    with pytest.raises(ValueError, match="positive"):
        CappedSystemOne(client=inner, max_calls=0)  # type: ignore[arg-type]


def test_store_labels_keep_only_this_stores_real_pairs() -> None:
    fixture = [
        {
            "pair_id": f"conv-1:{_A}:{_B}",
            "label": "different",
            "source": {"kind": "store", "store": "conv-1"},
        },
        {
            "pair_id": f"conv-2:{_A}:{_B}",
            "label": "same",
            "source": {"kind": "store", "store": "conv-2"},
        },
        {"pair_id": "synthetic-1", "label": "same", "source": {"kind": "synthetic"}},
    ]
    assert store_labels(fixture=fixture, store="conv-1") == {
        frozenset((_A, _B)): "different"
    }


def test_one_closure_needs_both_entities_on_one_active_root() -> None:
    pair = frozenset((_A, _B))
    assert _one_closure(pair=pair, root={_A: _A, _B: _A})
    assert not _one_closure(pair=pair, root={_A: _A, _B: _B})
    # entities absent from the store are not a merge
    assert not _one_closure(pair=pair, root={})


def test_replay_reports_and_binds_the_shipped_same_name_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = MagicMock()
    execute = engine.connect.return_value.__enter__.return_value.execute
    execute.return_value.scalar_one.return_value = _A
    monkeypatch.setenv("REMEMBERSTACK_IDENTITY_SAME_NAME_MERGE_THRESHOLD", "0.75")
    monkeypatch.setattr(replay, "identity_convergence_held", lambda **_: False)
    monkeypatch.setattr(replay, "prepare_identity_convergence", lambda **_: None)
    monkeypatch.setattr(
        replay,
        "_closures",
        lambda **_: replay._Closures(root={}, members={}, duplicates={}),
    )
    monkeypatch.setattr(replay, "_merges", lambda **_: {})
    settled = MagicMock()
    settled.as_dict.return_value = {"settled": True, "stopped_because": None}
    monkeypatch.setattr(replay, "converge_identities", lambda **_: settled)

    report = replay.replay_store(
        engine=engine,
        store="conv-1",
        fixture=[],
        systemone=CappedSystemOne(
            client=RecordingSystemOne(script=MagicMock(side_effect=AssertionError)),
            max_calls=1,
        ),
        wire_model="typesafe/jev-1.14",
        model_provider=FakeModelProvider(),
        embedding_model="fake-embed",
        max_wait_s=60.0,
    )
    assert report["settings"]["same_name_merge_threshold"] == 0.60
    query, parameters = execute.call_args.args
    assert query is replay.CURRENT_GUARD_REFUSALS
    assert parameters["same_name_merge_threshold"] == 0.60


@pytest.mark.parametrize(
    ("environment", "max_calls", "message"),
    [
        ({"REMEMBERSTACK_TYPESAFE_ROUTE": "openrouter"}, 10, "typesafe"),
        (
            {
                "REMEMBERSTACK_TYPESAFE_ROUTE": "typesafe",
                "REMEMBERSTACK_TYPESAFE_BASE_URL": "https://example.invalid/v1",
            },
            10,
            "sends states only to",
        ),
        ({"REMEMBERSTACK_TYPESAFE_ROUTE": "typesafe"}, 0, "positive --max-calls"),
    ],
)
def test_replay_refuses_before_building_any_client(
    monkeypatch: pytest.MonkeyPatch,
    environment: dict[str, str],
    max_calls: int,
    message: str,
) -> None:
    """Only TypeSafe's own endpoint, on the direct route, under a positive cap."""
    monkeypatch.delenv("REMEMBERSTACK_TYPESAFE_BASE_URL", raising=False)
    monkeypatch.setenv("REMEMBERSTACK_TYPESAFE_API_KEY", "test-key")
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    def no_client(**_: Any) -> None:
        raise AssertionError("a refused replay builds no client")

    monkeypatch.setattr(
        "rememberstack.adapters.typesafe.TypeSafeSystemOneClient", no_client
    )
    args = argparse.Namespace(
        database_url="postgresql+psycopg://replay@localhost:1/none",
        store="conv-1",
        fixture=Path("unused.jsonl"),
        max_calls=max_calls,
        max_wait_s=60.0,
    )
    with pytest.raises(SystemExit, match=message):
        cli._replay(args)  # noqa: SLF001
