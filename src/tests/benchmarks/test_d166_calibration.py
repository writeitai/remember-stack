"""D166 calibration harness: Wilson bounds, thresholds, the ledger, labels, states."""

from collections.abc import Mapping
from datetime import datetime
from datetime import UTC
from decimal import Decimal
import json
import math
from pathlib import Path
from typing import Any
from uuid import UUID

from benchmarks.d166_calibration.analyze import AnalysisRefusedError
from benchmarks.d166_calibration.analyze import analyze
from benchmarks.d166_calibration.analyze import markdown
from benchmarks.d166_calibration.analyze import order_swap_disagreement
from benchmarks.d166_calibration.analyze import published
from benchmarks.d166_calibration.analyze import Scored
from benchmarks.d166_calibration.analyze import select_different_threshold
from benchmarks.d166_calibration.analyze import select_guarded_merge_accept
from benchmarks.d166_calibration.analyze import select_merge_threshold
from benchmarks.d166_calibration.analyze import wilson_lower_bound
from benchmarks.d166_calibration.extract import extraction_job
from benchmarks.d166_calibration.extract import similarity_band
from benchmarks.d166_calibration.fixture import estimate
from benchmarks.d166_calibration.fixture import merge_labels
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.fixture import request_bytes
from benchmarks.d166_calibration.fixture import sample
from benchmarks.d166_calibration.fixture import sample_report
from benchmarks.d166_calibration.fixture import states_digest
from benchmarks.d166_calibration.fixture import write_jsonl
from benchmarks.d166_calibration.run import ledger_header
from benchmarks.d166_calibration.run import read_ledger
from benchmarks.d166_calibration.run import reservation
from benchmarks.d166_calibration.run import run
from benchmarks.d166_calibration.run import RunRefusedError
from benchmarks.d166_calibration.run import wire_model
from benchmarks.d166_calibration.synthesize import synthesize
import httpx
import pytest
from sqlalchemy import create_engine

from rememberstack.adapters.testing.systemone import identity_answer
from rememberstack.adapters.testing.systemone import RecordingSystemOne
from rememberstack.adapters.typesafe import TypeSafeSettings
from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
from rememberstack.spine.identity_convergence import _swap_state
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import PairAnswer
from rememberstack.spine.identity_convergence import verdict_outcome
from rememberstack.spine.profile_refresher import SalientFact

FIXTURE = Path(__file__).parents[3] / "benchmarks/d166_calibration/candidates.jsonl.gz"
RELEASE = "jev-1.14"


def _answer(choice: str, p: float) -> PairAnswer:
    rest = (1.0 - p) / 2
    return PairAnswer(
        choice=choice,
        p_same=p if choice == "same" else rest,
        p_different=p if choice == "different" else rest,
        p_insufficient=p if choice == "insufficient" else rest,
        confidence=p,
    )


def _scored(
    label: str, choice: str, p: float, *, real: bool = True, n: int = 1
) -> list[Scored]:
    return [
        Scored(
            pair_id=f"{label}-{choice}-{p}-{real}-{index}",
            label=label,
            real=real,
            answer=_answer(choice, p),
        )
        for index in range(n)
    ]


def _above(score: float) -> float:
    return math.nextafter(score, math.inf)


# --- Wilson ---------------------------------------------------------------------


def test_wilson_zero_errors_is_n_over_n_plus_z_squared() -> None:
    assert wilson_lower_bound(successes=125, n=125) == pytest.approx(125 / 128.8415)
    assert wilson_lower_bound(successes=125, n=125) >= 0.97
    assert wilson_lower_bound(successes=124, n=124) < 0.97
    assert wilson_lower_bound(successes=50, n=50) == pytest.approx(0.9286, abs=1e-4)


def test_wilson_known_value_and_empty() -> None:
    assert wilson_lower_bound(successes=8, n=10) == pytest.approx(0.4902, abs=1e-4)
    assert wilson_lower_bound(successes=0, n=0) == 0.0
    assert wilson_lower_bound(successes=73, n=73) >= 0.95
    assert wilson_lower_bound(successes=72, n=72) < 0.95


# --- merge_threshold -------------------------------------------------------------


def test_merge_threshold_needs_125_correct_merges() -> None:
    items = [
        *_scored("same", "same", 0.99, n=125),
        *_scored("same", "same", 0.80, n=10),
        *_scored("different", "different", 0.95, n=40),
    ]
    selection = select_merge_threshold(items=items)
    # the largest acceptance set (every same answer) already passes
    assert selection.threshold == 0.80
    assert selection.accepted == 135
    assert selection.recall == 1.0
    assert (
        select_merge_threshold(items=_scored("same", "same", 0.99, n=124)).threshold
        is None
    )


