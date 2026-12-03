"""D166 calibration harness: Wilson bounds, threshold selection, labels, the run."""

from collections.abc import Mapping
from decimal import Decimal
import json
from pathlib import Path
from typing import Any

from benchmarks.d166_calibration.analyze import analyze
from benchmarks.d166_calibration.analyze import markdown
from benchmarks.d166_calibration.analyze import order_swap_disagreement
from benchmarks.d166_calibration.analyze import Scored
from benchmarks.d166_calibration.analyze import select_different_threshold
from benchmarks.d166_calibration.analyze import select_guarded_merge_accept
from benchmarks.d166_calibration.analyze import select_merge_threshold
from benchmarks.d166_calibration.analyze import wilson_lower_bound
from benchmarks.d166_calibration.extract import similarity_band
from benchmarks.d166_calibration.fixture import estimate
from benchmarks.d166_calibration.fixture import estimated_tokens
from benchmarks.d166_calibration.fixture import merge_labels
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.fixture import sample
from benchmarks.d166_calibration.fixture import sample_report
from benchmarks.d166_calibration.fixture import write_jsonl
from benchmarks.d166_calibration.run import BudgetNotAuthorizedError
from benchmarks.d166_calibration.run import run
from benchmarks.d166_calibration.run import wire_model
from benchmarks.d166_calibration.synthesize import synthesize
import pytest

from rememberstack.adapters.testing.systemone import identity_answer
from rememberstack.adapters.testing.systemone import RecordingSystemOne
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import PairAnswer

