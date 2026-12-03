"""D166 calibration harness: Wilson bounds, thresholds, the ledger, labels, states."""

from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import datetime
from datetime import UTC
from decimal import Decimal
import fcntl
import json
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
from benchmarks.d166_calibration.analyze import swap_outcome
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
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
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


def test_merge_threshold_is_the_smallest_observed_score_past_a_hard_negative() -> None:
    items = [
        *_scored("same", "same", 0.99, n=125),
        *_scored("same", "same", 0.90, n=20),
        *_scored("different", "same", 0.92, n=1),
    ]
    selection = select_merge_threshold(items=items)
    assert selection.threshold == 0.99  # the smallest observed score of the set
    assert selection.accepted == 125
    assert selection.recall == pytest.approx(125 / 145)


def test_published_cutoff_reproduces_the_analysed_decisions() -> None:
    items = [
        *_scored("same", "same", 0.97004, n=125),
        *_scored("different", "same", 0.97001),
    ]
    selection = select_merge_threshold(items=items)
    value = float(published(selection))  # the string written to benchmarks/d166.md
    assert published(selection) == "0.97004" and value == selection.threshold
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
    assert selection.threshold == 0.98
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
    assert selection.threshold == 0.99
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
        (_answer("same", 0.95), _answer("same", 0.97), False),
        (_answer("same", 0.95), _answer("same", 0.85), False),
        (_answer("different", 0.95), _answer("insufficient", 0.6), False),
        (_answer("insufficient", 0.5), _answer("insufficient", 0.7), False),
    ]
    assert order_swap_disagreement(pairs=pairs, settings=settings) == 0.5
    assert order_swap_disagreement(pairs=[], settings=settings) == 0.0


def test_order_swap_uses_the_guard_for_guarded_pairs() -> None:
    settings = IdentityConvergenceSettings(merge_threshold=0.9)
    # both orders are merge-worthy, but the swap falls below the guarded bar
    forward, reverse = _answer("same", 0.99), _answer("same", 0.95)
    assert swap_outcome(
        answer=forward, guarded=True, settings=settings, guarded_accept=0.98
    ) == ("guard_merged")
    assert swap_outcome(
        answer=reverse, guarded=True, settings=settings, guarded_accept=0.98
    ) == ("guard_refused")
    pairs = [(forward, reverse, True), (forward, reverse, False)]
    assert (
        order_swap_disagreement(pairs=pairs, settings=settings, guarded_accept=0.98)
        == 0.5
    )
    assert order_swap_disagreement(pairs=pairs, settings=settings) == 0.0