def test_merge_threshold_is_the_lowest_cutoff_above_a_hard_negative() -> None:
    items = [
        *_scored("same", "same", 0.99, n=125),
        *_scored("same", "same", 0.90, n=20),
        *_scored("different", "same", 0.92, n=1),
    ]
    selection = select_merge_threshold(items=items)
    assert selection.threshold == _above(0.92)
    assert selection.accepted == 125
    assert selection.recall == pytest.approx(125 / 145)


def test_published_cutoff_reproduces_the_analysed_decisions() -> None:
    items = [
        *_scored("same", "same", 0.97004, n=125),
        *_scored("different", "same", 0.97001),
    ]
    selection = select_merge_threshold(items=items)
    value = float(published(selection))  # the string written to benchmarks/d166.md
    assert value == selection.threshold and 0.97001 < value <= 0.97004
    settings = IdentityConvergenceSettings(merge_threshold=value)
    merged = [
        item
        for item in items
        if verdict_outcome(
            choice=item.answer.choice,
            p_same=item.answer.p_same,
            p_different=item.answer.p_different,
            settings=settings,
        )
        == "merge_worthy"
    ]
    assert len(merged) == selection.accepted == 125
    assert all(item.label == "same" for item in merged)


def test_merge_threshold_unset_when_a_hard_negative_sits_at_the_top() -> None:
    items = [*_scored("same", "same", 0.97, n=200), *_scored("different", "same", 0.99)]
    assert select_merge_threshold(items=items).threshold is None


def test_merge_threshold_ignores_insufficient_and_different_choices() -> None:
    items = [
        *_scored("same", "same", 0.96, n=125),
        *_scored("different", "insufficient", 0.99, n=5),
        *_scored("different", "different", 0.99, n=5),
    ]
    assert select_merge_threshold(items=items).threshold == 0.96


def test_recall_counts_every_labelled_positive() -> None:
    selection = select_merge_threshold(
        items=_scored("same", "same", 0.99, n=125), positives=126
    )
    assert selection.recall == pytest.approx(125 / 126)


# --- different_threshold ---------------------------------------------------------


def test_different_threshold_tolerates_errors_within_the_bound() -> None:
    items = [
        *_scored("different", "different", 0.98, n=200),
        *_scored("same", "different", 0.98, n=2),
        *_scored("same", "different", 0.70, n=30),
        *_scored("different", "different", 0.70, n=10),
    ]
    selection = select_different_threshold(items=items)
    assert selection.threshold == _above(0.70)
    assert selection.accepted == 202
    assert selection.lower_bound >= 0.95
    assert selection.recall == pytest.approx(200 / 210)


def test_different_threshold_boundary_at_73() -> None:
    assert select_different_threshold(
        items=_scored("different", "different", 0.9, n=73)
    ).threshold == pytest.approx(0.9)
    assert (
        select_different_threshold(
            items=_scored("different", "different", 0.9, n=72)
        ).threshold
        is None
    )


# --- guarded_merge_accept ---------------------------------------------------------


def test_guarded_accept_at_125_with_50_real_and_no_error() -> None:
    items = [
        *_scored("same", "same", 0.99, real=True, n=50),
        *_scored("same", "same", 0.99, real=False, n=75),
        *_scored("different", "same", 0.90, real=False, n=3),
    ]
    selection = select_guarded_merge_accept(items=items)
    assert selection.threshold == _above(0.90)
    assert selection.accepted == 125
    assert selection.real == 50


def test_guarded_accept_unset_below_125_or_50_real() -> None:
    too_few = _scored("same", "same", 0.99, real=True, n=124)
    assert select_guarded_merge_accept(items=too_few).threshold is None
    too_synthetic = [
        *_scored("same", "same", 0.99, real=True, n=49),
        *_scored("same", "same", 0.99, real=False, n=200),
    ]
    assert select_guarded_merge_accept(items=too_synthetic).threshold is None


def test_guarded_accept_unset_with_a_hard_negative_among_them() -> None:
    items = [
        *_scored("same", "same", 0.98, real=True, n=200),
        *_scored("different", "same", 0.99, real=True, n=1),
    ]
    assert select_guarded_merge_accept(items=items).threshold is None


# --- analyze ----------------------------------------------------------------------