FIXTURE = Path(__file__).parents[3] / "benchmarks/d166_calibration/candidates.jsonl.gz"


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
    label: str, choice: str, p: float, *, real: bool = True, n: int = 1, tag: str = ""
) -> list[Scored]:
    return [
        Scored(
            pair_id=f"{tag}{label}-{choice}-{p}-{index}",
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
    # at 0.80 all 135 merges are correct, which already passes
    assert selection.threshold == 0.80
    assert selection.accepted == 135
    assert selection.recall == 1.0

    boundary = select_merge_threshold(items=_scored("same", "same", 0.99, n=124))
    assert boundary.threshold is None


def test_merge_threshold_rises_above_every_hard_negative_merge() -> None:
    items = [
        *_scored("same", "same", 0.99, n=125),
        *_scored("same", "same", 0.90, n=20),
        *_scored("different", "same", 0.92, n=1),
    ]
    selection = select_merge_threshold(items=items)
    assert selection.threshold == 0.99
    assert selection.accepted == 125
    assert selection.recall == pytest.approx(125 / 145)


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


# --- order swap and analyze --------------------------------------------------------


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


def _record(pair_id: str, label: str, stratum: str = "main") -> dict[str, Any]:
    return {
        "pair_id": pair_id,
        "label": label,
        "stratum": stratum,
        "source": {"kind": "store", "store": "conv-26"},
    }


def _row(pair_id: str, order: str, answer: PairAnswer) -> dict[str, Any]:
    return {
        "pair_id": pair_id,
        "order": order,
        "release": "jev-1.14",
        "served_model": "typesafe/jev-1.14-20261120",
        "choice": answer.choice,
        "p_same": answer.p_same,
        "p_different": answer.p_different,
        "p_insufficient": answer.p_insufficient,
        "confidence": answer.confidence,
    }


def test_analyze_sets_ask_both_orders_above_tolerance_and_remeasures() -> None:
    fixture = [_record(f"s{index}", "same") for index in range(130)]
    fixture += [_record(f"d{index}", "different") for index in range(80)]
    fixture += [_record("x", "ambiguous"), _record("unanswered", "same")]
    answers = []
    for index in range(130):
        answers.append(_row(f"s{index}", "ab", _answer("same", 0.99)))
        # five swaps fall to insufficient: 5 / 210 > 2 %
        reverse = _answer("insufficient", 0.6) if index < 5 else _answer("same", 0.99)
        answers.append(_row(f"s{index}", "ba", reverse))
    for index in range(80):
        for order in ("ab", "ba"):
            answers.append(_row(f"d{index}", order, _answer("different", 0.97)))
    answers.append({"pair_id": "unanswered", "order": "ab", "error": "invalid"})
    report = analyze(fixture=fixture, answers=answers)
    assert report["labelled"] == 211
    assert report["measured"] == 210
    assert report["unanswered"] == 1
    assert report["order_swap_disagreement"] == pytest.approx(5 / 210)
    assert report["ask_both_orders"] is True
    assert report["single_order"]["merge"].accepted == 130
    # combined: the swapped five are insufficient, 125 merges remain
    assert report["result"]["merge"].threshold == pytest.approx(0.99)
    assert report["result"]["merge"].accepted == 125
    assert report["result"]["guarded"].threshold is None
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "`merge_threshold` | `0.9900` | 125" in text
    assert "`guarded_merge_accept` stays unset" in text
    assert "typesafe/jev-1.14-20261120" in text


# --- the paid run, with the recording double only ----------------------------------


def _pair(pair_id: str) -> dict[str, Any]:
    state = {
        "entity_a": {"names": ["Kate"], "profile": "", "facts": [], "sources": []},
        "entity_b": {"names": ["Katherine"], "profile": "", "facts": [], "sources": []},
        "facts_linking_a_and_b": [],
    }
    swapped = {
        "entity_a": state["entity_b"],
        "entity_b": state["entity_a"],
        "facts_linking_a_and_b": [],
    }
    return {"pair_id": pair_id, "states": {"ab": state, "ba": swapped}}


def _double() -> RecordingSystemOne:
    def script(state: Mapping[str, Any]) -> Mapping[str, Any]:
        del state
        return identity_answer(
            choice="same", p_same=0.9, p_different=0.05, p_insufficient=0.05
        )

    return RecordingSystemOne(script=script, served_model="typesafe/jev-1.14-test")


def test_run_refuses_without_an_authorized_budget(tmp_path: Path) -> None:
    double = _double()
    for budget in (None, Decimal(0)):
        with pytest.raises(BudgetNotAuthorizedError):
            run(
                records=[_pair("p1")],
                client=double,
                release="jev-1.14",
                model="typesafe/jev-1.14",
                authorized_budget_usd=budget,
                answers_path=tmp_path / "answers.jsonl",
            )
    assert double.calls == []


def test_run_asks_the_exact_question_in_both_orders_and_resumes(tmp_path: Path) -> None:
    double = _double()
    path = tmp_path / "answers.jsonl"
    records = [_pair("p1"), _pair("p2")]
    report = run(
        records=records,
        client=double,
        release="jev-1.14",
        model="typesafe/jev-1.14",
        authorized_budget_usd=Decimal("1"),
        answers_path=path,
    )
    assert report["calls"] == 4 and report["stopped"] is None
    assert [call.state for call in double.calls] == [
        records[0]["states"]["ab"],
        records[0]["states"]["ba"],
        records[1]["states"]["ab"],
        records[1]["states"]["ba"],
    ]
    assert all(call.questions == identity_question() for call in double.calls)
    assert {call.model for call in double.calls} == {"typesafe/jev-1.14"}
    rows = read_jsonl(path=path)
    assert [(row["pair_id"], row["order"]) for row in rows] == [
        ("p1", "ab"),
        ("p1", "ba"),
        ("p2", "ab"),
        ("p2", "ba"),
    ]
    assert rows[0]["served_model"] == "typesafe/jev-1.14-test"
    assert rows[0]["choice"] == "same" and rows[0]["p_same"] == 0.9
    assert rows[0]["question_version"] == "identity-pair-2026.11a"

    again = run(
        records=records,
        client=double,
        release="jev-1.14",
        model="typesafe/jev-1.14",
        authorized_budget_usd=Decimal("1"),
        answers_path=path,
    )
    assert again["calls"] == 0 and len(double.calls) == 4


def test_run_stops_at_the_budget(tmp_path: Path) -> None:
    double = _double()
    projected = estimated_tokens(state=_pair("p1")["states"]["ab"]) * Decimal(
        "0.000000042"
    )
    report = run(
        records=[_pair("p1"), _pair("p2")],
        client=double,
        # each recorded call costs $0.000004: room for two calls, not three
        authorized_budget_usd=projected + Decimal("0.000006"),
        release="jev-1.14",
        model="typesafe/jev-1.14",
        answers_path=tmp_path / "answers.jsonl",
    )
    assert report["stopped"] == "budget"
    assert report["calls"] == 2
    assert len(double.calls) == 2


def test_run_records_an_invalid_answer_without_stopping(tmp_path: Path) -> None:
    double = RecordingSystemOne(script=lambda state: {"identity": {"choice": "maybe"}})
    run(
        records=[_pair("p1")],
        client=double,
        release="jev-1.14",
        model="typesafe/jev-1.14",
        authorized_budget_usd=Decimal("1"),
        answers_path=tmp_path / "answers.jsonl",
    )
    rows = read_jsonl(path=tmp_path / "answers.jsonl")
    assert len(rows) == 2 and all("unknown option" in row["error"] for row in rows)


def test_wire_model_matches_each_route() -> None:
    assert wire_model(release="jev-1.14", route="typesafe") == "jev-1.14.0"
    assert wire_model(release="jev-1.14", route="openrouter") == "typesafe/jev-1.14"


# --- labels, sample, synthesize, estimate --------------------------------------------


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


def test_synthesize_is_deterministic_and_meets_the_plan() -> None:
    first, second = synthesize(), synthesize()
    assert first == second
    report = sample_report(records=first)
    assert report["synthetic_expected"] == {
        "main|different": 75,
        "main|same": 160,
        "guarded|different": 70,
        "guarded|same": 140,
    }
    for record in first:
        state = record["states"]["ab"]
        assert list(state) == ["entity_a", "entity_b", "facts_linking_a_and_b"]
        assert list(state["entity_a"]) == ["names", "profile", "facts", "sources"]
        assert record["states"]["ba"]["entity_a"] == state["entity_b"]
        assert record["stratum"] != "guarded" or min(record["closure_documents"]) > 3


def test_estimate_counts_both_orders(tmp_path: Path) -> None:
    records = [_pair("p1"), _pair("p2")]
    path = tmp_path / "fixture.jsonl.gz"
    write_jsonl(path=path, records=records)
    report = estimate(records=read_jsonl(path=path))
    assert report["calls"] == 4 and report["remeasure_calls"] == 0
    tokens = report["estimated_input_tokens"]
    assert Decimal(report["typesafe_usd"]) == (
        Decimal(tokens) * Decimal("0.000000042")
    ).quantize(Decimal("0.0001"))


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


def test_checked_in_fixture_is_labelled_and_meets_the_minimums() -> None:
    records = read_jsonl(path=FIXTURE)
    assert all(
        record["label"] in {"same", "different", "ambiguous"} for record in records
    )
    labelled = [record for record in records if record["label"] != "ambiguous"]
    for stratum, minimum_same, minimum_different in (
        ("main", 150, 100),
        ("guarded", 130, 60),
    ):
        in_stratum = [record for record in labelled if record["stratum"] == stratum]
        assert sum(record["label"] == "same" for record in in_stratum) >= minimum_same
        assert (
            sum(record["label"] == "different" for record in in_stratum)
            >= minimum_different
        )
    real = [record for record in records if record["source"]["kind"] == "store"]
    assert all(len(record["labels"]) >= 2 for record in real)
    assert len({record["pair_id"] for record in records}) == len(records)
    main = [record for record in records if record["stratum"] == "main"]
    guarded = [record for record in records if record["stratum"] == "guarded"]
    assert len(main) >= 300 and len(guarded) >= 200
    expected = json.dumps(sample_report(records=records)["synthetic_expected"])
    assert "guarded|same" in expected