def _record(
    pair_id: str, label: str | None, stratum: str = "main", *, real: bool = True
) -> dict[str, Any]:
    return {
        **_pair(pair_id),
        "label": label,
        "stratum": stratum,
        "source": {"kind": "store", "store": "conv-26"}
        if real
        else {"kind": "synthetic", "class": "nickname"},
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


def _complete() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A fixture meeting both strata's minimums, answered correctly in both orders.

    Main: 150 `same` (50 real) and 100 `different` (all real); guarded: 130
    synthetic `same` and 60 real `different`.
    """
    fixture = [_record(f"s{i}", "same", real=i < 50) for i in range(150)]
    fixture += [_record(f"d{i}", "different") for i in range(100)]
    fixture += [_record(f"gs{i}", "same", "guarded", real=False) for i in range(130)]
    fixture += [_record(f"gd{i}", "different", "guarded") for i in range(60)]
    rows = []
    for record in fixture:
        choice = str(record["label"])
        rows += _both(record["pair_id"], _answer(choice, 0.99))
    return fixture, rows


def test_analyze_sets_ask_both_orders_above_tolerance_and_remeasures() -> None:
    fixture, rows = _complete()
    # ten swaps of `same` pairs fall to insufficient: 10 / 440 > 2 %
    swapped = {f"s{i}" for i in range(50, 60)}
    rows = [
        _row(row["pair_id"], "ba", _answer("insufficient", 0.6))
        if row["pair_id"] in swapped and row["order"] == "ba"
        else row
        for row in rows
    ]
    fixture += [_record("x", "ambiguous")]
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["provisional"] is False, report["reasons"]
    assert report["labelled"] == report["measured"] == 440
    assert report["order_swap_disagreement"] == pytest.approx(10 / 440)
    assert report["ask_both_orders"] is True
    assert report["single_order"]["merge"].accepted == 150
    # combined: the swapped ten are insufficient, 140 merges remain
    assert report["result"]["merge"].threshold == pytest.approx(0.99)
    assert report["result"]["merge"].accepted == 140
    assert report["result"]["guarded"].threshold is None  # no real guarded `same`
    by_source = report["by_source"]["merge"]
    assert (by_source["real"].accepted, by_source["real"].recall) == (50, 1.0)
    assert (by_source["synthetic"].accepted, by_source["synthetic"].correct) == (90, 90)
    assert by_source["synthetic"].recall == pytest.approx(90 / 100)
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "| `merge_threshold` | `0.99` | all | 140 |" in text
    assert "| `merge_threshold` | `0.99` | real | 50 |" in text
    assert "| `merge_threshold` | `0.99` | synthetic | 90 |" in text
    assert "| `guarded_merge_accept` | `unset` | all |" in text
    assert f"Question version `{IDENTITY_PAIR_QUESTION_VERSION}`" in text
    assert "typesafe/jev-1.14.0" in text


def test_analyze_is_provisional_while_a_labelled_pair_lacks_an_order() -> None:
    fixture, rows = _complete()
    rows = [row for row in rows if (row["pair_id"], row["order"]) != ("s0", "ba")]
    rows.append({"kind": "invalid", "pair_id": "s0", "order": "ba", "error": "bad"})
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["provisional"] is True
    assert (report["labelled"], report["measured"], report["missing"]) == (440, 439, 1)
    assert report["reasons"] == [
        "1 labelled pair(s) lack a valid answer in both orders"
    ]
    assert "result" not in report and "ask_both_orders" not in report
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "**Provisional.**" in text and "merge_threshold" not in text


def test_analyze_is_provisional_while_a_label_is_pending() -> None:
    fixture, rows = _complete()
    fixture.append(_record("pending", None))
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["provisional"] is True
    assert report["reasons"] == ["1 pair(s) are unlabelled or await adjudication"]


def test_analyze_enforces_each_stratum_s_labelled_minimums() -> None:
    fixture, rows = _complete()
    fixture = [record for record in fixture if record["pair_id"] not in {"s0", "gd0"}]
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["provisional"] is True
    assert report["reasons"] == [
        "the main stratum has 149 `same` and 100 `different` labels; it needs 150 "
        "and 100",
        "the guarded stratum has 130 `same` and 59 `different` labels; it needs 130 "
        "and 60",
    ]


def test_different_threshold_is_fitted_on_both_strata() -> None:
    fixture, rows = _complete()
    # every guarded `same` pair is answered `different` at the main pairs' score
    rows = [
        _row(row["pair_id"], row["order"], _answer("different", 0.99))
        if row["pair_id"].startswith("gs")
        else row
        for row in rows
    ]
    report = analyze(fixture=fixture, header=_header(fixture), rows=rows)
    assert report["result"]["different"].threshold is None
    main_only = [
        Scored(
            pair_id=f"d{i}",
            label="different",
            real=True,
            answer=_answer("different", 0.99),
        )
        for i in range(100)
    ]
    assert select_different_threshold(items=main_only).threshold == 0.99


def test_analyze_refuses_a_ledger_for_other_states_versions_or_mixed_models() -> None:
    fixture = [_record("s0", "same")]
    rows = _both("s0", _answer("same", 0.99))
    other = _header([_record("other", "same")])
    with pytest.raises(AnalysisRefusedError, match="fixture_states_sha256"):
        analyze(fixture=fixture, header=other, rows=rows)
    stale = {**_header(fixture), "question_version": "identity-pair-2000.01a"}
    with pytest.raises(AnalysisRefusedError, match="question_version"):
        analyze(fixture=fixture, header=stale, rows=rows)
    retired = [{**fixture[0], "renderer": "retired-renderer"}]
    with pytest.raises(AnalysisRefusedError, match="another question or renderer"):
        analyze(fixture=retired, header=_header(retired), rows=rows)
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
    return {
        "pair_id": pair_id,
        "question_version": IDENTITY_PAIR_QUESTION_VERSION,
        "renderer": IDENTITY_STATE_RENDERER_VERSION,
        "states": {"ab": state, "ba": _swap_state(state)},
    }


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
        (
            {"records": [{**_pair("p1"), "renderer": "retired-renderer"}]},
            "another question or renderer",
        ),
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
        retry=False,  # as the CLI builds it: one ledger attempt, one request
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


def test_the_reservation_is_request_bytes_plus_overhead(tmp_path: Path) -> None:
    state = _pair("p1")["states"]["ab"]
    tokens = len(request_bytes(model="jev-1.14.0", state=state)) + 512
    reserved = reservation(model="jev-1.14.0", state=state)
    assert reserved == tokens * Decimal("0.000000042")

    # a charge at the bound fits a budget of exactly one reservation
    at_bound = _run(
        tmp_path / "at.jsonl",
        _typesafe(lambda request: _typesafe_answer(input_tokens=tokens)),
        authorized_budget_usd=reserved,
    )
    assert at_bound["stopped"] == "budget" and at_bound["calls"] == 1
    _, rows = read_ledger(path=tmp_path / "at.jsonl")
    assert Decimal(rows[-1]["cost_usd"]) == reserved

    # one token above the bound is a hard stop
    above = _run(
        tmp_path / "above.jsonl",
        _typesafe(lambda request: _typesafe_answer(input_tokens=tokens + 1)),
    )
    assert above["stopped"] == "reservation_exceeded" and above["calls"] == 1


def test_one_ledger_attempt_is_one_request(tmp_path: Path) -> None:
    posts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posts.append(request)
        if len(posts) == 1:
            raise httpx.ReadTimeout("slow")
        return _typesafe_answer(input_tokens=500)

    path = tmp_path / "answers.jsonl"
    report = _run(path, _typesafe(handler), max_calls=1)
    assert report["stopped"] == "unresolved" and len(posts) == 1
    _, rows = read_ledger(path=path)
    assert [row["kind"] for row in rows] == ["pending", "unresolved"]
    with pytest.raises(RunRefusedError, match="unknown charge"):
        _run(path, _typesafe(handler))
    assert len(posts) == 1


def test_a_resume_asks_failed_orders_again_and_keeps_their_charges(
    tmp_path: Path,
) -> None:
    replies = iter(
        [
            httpx.Response(500, json={"usage": {"input_tokens": 500}}),
            *(_typesafe_answer(input_tokens=500) for _ in range(4)),
        ]
    )
    client = _typesafe(lambda request: next(replies))
    path = tmp_path / "answers.jsonl"
    assert _run(path, client)["stopped"] == "provider_error"
    # the failed attempt counts against the lifetime call limit
    limited = _run(path, client, max_calls=4)
    assert limited["stopped"] == "max_calls" and limited["calls"] == 3
    resumed = _run(path, client, max_calls=5)
    assert resumed["stopped"] is None and resumed["calls"] == 1
    _, rows = read_ledger(path=path)
    p1_ab = [
        row["kind"] for row in rows if (row["pair_id"], row["order"]) == ("p1", "ab")
    ]
    assert p1_ab == ["pending", "provider_error", "pending", "answer"]
    charged = [Decimal(row["cost_usd"]) for row in rows if "cost_usd" in row]
    assert charged == [500 * Decimal("0.000000042")] * 5


def test_an_invalid_order_is_asked_again_on_resume(tmp_path: Path) -> None:
    answers = iter(
        [
            {"identity": {"choice": "maybe"}},
            *(
                identity_answer(
                    choice="same", p_same=0.9, p_different=0.05, p_insufficient=0.05
                )
                for _ in range(4)
            ),
        ]
    )
    double = RecordingSystemOne(script=lambda state: next(answers))
    path = tmp_path / "answers.jsonl"
    assert _run(path, double)["calls"] == 4
    assert _run(path, double)["calls"] == 1
    assert double.calls[0].state == double.calls[4].state


def test_a_second_runner_is_refused_while_the_first_holds_the_lock(
    tmp_path: Path,
) -> None:
    path = tmp_path / "answers.jsonl"
    double = _double()
    with (tmp_path / "answers.jsonl.lock").open("a") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunRefusedError, match="only one may run"):
            _run(path, double)
        fcntl.flock(held.fileno(), fcntl.LOCK_UN)
    assert double.calls == [] and not path.exists()
    assert _run(path, double)["calls"] == 4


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
        records=[
            {
                "pair_id": "x",
                "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                "renderer": IDENTITY_STATE_RENDERER_VERSION,
                "states": {"ab": state, "ba": _swap_state(state)},
            }
        ],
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


def test_merge_labels_refuses_reused_labeller_ids() -> None:
    fixture = [{**_record("a", None), "labels": []}]

    def vote(labeller: str, label: str) -> list[dict[str, str]]:
        return [{"pair_id": "a", "labeller": labeller, "label": label, "rationale": ""}]

    with pytest.raises(ValueError, match="both vote files carry"):
        merge_labels(
            fixture=fixture,
            labellers=[vote("m1", "same"), vote("m1", "same")],
            adjudication=[],
        )
    with pytest.raises(ValueError, match="also labelled this pair"):
        merge_labels(
            fixture=fixture,
            labellers=[vote("m1", "same"), vote("m2", "different")],
            adjudication=vote("m2", "different"),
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
        "main|different": 100,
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


_COUNT_FEATURES: dict[str, Callable[[int, int], int]] = {
    "a": lambda a, b: a,
    "b": lambda a, b: b,
    "min": min,
    "max": max,
    "sum": lambda a, b: a + b,
    "difference": lambda a, b: abs(a - b),
    "equal": lambda a, b: int(a == b),
}


def _visible(record: Mapping[str, Any]) -> tuple[int, int, bool]:
    """What a shortcut could read from the rendered state: the two records'
    fact counts and whether a source title is a synthetic conversation's."""
    state = record["states"]["ab"]
    titles = [
        source["document"]
        for side in ("entity_a", "entity_b")
        for source in state[side]["sources"]
    ]
    return (
        len(state["entity_a"]["facts"]),
        len(state["entity_b"]["facts"]),
        any(title.startswith("Synthetic conversation") for title in titles),
    )


def _count_rules(records: Sequence[Mapping[str, Any]]) -> Iterator[list[bool]]:
    """Every ``feature >= cut`` rule's predictions, and their negations."""
    counts = [_visible(record)[:2] for record in records]
    for feature in _COUNT_FEATURES.values():
        for cut in range(0, 18):
            predicted = [feature(a, b) >= cut for a, b in counts]
            yield predicted
            yield [not value for value in predicted]


def _best_accuracy(records: Sequence[Mapping[str, Any]], label: str) -> float:
    truth = [record[label] == "same" for record in records]
    return max(
        sum(p == t for p, t in zip(predicted, truth, strict=True)) / len(truth)
        for predicted in _count_rules(records)
    )


@pytest.mark.parametrize("stratum", ["main", "guarded"])
def test_fact_counts_do_not_give_the_synthetic_label_away(stratum: str) -> None:
    records = [r for r in synthesize() if r["stratum"] == stratum]
    assert _best_accuracy(records, "expected") <= 0.70


@pytest.mark.parametrize("stratum", ["main", "guarded"])
def test_no_count_or_title_shortcut_separates_the_fixture_labels(stratum: str) -> None:
    records = [
        record
        for record in read_jsonl(path=FIXTURE)
        if record["stratum"] == stratum and record["label"] in {"same", "different"}
    ]
    # fact counts alone, over every labelled pair of the stratum
    assert _best_accuracy(records, "label") <= 0.70
    # within one title kind (synthetic titles are shared by both labels)
    synthetic = [record for record in records if _visible(record)[2]]
    assert _best_accuracy(synthetic, "label") <= 0.70
    # and no title or title-and-count rule, used as the merge decision, passes
    # the merge criterion: 125 merges and none labelled `different`
    titled = [_visible(record)[2] for record in records]
    for predicted in [titled, *_count_rules(records)]:
        merged = [
            record
            for record, count_rule, title in zip(
                records, predicted, titled, strict=True
            )
            if count_rule and title
        ]
        assert not (
            len(merged) >= 125 and all(record["label"] == "same" for record in merged)
        )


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