def test_order_swap_disagreement_counts_outcome_changes() -> None:
    settings = IdentityConvergenceSettings(merge_threshold=0.9)
    pairs = [
        (_answer("same", 0.95), _answer("same", 0.97)),
        (_answer("same", 0.95), _answer("same", 0.85)),
        (_answer("different", 0.95), _answer("insufficient", 0.6)),
        (_answer("insufficient", 0.5), _answer("insufficient", 0.7)),
    ]
    assert order_swap_disagreement(pairs=pairs, settings=settings) == 0.5
    assert order_swap_disagreement(pairs=[], settings=settings) == 0.0


def _record(pair_id: str, label: str | None, stratum: str = "main") -> dict[str, Any]:
    return {
        "pair_id": pair_id,
        "label": label,
        "stratum": stratum,
        "source": {"kind": "store", "store": "conv-26"},
        "states": _pair(pair_id)["states"],
    }


def _row(
    pair_id: str, order: str, answer: PairAnswer, served: str = "jev-1.14.0"
) -> dict[str, Any]:
    return {
        "kind": "answer",
        "pair_id": pair_id,
        "order": order,
        "served_model": f"typesafe/{served}",
        "choice": answer.choice,
        "p_same": answer.p_same,
        "p_different": answer.p_different,
        "p_insufficient": answer.p_insufficient,
        "confidence": answer.confidence,
        "cost_usd": "0.00002",
    }


def _both(
    pair_id: str, forward: PairAnswer, reverse: PairAnswer | None = None
) -> list[dict[str, Any]]:
    return [_row(pair_id, "ab", forward), _row(pair_id, "ba", reverse or forward)]


def _header(fixture: list[dict[str, Any]]) -> dict[str, Any]:
    return ledger_header(records=fixture, route="typesafe", release=RELEASE)


def test_analyze_sets_ask_both_orders_above_tolerance_and_remeasures() -> None:
    fixture = [_record(f"s{index}", "same") for index in range(130)]
    fixture += [_record(f"d{index}", "different") for index in range(80)]
    fixture += [_record("x", "ambiguous"), _record("u", None)]
    rows = []
    for index in range(130):
        # five swaps fall to insufficient: 5 / 210 > 2 %
        reverse = _answer("insufficient", 0.6) if index < 5 else _answer("same", 0.99)
        rows += _both(f"s{index}", _answer("same", 0.99), reverse)
    for index in range(80):
        rows += _both(f"d{index}", _answer("different", 0.97))
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["provisional"] is False
    assert report["labelled"] == report["measured"] == 210
    assert report["order_swap_disagreement"] == pytest.approx(5 / 210)
    assert report["ask_both_orders"] is True
    assert report["single_order"]["merge"].accepted == 130
    # combined: the swapped five are insufficient, 125 merges remain
    assert report["result"]["merge"].threshold == pytest.approx(0.99)
    assert report["result"]["merge"].accepted == 125
    assert report["result"]["guarded"].threshold is None
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "`merge_threshold` | `0.99` | 125" in text
    assert "`guarded_merge_accept` | `unset`" in text
    assert f"Question version `{IDENTITY_PAIR_QUESTION_VERSION}`" in text
    assert "typesafe/jev-1.14.0" in text


def test_analyze_is_provisional_while_a_labelled_pair_lacks_an_order() -> None:
    fixture = [_record(f"s{index}", "same") for index in range(126)]
    rows = [
        row for index in range(125) for row in _both(f"s{index}", _answer("same", 0.99))
    ]
    rows.append(_row("s125", "ab", _answer("same", 0.99)))
    rows.append({"kind": "invalid", "pair_id": "s125", "order": "ba", "error": "bad"})
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["provisional"] is True
    assert (report["labelled"], report["measured"], report["missing"]) == (126, 125, 1)
    assert "result" not in report and "ask_both_orders" not in report
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "**Provisional.**" in text and "merge_threshold" not in text


def test_different_threshold_is_fitted_on_both_strata() -> None:
    fixture = [_record(f"d{index}", "different") for index in range(73)]
    fixture += [_record(f"g{index}", "same", "guarded") for index in range(140)]
    rows = [
        r for index in range(73) for r in _both(f"d{index}", _answer("different", 0.9))
    ]
    # guarded false cannot-links at the same score block the threshold
    rows += [
        r for index in range(140) for r in _both(f"g{index}", _answer("different", 0.9))
    ]
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["result"]["different"].threshold is None
    main_only = analyze(
        fixture=fixture[:73], header=_header(fixture[:73]), rows=rows[:146]
    )
    assert main_only["result"]["different"].threshold == pytest.approx(0.9)


def test_analyze_refuses_a_ledger_for_other_states_or_mixed_models() -> None:
    fixture = [_record("s0", "same")]
    rows = _both("s0", _answer("same", 0.99))
    other = _header([_record("other", "same")])
    with pytest.raises(AnalysisRefusedError, match="fixture_states_sha256"):
        analyze(fixture=fixture, header=other, rows=rows)
    stale = {**_header(fixture), "question_version": "identity-pair-2000.01a"}
    with pytest.raises(AnalysisRefusedError, match="question_version"):
        analyze(fixture=fixture, header=stale, rows=rows)
    mixed = [rows[0], _row("s0", "ba", _answer("same", 0.99), served="jev-1.15.0")]
    with pytest.raises(AnalysisRefusedError, match="several served models"):
        analyze(fixture=fixture, header=_header(fixture), rows=mixed)


# --- the paid run: recording double and a mocked TypeSafe transport ----------------


def _pair(pair_id: str) -> dict[str, Any]:
    state = {
        "entity_a": {"names": ["Kate"], "profile": "", "facts": [], "sources": []},
        "entity_b": {"names": ["Katherine"], "profile": "", "facts": [], "sources": []},
        "facts_linking_a_and_b": [],
    }
    return {"pair_id": pair_id, "states": {"ab": state, "ba": _swap_state(state)}}


def _double() -> RecordingSystemOne:
    def script(state: Mapping[str, Any]) -> Mapping[str, Any]:
        del state
        return identity_answer(
            choice="same", p_same=0.9, p_different=0.05, p_insufficient=0.05
        )

    return RecordingSystemOne(script=script, served_model="typesafe/jev-1.14.0")


def _run(path: Path, client: Any, **overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "records": [_pair("p1"), _pair("p2")],
        "client": client,
        "route": "typesafe",
        "release": RELEASE,
        "authorized_budget_usd": Decimal("1"),
        "max_calls": 100,
        "answers_path": path,
    }
    return run(**{**arguments, **overrides})


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"authorized_budget_usd": None}, "finite"),
        ({"authorized_budget_usd": Decimal("Infinity")}, "finite"),
        ({"authorized_budget_usd": Decimal("NaN")}, "finite"),
        ({"authorized_budget_usd": Decimal(0)}, "positive"),
        ({"max_calls": None}, "max-calls"),
        ({"max_calls": 0}, "max-calls"),
        ({"route": "openrouter"}, "typesafe"),
        ({"release": "jev-latest"}, "pinned"),
    ],
)
def test_run_refusals(tmp_path: Path, override: dict[str, Any], message: str) -> None:
    double = _double()
    with pytest.raises(RunRefusedError, match=message):
        _run(tmp_path / "answers.jsonl", double, **override)
    assert double.calls == []
    assert not (tmp_path / "answers.jsonl").exists()


def test_wire_model_matches_each_route_and_refuses_aliases() -> None:
    assert wire_model(release=RELEASE, route="typesafe") == "jev-1.14.0"
    assert wire_model(release=RELEASE, route="openrouter") == "typesafe/jev-1.14"
    for alias in ("jev-latest", "jev-1.14.0", "jev-01.2"):
        with pytest.raises(RunRefusedError):
            wire_model(release=alias, route="typesafe")


def test_run_asks_the_exact_question_in_both_orders_and_resumes(tmp_path: Path) -> None:
    double = _double()
    path = tmp_path / "answers.jsonl"
    report = _run(path, double)
    assert report["calls"] == 4 and report["stopped"] is None
    records = [_pair("p1"), _pair("p2")]
    assert [call.state for call in double.calls] == [
        records[0]["states"]["ab"],
        records[0]["states"]["ba"],
        records[1]["states"]["ab"],
        records[1]["states"]["ba"],
    ]
    assert all(call.questions == identity_question() for call in double.calls)
    assert {call.model for call in double.calls} == {"jev-1.14.0"}
    header, rows = read_ledger(path=path)
    assert header == ledger_header(records=records, route="typesafe", release=RELEASE)
    assert [row["kind"] for row in rows] == ["pending", "answer"] * 4
    answered = [row for row in rows if row["kind"] == "answer"]
    assert answered[0]["served_model"] == "typesafe/jev-1.14.0"
    assert answered[0]["choice"] == "same" and answered[0]["p_same"] == 0.9

    assert _run(path, double)["calls"] == 0 and len(double.calls) == 4
    with pytest.raises(RunRefusedError, match="another fixture"):
        _run(path, double, release="jev-1.15")


def test_run_stops_before_a_call_its_budget_cannot_cover(tmp_path: Path) -> None:
    double = _double()
    reserved = reservation(model="jev-1.14.0", state=_pair("p1")["states"]["ab"])
    # each recorded call costs $0.000004: room for two reservations, not three
    report = _run(
        tmp_path / "answers.jsonl",
        double,
        authorized_budget_usd=reserved + Decimal("0.000004") * 2 - Decimal("1e-12"),
    )
    assert report["stopped"] == "budget"
    assert report["calls"] == len(double.calls) == 2


def test_run_stops_at_max_calls_across_resumes(tmp_path: Path) -> None:
    double = _double()
    path = tmp_path / "answers.jsonl"
    assert _run(path, double, max_calls=3)["stopped"] == "max_calls"
    assert _run(path, double, max_calls=3)["calls"] == 0
    assert len(double.calls) == 3


def test_run_records_an_invalid_answer_without_stopping(tmp_path: Path) -> None:
    double = RecordingSystemOne(script=lambda state: {"identity": {"choice": "maybe"}})
    report = _run(tmp_path / "answers.jsonl", double)
    assert report["calls"] == 4 and report["stopped"] is None
    _, rows = read_ledger(path=tmp_path / "answers.jsonl")
    invalid = [row for row in rows if row["kind"] == "invalid"]
    assert len(invalid) == 4 and all("unknown option" in r["error"] for r in invalid)
    assert all(row["cost_usd"] == "0.000004" for row in invalid)


def _typesafe(handler: Any) -> TypeSafeSystemOneClient:
    return TypeSafeSystemOneClient(
        settings=TypeSafeSettings(
            route="typesafe", api_key="test-key", base_url="https://typesafe.test/v1"
        ),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _typesafe_answer(input_tokens: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "jev-1.14.0",
            "answers": identity_answer(
                choice="same", p_same=0.9, p_different=0.05, p_insufficient=0.05
            ),
            "usage": {"input_tokens": input_tokens, "output_tokens": 3},
        },
    )


def test_run_stops_when_a_charge_exceeds_its_reservation(tmp_path: Path) -> None:
    client = _typesafe(lambda request: _typesafe_answer(input_tokens=10_000_000))
    report = _run(tmp_path / "answers.jsonl", client)
    assert report["stopped"] == "reservation_exceeded" and report["calls"] == 1
    _, rows = read_ledger(path=tmp_path / "answers.jsonl")
    assert rows[-1]["kind"] == "answer" and rows[-1]["cost_usd"] == "0.420000000"


def test_run_records_a_billable_provider_error_and_stops(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(500, json={"usage": {"input_tokens": 500}})

    report = _run(tmp_path / "answers.jsonl", _typesafe(handler))
    assert report["stopped"] == "provider_error" and report["calls"] == 1
    _, rows = read_ledger(path=tmp_path / "answers.jsonl")
    assert rows[-1]["kind"] == "provider_error"
    assert rows[-1]["error_code"] == "http_500"
    assert Decimal(rows[-1]["cost_usd"]) == Decimal(500) * Decimal("0.000000042")
    assert report["spent_usd"] == "0.000021"


def test_an_unknown_charge_blocks_every_resume(tmp_path: Path) -> None:
    path = tmp_path / "answers.jsonl"
    client = _typesafe(lambda request: httpx.Response(401, text="bad key"))
    report = _run(path, client)
    assert report["stopped"] == "unresolved"
    _, rows = read_ledger(path=path)
    assert rows[-1]["kind"] == "unresolved" and rows[-1]["error_code"] == "http_401"
    with pytest.raises(RunRefusedError, match="unknown charge"):
        _run(path, _double())

    # a crash mid-call leaves a pending row: also blocked
    crashed = tmp_path / "crashed.jsonl"
    header = ledger_header(
        records=[_pair("p1"), _pair("p2")], route="typesafe", release=RELEASE
    )
    pending = {"kind": "pending", "pair_id": "p1", "order": "ab", "reserved_usd": "1"}
    crashed.write_text(json.dumps(header) + "\n" + json.dumps(pending) + "\n")
    with pytest.raises(RunRefusedError, match="unknown charge"):
        _run(crashed, _double())


def test_an_unexpected_error_is_recorded_unresolved_and_raised(tmp_path: Path) -> None:
    def script(state: Mapping[str, Any]) -> Mapping[str, Any]:
        raise KeyError("bug")

    with pytest.raises(KeyError):
        _run(tmp_path / "answers.jsonl", RecordingSystemOne(script=script))
    _, rows = read_ledger(path=tmp_path / "answers.jsonl")
    assert [row["kind"] for row in rows] == ["pending", "unresolved"]


# --- the state Jev receives ------------------------------------------------------------


class _Rows:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows


class _SourcesConnection:
    """Answers ``_build_states``' one source query from a fixed row list."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def execute(self, statement: Any, parameters: Any) -> _Rows:
        del statement, parameters
        return _Rows(self._rows)


def _engine_state() -> dict[str, Any]:
    """A state built by the engine's own ``_build_states``, as a run builds it."""
    from rememberstack.spine.identity_convergence import _Root  # noqa: PLC0415

    low, high = UUID(int=1), UUID(int=2)
    job = extraction_job(
        engine=create_engine("postgresql+psycopg://calibration@localhost:1/none"),
        settings=IdentityConvergenceSettings(),
        embedding_model="qwen/qwen3-embedding-8b",
    )
    roots = {
        entity_id: _Root(
            entity_id=entity_id,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            canonical_name=name,
            profile_summary=f"{name} works as a nurse.",
            profile_hash="hash",
            profiled=True,
            members=(entity_id,),
        )
        for entity_id, name in ((low, "Kate"), (high, "Katherine"))
    }
    salient = {
        low: (
            SalientFact(
                statement="Kate works as a nurse.",
                kind="observation",
                fact_id=UUID(int=10),
                endpoints=(low,),
            ),
            SalientFact(
                statement="Kate other:works with Katherine",
                kind="relation",
                fact_id=UUID(int=11),
                endpoints=(low, high),
            ),
        ),
        high: (
            SalientFact(
                statement="Katherine lives in Leeds.",
                kind="observation",
                fact_id=UUID(int=12),
                endpoints=(high,),
            ),
        ),
    }
    asserted = datetime(2023, 5, 8, tzinfo=UTC)
    connection = _SourcesConnection(
        [
            (
                "observation",
                UUID(int=10),
                "Kate said she is a nurse.",
                "LoCoMo conv-1 — session D1",
                asserted,
            ),
            (
                "relation",
                UUID(int=11),
                "Kate works with Katherine.",
                "LoCoMo conv-1 — session D2",
                asserted,
            ),
            (
                "observation",
                UUID(int=12),
                "Katherine moved to Leeds.",
                "LoCoMo conv-1 — session D3",
                None,
            ),
        ]
    )
    built = job._build_states(
        connection=connection,  # pyright: ignore[reportArgumentType]
        deployment_id=UUID(int=9),
        roots=roots,
        aliases={low: ("Kate", "Kate's"), high: ("Katherine",)},
        salient=salient,
        keys=[(low, high)],
    )
    return built.states[(low, high)]


def test_extraction_job_is_the_engine_job_and_cannot_call_a_provider() -> None:
    job = extraction_job(
        engine=create_engine("postgresql+psycopg://calibration@localhost:1/none"),
        settings=IdentityConvergenceSettings(),
        embedding_model="qwen/qwen3-embedding-8b",
    )
    assert isinstance(job, IdentityConvergence)
    with pytest.raises(RuntimeError, match="no provider calls"):
        job._systemone.evaluate(model="m", state={}, questions={})


def test_the_fixture_round_trip_sends_the_engine_request_byte_for_byte(
    tmp_path: Path,
) -> None:
    state = _engine_state()
    assert list(state["entity_a"]) == ["names", "profile", "facts", "sources"]
    assert state["facts_linking_a_and_b"] == ["Kate other:works with Katherine"]
    fixture = tmp_path / "fixture.jsonl.gz"
    write_jsonl(
        path=fixture,
        records=[{"pair_id": "x", "states": {"ab": state, "ba": _swap_state(state)}}],
    )
    sent: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return _typesafe_answer(input_tokens=500)

    client = _typesafe(handler)
    _run(tmp_path / "answers.jsonl", client, records=read_jsonl(path=fixture))
    harness = list(sent)
    sent.clear()
    # what the engine's _ask sends: the rendered state, then the swapped one
    for engine_state in (state, _swap_state(state)):
        client.evaluate(
            model="jev-1.14.0", state=engine_state, questions=identity_question()
        )
    assert harness == sent
    assert harness[0] == request_bytes(model="jev-1.14.0", state=state)


# --- labels, sample, synthesize, estimate ---------------------------------------------


def test_merge_labels_agreement_adjudication_and_construction() -> None:
    fixture = [
        {**_record(pair_id, ""), "label": None, "labels": []}
        for pair_id in ("a", "b", "c", "d")
    ]
    fixture.append(
        {
            "pair_id": "syn",
            "stratum": "main",
            "source": {"kind": "synthetic", "class": "nickname"},
            "expected": "same",
            "label": None,
            "labels": [],
        }
    )

    def lines(labeller: str, labels: dict[str, str]) -> list[dict[str, str]]:
        return [
            {"pair_id": key, "labeller": labeller, "label": value, "rationale": "r"}
            for key, value in labels.items()
        ]

    merged, report = merge_labels(
        fixture=fixture,
        labellers=[
            lines("m1", {"a": "same", "b": "same", "c": "ambiguous", "d": "same"}),
            lines(
                "m2",
                {"a": "same", "b": "different", "c": "ambiguous", "d": "different"},
            ),
        ],
        adjudication=lines("m3", {"b": "different"}),
    )
    labels = {record["pair_id"]: record["label"] for record in merged}
    assert labels == {
        "a": "same",
        "b": "different",
        "c": "ambiguous",
        "d": None,
        "syn": "same",
    }
    assert report["agreed"] == 2 and report["disagreed"] == 2
    assert report["agreement"] == 0.5
    assert report["awaiting_adjudication"] == 1
    by_id = {record["pair_id"]: record for record in merged}
    assert [vote["labeller"] for vote in by_id["b"]["labels"]] == ["m1", "m2", "m3"]
    assert by_id["syn"]["labels"][0]["labeller"] == "construction"
    with pytest.raises(ValueError, match="label must be one of"):
        merge_labels(
            fixture=fixture, labellers=[lines("m1", {"a": "yes"}), []], adjudication=[]
        )


def test_sample_round_robins_strata_and_keeps_every_synthetic() -> None:
    def real(pair_id: str, band: str, stratum: str = "main") -> dict[str, Any]:
        return {
            "pair_id": pair_id,
            "stratum": stratum,
            "source": {"kind": "store", "store": "conv-26"},
            "nominated_by": ["vector"],
            "similarity_band": band,
        }

    extracted = [real(f"big{index}", "vector:0.80-0.85") for index in range(10)]
    extracted += [real("small", "vector:0.95-1.00")]
    extracted += [
        real(f"g{index}", "spelling:0.30-0.50", "guarded") for index in range(3)
    ]
    synthetic = [
        {
            "pair_id": "syn",
            "stratum": "main",
            "source": {"kind": "synthetic", "class": "nickname"},
            "nominated_by": [],
            "similarity_band": "synthetic:nickname",
            "expected": "same",
        }
    ]
    chosen = sample(
        extracted=extracted, synthetic=synthetic, main_real=4, guarded_real=2
    )
    ids = [record["pair_id"] for record in chosen]
    assert "small" in ids and "syn" in ids
    assert sum(pair_id.startswith("big") for pair_id in ids) == 3
    assert sum(pair_id.startswith("g") for pair_id in ids) == 2
    assert all(record["label"] is None for record in chosen)
    report = sample_report(records=chosen)
    assert report["real_guarded_pairs"] == 2
    assert report["real_guarded_sufficient"] is False


def _guarded_synthetics() -> list[dict[str, Any]]:
    return [r for r in synthesize() if r["stratum"] == "guarded"]


def test_synthesize_is_deterministic_and_meets_the_plan() -> None:
    first, second = synthesize(), synthesize()
    assert first == second
    report = sample_report(records=first)
    assert report["synthetic_expected"] == {
        "main|different": 75,
        "main|same": 160,
        "guarded|different": 95,
        "guarded|same": 135,
    }
    for record in first:
        state = record["states"]["ab"]
        assert list(state) == ["entity_a", "entity_b", "facts_linking_a_and_b"]
        assert list(state["entity_a"]) == ["names", "profile", "facts", "sources"]
        assert record["states"]["ba"] == _swap_state(state)


def test_guarded_synthetics_cover_both_guards_with_matching_sizes() -> None:
    settings = IdentityConvergenceSettings()
    guards = set()
    for record in _guarded_synthetics():
        documents, members = record["closure_documents"], record["closure_members"]
        hub = min(documents) > settings.hub_document_cap
        closure = min(members) > settings.max_closure_members
        assert record["guard"] == ("hub" if hub else "closure" if closure else None)
        guards.add((record["guard"], record["expected"]))
    assert guards == {
        ("hub", "same"),
        ("hub", "different"),
        ("closure", "same"),
        ("closure", "different"),
    }


def test_fact_counts_do_not_give_the_guarded_label_away() -> None:
    pairs = [
        (
            len(record["states"]["ab"]["entity_a"]["facts"]),
            len(record["states"]["ab"]["entity_b"]["facts"]),
            record["expected"] == "same",
        )
        for record in _guarded_synthetics()
    ]
    features = {
        "a": lambda a, b: a,
        "b": lambda a, b: b,
        "min": min,
        "max": max,
        "sum": lambda a, b: a + b,
        "difference": lambda a, b: abs(a - b),
        "equal": lambda a, b: int(a == b),
    }
    best = 0.0
    for feature in features.values():
        values = [(feature(a, b), same) for a, b, same in pairs]
        for cut in range(0, 18):
            hits = sum((value >= cut) == same for value, same in values)
            best = max(best, hits / len(values), 1 - hits / len(values))
    assert best <= 0.70


def test_estimate_reserves_more_than_it_expects(tmp_path: Path) -> None:
    records = [_pair("p1"), _pair("p2")]
    path = tmp_path / "fixture.jsonl.gz"
    write_jsonl(path=path, records=records)
    report = estimate(records=read_jsonl(path=path), model="jev-1.14.0")
    assert report["calls"] == 4 and report["remeasure_calls"] == 0
    assert report["reserved_input_tokens"] > report["expected_input_tokens"]
    reserved = sum(
        (
            reservation(model="jev-1.14.0", state=record["states"][order])
            for record in records
            for order in ("ab", "ba")
        ),
        Decimal(0),
    )
    assert Decimal(report["reserved_usd"]) == reserved.quantize(Decimal("0.0001"))


def test_states_digest_ignores_labels_and_sees_states() -> None:
    record = {**_pair("p1"), "label": None}
    assert states_digest(records=[record]) == states_digest(
        records=[{**record, "label": "same"}]
    )
    changed = _pair("p1")
    changed["states"]["ab"]["entity_a"]["names"] = ["Kat"]
    assert states_digest(records=[record]) != states_digest(records=[changed])


def test_similarity_band_by_nomination_source() -> None:
    assert similarity_band(nominated_by=["vector"], spelling=0.0, vector=0.83) == (
        "vector:0.80-0.85"
    )
    assert similarity_band(nominated_by=["vector"], spelling=0.0, vector=1.0) == (
        "vector:0.95-1.00"
    )
    assert similarity_band(
        nominated_by=["spelling", "vector"], spelling=0.72, vector=0.9
    ) == ("spelling:0.70-0.90")
    assert similarity_band(nominated_by=["spelling"], spelling=0.1, vector=0.5) == (
        "spelling:phonetic"
    )


# --- the checked-in fixture -----------------------------------------------------------


def test_checked_in_fixture_is_labelled_and_meets_the_minimums() -> None:
    records = read_jsonl(path=FIXTURE)
    assert len({record["pair_id"] for record in records}) == len(records)
    assert all(
        record["label"] in {"same", "different", "ambiguous"} for record in records
    )
    labelled = [record for record in records if record["label"] != "ambiguous"]
    for stratum, minimum_pairs, minimum_same, minimum_different in (
        ("main", 300, 150, 100),
        ("guarded", 200, 130, 60),
    ):
        in_stratum = [record for record in labelled if record["stratum"] == stratum]
        assert len(in_stratum) >= minimum_pairs
        assert sum(record["label"] == "same" for record in in_stratum) >= minimum_same
        assert (
            sum(record["label"] == "different" for record in in_stratum)
            >= minimum_different
        )
    real = [record for record in records if record["source"]["kind"] == "store"]
    assert all(len(record["labels"]) >= 2 for record in real)
    assert {
        record["guard"] for record in records if record["stratum"] == "guarded"
    } == {"hub", "closure"}


def test_checked_in_fixture_keeps_the_renderer_order_and_current_synthetics() -> None:
    synthetic = {record["pair_id"]: record for record in synthesize()}
    for record in read_jsonl(path=FIXTURE):
        state = record["states"]["ab"]
        assert list(state) == ["entity_a", "entity_b", "facts_linking_a_and_b"]
        for side in ("entity_a", "entity_b"):
            assert list(state[side]) == ["names", "profile", "facts", "sources"]
            for source in state[side]["sources"]:
                assert list(source) == ["claim", "document", "date"]
        assert json.dumps(record["states"]["ba"]) == json.dumps(_swap_state(state))
        if record["source"]["kind"] == "synthetic":
            built = synthetic.pop(record["pair_id"])
            assert json.dumps(record["states"]) == json.dumps(built["states"])
            assert record["label"] == record["expected"] == built["expected"]
    assert synthetic == {}
