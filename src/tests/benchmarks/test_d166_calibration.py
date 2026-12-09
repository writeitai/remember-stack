"""D166 calibration harness: Wilson bounds, thresholds, the run, labels, states."""

from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from copy import deepcopy
from datetime import datetime
from datetime import UTC
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any
from uuid import UUID

from benchmarks.d166_calibration.analyze import _saved_answer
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
from benchmarks.d166_calibration.fixture import blind
from benchmarks.d166_calibration.fixture import estimate
from benchmarks.d166_calibration.fixture import export_votes
from benchmarks.d166_calibration.fixture import historical_locomo_source
from benchmarks.d166_calibration.fixture import labelling_state_sha256
from benchmarks.d166_calibration.fixture import merge_labels
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.fixture import remerge_embedded_labels
from benchmarks.d166_calibration.fixture import request_bytes
from benchmarks.d166_calibration.fixture import sample
from benchmarks.d166_calibration.fixture import sample_report
from benchmarks.d166_calibration.fixture import VOTE_FIELDS
from benchmarks.d166_calibration.fixture import write_jsonl
from benchmarks.d166_calibration.run import check_endpoint
from benchmarks.d166_calibration.run import run
from benchmarks.d166_calibration.run import RunRefusedError
from benchmarks.d166_calibration.run import state_sha256
from benchmarks.d166_calibration.run import wire_model
from benchmarks.d166_calibration.synthesize import synthesize
from benchmarks.d166_calibration.upgrade import upgrade_pairs
import httpx
import pytest
from sqlalchemy import create_engine

from rememberstack.adapters.testing.systemone import identity_answer
from rememberstack.adapters.testing.systemone import RecordingSystemOne
from rememberstack.adapters.typesafe import TypeSafeSettings
from rememberstack.adapters.typesafe import TypeSafeSystemOneClient
from rememberstack.model import ProviderCallError
from rememberstack.spine.entity_registry import normalized_lemma
from rememberstack.spine.identity_convergence import _swap_state
from rememberstack.spine.identity_convergence import closure_guard_refuses
from rememberstack.spine.identity_convergence import combine_orders
from rememberstack.spine.identity_convergence import hub_guard_refuses
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
from rememberstack.spine.identity_convergence import IdentityConvergence
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import is_same_name_pair
from rememberstack.spine.identity_convergence import merge_decision
from rememberstack.spine.identity_convergence import PairAnswer
from rememberstack.spine.identity_convergence import verdict_outcome
from rememberstack.spine.profile_refresher import SalientFact

FIXTURE = Path(__file__).parents[3] / "benchmarks/d166_calibration/candidates.jsonl.gz"
ANSWERS = FIXTURE.with_name("answers-2026-12-09.jsonl.gz")
RECORD = FIXTURE.parents[1] / "d166.md"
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


def test_merge_threshold_is_the_lowest_cutoff_above_a_hard_negative() -> None:
    items = [
        *_scored("same", "same", 0.99, n=125),
        *_scored("same", "same", 0.90, n=20),
        *_scored("different", "same", 0.92, n=1),
    ]
    selection = select_merge_threshold(items=items)
    # the lowest cutoff accepting exactly the 0.99 pairs
    assert selection.threshold == math.nextafter(0.92, math.inf)
    assert selection.accepted == 125
    assert selection.recall == pytest.approx(125 / 145)


def _merges(items: list[Scored], value: float) -> list[Scored]:
    """The pairs the engine merges at ``merge_threshold = value``."""
    settings = IdentityConvergenceSettings(merge_threshold=value)
    return [
        item
        for item in items
        if verdict_outcome(
            choice=item.answer.choice,
            p_same=item.answer.p_same,
            p_different=item.answer.p_different,
            settings=settings,
            same_name=False,
        )
        == "merge_worthy"
    ]


def test_d172_replays_the_recorded_answers_without_provider_calls() -> None:
    settings = IdentityConvergenceSettings.model_construct()
    assert settings.merge_threshold == 0.80
    assert settings.same_name_merge_threshold == 0.60
    assert settings.different_threshold == 0.90
    assert settings.ask_both_orders and settings.guarded_merge_accept is None
    saved = {
        (row["pair_id"], row["order"]): _saved_answer(row=row)
        for row in read_jsonl(path=ANSWERS)
    }

    def outcome(answer: PairAnswer, *, same_name: bool) -> str:
        return verdict_outcome(
            choice=answer.choice,
            p_same=answer.p_same,
            p_different=answer.p_different,
            settings=settings,
            same_name=same_name,
        )

    def can_merge(answer: PairAnswer, *, guard_kind: str | None) -> bool:
        return (
            merge_decision(
                p_same=answer.p_same,
                guard_kind=guard_kind,
                guarded_merge_accept=None,
                auto_merge=True,
            )[0]
            == "merged"
        )

    old_eligible = new_eligible = old_merges = new_merges = 0
    old_links: list[str] = []
    new_links: list[str] = []
    for row in read_jsonl(path=FIXTURE):
        label = row["label"]
        if label not in {"same", "different"}:
            continue
        pair_id = row["pair_id"]
        forward, reverse = saved[pair_id, "ab"], saved[pair_id, "ba"]
        assert forward is not None and reverse is not None, pair_id
        both = combine_orders(first=forward, second=reverse)
        selective = both if forward.choice == "same" else forward
        state = row["states"]["ab"]
        same_name = is_same_name_pair(
            low_name=normalized_lemma(surface=state["entity_a"]["names"][0]),
            high_name=normalized_lemma(surface=state["entity_b"]["names"][0]),
        )
        old = outcome(both, same_name=False)
        new = outcome(selective, same_name=same_name)
        assert (new == "merge_worthy") == (
            outcome(both, same_name=same_name) == "merge_worthy"
        ), pair_id
        if label == "different":
            assert outcome(selective, same_name=True) != "merge_worthy", pair_id
            assert outcome(selective, same_name=False) != "merge_worthy", pair_id
        hub = closure = False
        if row["source"]["kind"] != "real_split":
            low_documents, high_documents = row["closure_documents"]
            low_members, high_members = row["closure_members"]
            hub = hub_guard_refuses(
                survivor_documents=low_documents,
                absorbed_documents=high_documents,
                cap=settings.hub_document_cap,
            )
            closure = closure_guard_refuses(
                survivor_members=low_members,
                absorbed_members=high_members,
                cap=settings.max_closure_members,
            )
        closure_guard = "closure" if closure else None
        if old == "merge_worthy":
            old_eligible += 1
            old_merges += can_merge(both, guard_kind="hub" if hub else closure_guard)
        if new == "merge_worthy":
            new_eligible += 1
            new_merges += can_merge(
                selective, guard_kind="hub" if hub and not same_name else closure_guard
            )
        if old == "different":
            old_links.append(label)
        if new == "different":
            new_links.append(label)

    assert (new_eligible, old_eligible) == (221, 193)
    assert (new_merges, old_merges) == (138, 98)
    assert (len(new_links), new_links.count("different")) == (294, 293)
    assert (len(old_links), old_links.count("different")) == (272, 271)


def test_checked_in_answers_reproduce_the_recorded_thresholds() -> None:
    fixture, rows = read_jsonl(path=FIXTURE), read_jsonl(path=ANSWERS)
    report = analyze(fixture=fixture, rows=rows)
    assert not report["provisional"], report["reasons"]
    assert report["ask_both_orders"] is True
    result = report["result"]
    assert result["merge"].threshold == 0.36
    assert result["merge"].accepted == result["merge"].correct == 242
    assert result["different"].threshold == 0.35
    assert result["guarded"].threshold is None

    provenance = {
        row["pair_id"]: row["label"]
        for row in fixture
        if row["pair_id"].startswith("synthetic:provenance:")
    }
    assert len(provenance) == 4
    assert {
        (row["pair_id"], row["order"]): row["choice"]
        for row in rows
        if row["pair_id"] in provenance
    } == {
        (pair_id, order): label
        for pair_id, label in provenance.items()
        for order in ("ab", "ba")
    }

    rendered = markdown(
        report=report,
        fixture_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        answers_sha256=hashlib.sha256(ANSWERS.read_bytes()).hexdigest(),
    )
    # The CLI heading uses today's date; the record keeps the measurement date.
    assert "### Calibration run, 2026-12-09\n" + rendered.split("\n", 1)[
        1
    ] in RECORD.read_text(encoding="utf-8")


@pytest.mark.parametrize(("accepted", "rejected"), [(0.97004, 0.97001), (0.99, 0.80)])
def test_published_cutoff_is_the_lowest_and_reproduces_the_decisions(
    accepted: float, rejected: float
) -> None:
    items = [
        *_scored("same", "same", accepted, n=125),
        *_scored("different", "same", rejected),
    ]
    selection = select_merge_threshold(items=items)
    value = float(published(selection))  # the string written to benchmarks/d166.md
    assert value == selection.threshold == math.nextafter(rejected, math.inf)
    merged = _merges(items, value)
    assert len(merged) == selection.accepted == 125
    assert all(item.label == "same" for item in merged)
    # the reverse order's scores, anywhere above the rejected one, decide alike
    reverse = [
        Scored(
            pair_id=item.pair_id,
            label=item.label,
            real=item.real,
            answer=_answer("same", (rejected + accepted) / 2)
            if item.label == "same"
            else item.answer,
        )
        for item in items
    ]
    assert len(_merges(reverse, value)) == 125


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
    assert selection.threshold == math.nextafter(0.70, math.inf)
    assert (selection.accepted, selection.correct) == (202, 200)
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
    selection = select_guarded_merge_accept(items=items, merge_threshold=0.5)
    assert selection.threshold == math.nextafter(0.90, math.inf)
    assert selection.accepted == 125
    assert selection.real == 50


def test_guarded_accept_unset_below_125_or_50_real() -> None:
    too_few = _scored("same", "same", 0.99, real=True, n=124)
    assert (
        select_guarded_merge_accept(items=too_few, merge_threshold=0.5).threshold
        is None
    )
    too_synthetic = [
        *_scored("same", "same", 0.99, real=True, n=49),
        *_scored("same", "same", 0.99, real=False, n=200),
    ]
    assert (
        select_guarded_merge_accept(items=too_synthetic, merge_threshold=0.5).threshold
        is None
    )


def test_guarded_accept_unset_with_a_hard_negative_among_them() -> None:
    items = [
        *_scored("same", "same", 0.98, real=True, n=200),
        *_scored("different", "same", 0.99, real=True, n=1),
    ]
    assert (
        select_guarded_merge_accept(items=items, merge_threshold=0.5).threshold is None
    )


def test_guarded_acceptance_needs_the_merge_threshold_first() -> None:
    items = _scored("same", "same", 0.95, real=True, n=200)
    assert (
        select_guarded_merge_accept(items=items, merge_threshold=0.99).threshold is None
    )
    # the search starts at the merge threshold, the lowest effective cutoff
    passing = select_guarded_merge_accept(items=items, merge_threshold=0.9)
    assert passing.threshold == 0.9 and passing.accepted == 200


def test_guarded_search_starts_at_the_merge_threshold() -> None:
    items = [
        *_scored("same", "same", 0.99, real=True, n=50),
        *_scored("same", "same", 0.99, real=False, n=75),
    ]
    selection = select_guarded_merge_accept(items=items, merge_threshold=0.95)
    assert selection.threshold == 0.95 and selection.accepted == 125
    # with a hard negative at 0.97 the next cutoff is just above it
    blocked = [*items, *_scored("different", "same", 0.97, real=True)]
    assert select_guarded_merge_accept(
        items=blocked, merge_threshold=0.95
    ).threshold == math.nextafter(0.97, math.inf)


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
        "pair_id": pair_id,
        "order": order,
        "state_sha256": state_sha256(_pair(pair_id)["states"][order]),
        "release": RELEASE,
        "route": "typesafe",
        "requested_model": "jev-1.14.0",
        "question_version": IDENTITY_PAIR_QUESTION_VERSION,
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


def _complete() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A fixture meeting both strata's minimums, answered correctly in both orders.

    Main: 150 `same` (50 real) and 150 `different` (all real), 300 in all;
    guarded: 130 synthetic `same` and 70 real `different`, 200 in all.
    """
    fixture = [_record(f"s{i}", "same", real=i < 50) for i in range(150)]
    fixture += [_record(f"d{i}", "different") for i in range(150)]
    fixture += [_record(f"gs{i}", "same", "guarded", real=False) for i in range(130)]
    fixture += [_record(f"gd{i}", "different", "guarded") for i in range(70)]
    rows = []
    for record in fixture:
        choice = str(record["label"])
        rows += _both(record["pair_id"], _answer(choice, 0.99))
    return fixture, rows


def test_analyze_sets_ask_both_orders_above_tolerance_and_remeasures() -> None:
    fixture, rows = _complete()
    # eleven swaps of `same` pairs fall to insufficient: 11 / 500 > 2 %
    swapped = {f"s{i}" for i in range(50, 61)}
    rows = [
        _row(row["pair_id"], "ba", _answer("insufficient", 0.6))
        if row["pair_id"] in swapped and row["order"] == "ba"
        else row
        for row in rows
    ]
    fixture += [_record("x", "ambiguous")]
    report = analyze(fixture=fixture, rows=rows)
    assert report["provisional"] is False, report["reasons"]
    assert report["labelled"] == report["measured"] == 500
    assert report["order_swap_disagreement"] == pytest.approx(11 / 500)
    assert report["ask_both_orders"] is True
    assert report["single_order"]["merge"].accepted == 150
    # combined: the swapped eleven are insufficient, 139 merges remain
    assert report["result"]["merge"].threshold == pytest.approx(0.99)
    assert report["result"]["merge"].accepted == 139
    assert report["result"]["guarded"].threshold is None  # no real guarded `same`
    by_source = report["by_source"]["merge"]
    assert (by_source["real"].accepted, by_source["real"].recall) == (50, 1.0)
    assert (by_source["synthetic"].accepted, by_source["synthetic"].correct) == (89, 89)
    assert by_source["synthetic"].recall == pytest.approx(89 / 100)
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "| `merge_threshold` | `0.99` | all | 139 |" in text
    assert "| `merge_threshold` | `0.99` | real | 50 |" in text
    assert "| `merge_threshold` | `0.99` | synthetic | 89 |" in text
    assert "| `guarded_merge_accept` | `unset` | all |" in text
    assert f"Question version `{IDENTITY_PAIR_QUESTION_VERSION}`" in text
    assert "typesafe/jev-1.14.0" in text
    # every row names exactly the requested wire id: none proves its model
    assert report["served_as_requested"] == report["rows"] == 1000
    assert "possibly the adapter's fallback" in text


def test_analyze_is_provisional_while_a_labelled_pair_lacks_an_order() -> None:
    fixture, rows = _complete()
    rows = [row for row in rows if (row["pair_id"], row["order"]) != ("s0", "ba")]
    invalid = {**_row("s0", "ba", _answer("same", 0.99)), "error": "bad"}
    rows.append({key: value for key, value in invalid.items() if key != "choice"})
    report = analyze(fixture=fixture, rows=rows)
    assert report["provisional"] is True
    assert (report["labelled"], report["measured"], report["missing"]) == (500, 499, 1)
    assert report["reasons"] == [
        "1 labelled pair(s) lack a valid answer in both orders"
    ]
    assert "result" not in report and "ask_both_orders" not in report
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "**Provisional.**" in text and "merge_threshold" not in text


def test_saved_answers_are_revalidated_by_the_engine() -> None:
    fixture, rows = _complete()
    rows = [
        {**row, "p_same": 1.5}
        if (row["pair_id"], row["order"]) == ("s0", "ab")
        else row
        for row in rows
    ]
    report = analyze(fixture=fixture, rows=rows)
    assert report["provisional"] is True
    assert report["missing"] == 1


def test_a_missing_probability_is_a_missing_order_and_confidence_is_optional() -> None:
    fixture, rows = _complete()

    def drop(row: dict[str, Any], key: str) -> dict[str, Any]:
        return {name: value for name, value in row.items() if name != key}

    rows = [
        drop(row, "p_same")
        if (row["pair_id"], row["order"]) == ("s0", "ab")
        else drop(row, "confidence")
        if (row["pair_id"], row["order"]) == ("s1", "ab")
        else row
        for row in rows
    ]
    report = analyze(fixture=fixture, rows=rows)
    assert report["missing"] == 1  # s0; s1's confidence is inferred


def test_answers_from_another_release_publish_nothing() -> None:
    fixture, rows = _complete()
    wrong = [{**row, "served_model": "typesafe/jev-1.15.0"} for row in rows]
    with pytest.raises(AnalysisRefusedError, match="did not serve the pinned release"):
        analyze(fixture=fixture, rows=wrong)


def test_openrouter_analysis_binds_route_wire_model_and_build() -> None:
    fixture, rows = _complete()
    build = "typesafe/jev-1.14-20261014"
    routed = [
        {
            **row,
            "route": "openrouter",
            "requested_model": "typesafe/jev-1.14",
            "served_model": build,
        }
        for row in rows
    ]
    report = analyze(fixture=fixture, rows=routed)
    assert report["measured"] == len(fixture)
    assert report["served_model"] == build
    assert "OpenRouter route" in markdown(
        report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64
    )
    for bad, message in (
        ([rows[0], *routed[1:]], "mixed routes"),
        ([{**routed[0], "route": "unknown"}], "invalid route"),
        ([{**routed[0], "requested_model": "jev-1.14.0"}], "did not ask"),
        ([{**routed[0], "served_model": "typesafe/jev-1.14.0"}], "did not serve"),
        (
            [routed[0], {**routed[1], "served_model": "typesafe/jev-1.14-20261015"}],
            "served_models",
        ),
    ):
        with pytest.raises(AnalysisRefusedError, match=message):
            analyze(fixture=fixture, rows=bad)


def test_deployment_settings_do_not_change_the_analysis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, rows = _complete()
    # a hard negative merged at the top score leaves merge_threshold unset, so
    # the order-swap measure and the guarded floor fall back to the default
    fixture.append(_record("bad", "different"))
    rows += _both("bad", _answer("same", 0.99))
    # eleven swaps fall between an overridden 0.75 and the shipped 0.80
    swapped = {f"s{i}" for i in range(11)}
    rows = [
        _row(row["pair_id"], "ba", _answer("same", 0.78))
        if row["pair_id"] in swapped and row["order"] == "ba"
        else row
        for row in rows
    ]

    def text() -> str:
        report = analyze(fixture=fixture, rows=rows)
        assert report["result"]["merge"].threshold is None
        assert report["ask_both_orders"] is True  # judged at the shipped 0.80
        return markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)

    shipped = text()
    monkeypatch.setenv("REMEMBERSTACK_IDENTITY_MERGE_THRESHOLD", "0.75")
    monkeypatch.setenv("REMEMBERSTACK_IDENTITY_DIFFERENT_THRESHOLD", "0.5")
    assert text() == shipped


def test_analyze_is_provisional_while_a_label_is_pending() -> None:
    fixture, rows = _complete()
    fixture.append(_record("pending", None))
    report = analyze(fixture=fixture, rows=rows)
    assert report["provisional"] is True
    assert report["reasons"] == ["1 pair(s) are unlabelled or await adjudication"]


def test_analyze_enforces_each_stratum_s_labelled_minimums() -> None:
    fixture, rows = _complete()
    fixture = [record for record in fixture if record["pair_id"] not in {"s0", "gd0"}]
    rows = [row for row in rows if row["pair_id"] not in {"s0", "gd0"}]
    report = analyze(fixture=fixture, rows=rows)
    assert report["provisional"] is True
    # main misses a per-label minimum; guarded meets both but misses its total
    assert report["reasons"] == [
        "the main stratum has 299 labelled pairs, 149 `same` and 150 `different`; "
        "it needs 300, 150 and 100",
        "the guarded stratum has 199 labelled pairs, 130 `same` and 69 "
        "`different`; it needs 200, 130 and 60",
    ]


def test_analyze_excludes_ambiguous_pairs_from_the_totals() -> None:
    fixture, rows = _complete()
    fixture = [
        {**record, "label": "ambiguous"} if record["pair_id"] == "d0" else record
        for record in fixture
    ]
    report = analyze(fixture=fixture, rows=rows)
    assert report["reasons"] == [
        "the main stratum has 299 labelled pairs, 150 `same` and 149 `different`; "
        "it needs 300, 150 and 100"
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
    report = analyze(fixture=fixture, rows=rows)
    assert report["result"]["different"].threshold is None
    text = markdown(report=report, fixture_sha256="f" * 64, answers_sha256="a" * 64)
    assert "| `different_threshold` | `unset` | all | n/a | n/a | n/a | n/a |" in text
    assert "`different_threshold` stays unset (the default applies)" in text
    # the shipped 0.9 is measured instead: every answer here clears it, and
    # the 130 guarded `same` pairs are wrongly cannot-linked
    fallback = report["fallback"]["different"]
    assert (fallback.threshold, fallback.accepted, fallback.correct) == (0.9, 350, 220)
    assert "| `different_threshold` | `0.9` | 350 | 220 |" in text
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


def test_analyze_refuses_answers_to_other_states_versions_or_models() -> None:
    fixture = [_record("s0", "same")]
    rows = _both("s0", _answer("same", 0.99))
    with pytest.raises(AnalysisRefusedError, match="another state"):
        analyze(fixture=[_record("other", "same")], rows=rows)
    stale = [{**rows[0], "question_version": "identity-pair-2000.01a"}, rows[1]]
    with pytest.raises(AnalysisRefusedError, match="asked with question"):
        analyze(fixture=fixture, rows=stale)
    retired = [{**fixture[0], "renderer": "retired-renderer"}]
    with pytest.raises(AnalysisRefusedError, match="another question or renderer"):
        analyze(fixture=retired, rows=rows)
    mixed = [rows[0], _row("s0", "ba", _answer("same", 0.99), served="jev-1.15.0")]
    with pytest.raises(AnalysisRefusedError, match="several served_models"):
        analyze(fixture=fixture, rows=mixed)
    releases = [rows[0], {**rows[1], "release": "jev-1.15"}]
    with pytest.raises(AnalysisRefusedError, match="several releases"):
        analyze(fixture=fixture, rows=releases)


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
        "max_calls": 100,
        "answers_path": path,
    }
    return run(**{**arguments, **overrides})


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"max_calls": None}, "max-calls"),
        ({"max_calls": 0}, "max-calls"),
        ({"route": "unsupported"}, "invalid route"),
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


def test_run_asks_the_exact_question_in_both_orders(tmp_path: Path) -> None:
    double = _double()
    path = tmp_path / "answers.jsonl"
    report = _run(path, double)
    # the spend is summed from the receipts: $0.000004 per recorded call
    assert report == {"calls": 4, "spent_usd": "0.000016", "stopped": None}
    records = [_pair("p1"), _pair("p2")]
    assert [call.state for call in double.calls] == [
        records[0]["states"]["ab"],
        records[0]["states"]["ba"],
        records[1]["states"]["ab"],
        records[1]["states"]["ba"],
    ]
    assert all(call.questions == identity_question() for call in double.calls)
    assert {call.model for call in double.calls} == {"jev-1.14.0"}
    rows = read_jsonl(path=path)
    assert [(row["pair_id"], row["order"]) for row in rows] == [
        ("p1", "ab"),
        ("p1", "ba"),
        ("p2", "ab"),
        ("p2", "ba"),
    ]
    assert rows[0]["served_model"] == "typesafe/jev-1.14.0"
    assert rows[0]["choice"] == "same" and rows[0]["p_same"] == 0.9
    assert rows[0]["state_sha256"] == state_sha256(records[0]["states"]["ab"])
    assert rows[0]["release"] == RELEASE

    # a re-run starts from scratch
    assert _run(path, double)["calls"] == 4
    assert len(read_jsonl(path=path)) == 4 and len(double.calls) == 8


def test_openrouter_run_saves_requested_model_and_route(tmp_path: Path) -> None:
    double = _double()
    path = tmp_path / "answers.jsonl"
    assert _run(path, double, route="openrouter")["calls"] == 4
    assert {call.model for call in double.calls} == {"typesafe/jev-1.14"}
    rows = read_jsonl(path=path)
    assert {(row["route"], row["requested_model"]) for row in rows} == {
        ("openrouter", "typesafe/jev-1.14")
    }


def test_run_stops_at_max_calls(tmp_path: Path) -> None:
    double = _double()
    assert _run(tmp_path / "answers.jsonl", double, max_calls=3) == {
        "calls": 3,
        "spent_usd": "0.000012",
        "stopped": "max_calls",
    }
    assert (
        len(double.calls) == 3 and len(read_jsonl(path=tmp_path / "answers.jsonl")) == 3
    )


def test_run_records_an_invalid_answer_without_stopping(tmp_path: Path) -> None:
    double = RecordingSystemOne(script=lambda state: {"identity": {"choice": "maybe"}})
    assert _run(tmp_path / "answers.jsonl", double)["calls"] == 4
    rows = read_jsonl(path=tmp_path / "answers.jsonl")
    assert len(rows) == 4 and all("unknown option" in row["error"] for row in rows)
    assert all(row["cost_usd"] == "0.000004" for row in rows)


def test_a_provider_failure_stops_the_run_after_writing_earlier_answers(
    tmp_path: Path,
) -> None:
    replies = iter([_typesafe_answer(input_tokens=500), httpx.Response(401, text="no")])
    with pytest.raises(ProviderCallError):
        _run(tmp_path / "answers.jsonl", _typesafe(lambda request: next(replies)))
    rows = read_jsonl(path=tmp_path / "answers.jsonl")
    assert [(row["pair_id"], row["order"]) for row in rows] == [("p1", "ab")]


def test_a_billed_provider_failure_keeps_its_receipt(tmp_path: Path) -> None:
    replies = iter(
        [
            _typesafe_answer(input_tokens=500),
            httpx.Response(503, json={"usage": {"input_tokens": 700}}),
        ]
    )
    with pytest.raises(ProviderCallError):
        _run(tmp_path / "answers.jsonl", _typesafe(lambda request: next(replies)))
    rows = read_jsonl(path=tmp_path / "answers.jsonl")
    assert [(row["pair_id"], row["order"]) for row in rows] == [
        ("p1", "ab"),
        ("p1", "ba"),
    ]
    assert "choice" not in rows[1] and rows[1]["status_code"] == 503
    assert rows[1]["tokens_in"] == 700 and rows[1]["cost_usd"] == "0.000029400"


def test_the_paid_run_only_talks_to_typesafe_itself() -> None:
    check_endpoint(base_url="https://api.typesafe.ai/v1")
    check_endpoint(base_url="https://api.typesafe.ai/v1/")
    check_endpoint(base_url="https://openrouter.ai/api/v1/", route="openrouter")
    with pytest.raises(RunRefusedError, match="REMEMBERSTACK_OPENROUTER_BASE_URL"):
        check_endpoint(base_url="https://api.typesafe.ai/v1", route="openrouter")

    for other in ("https://proxy.example/v1", "http://api.typesafe.ai/v1"):
        with pytest.raises(RunRefusedError, match="sends states only to"):
            check_endpoint(base_url=other)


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


# --- the state Jev receives ------------------------------------------------------------


class _SourcesConnection:
    """Answers the provenance query with fixed live carrying versions."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def execute(self, statement: Any, parameters: Any) -> "_SourcesConnection":
        del statement, parameters
        return self

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows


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
            normalized_name=normalized_lemma(surface=name),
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
            {
                "claim_id": UUID(int=10 + index),
                "version_id": UUID(int=index),
                "doc_id": UUID(int=index),
                "source_kind": "upload",
                "tags": [],
                "claim_text": claim,
                "version_title": f"LoCoMo conv-1 — session D{index + 1}",
                "asserted_at": asserted if index < 2 else None,
                "source_path": None,
                "source_uri": None,
                "file_name": None,
                "authors": [],
            }
            for index, claim in enumerate(
                (
                    "Kate said she is a nurse.",
                    "Kate works with Katherine.",
                    "Katherine moved to Leeds.",
                )
            )
        ]
    )
    built = job._build_states(
        connection=connection,  # pyright: ignore[reportArgumentType]
        deployment_id=UUID(int=9),
        roots=roots,
        aliases={low: ("Kate", "Kate's"), high: ("Katherine",)},
        salient=salient,
        keys=[(low, high)],
        sources_by_fact={
            (fact.kind, fact.fact_id): fact.fact_id
            for rows in salient.values()
            for fact in rows
        },
    )
    return built[(low, high)]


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
            {
                "pair_id": key,
                "labeller": labeller,
                "label": value,
                "rationale": "r",
                "state_sha256": labelling_state_sha256(_pair(key)["states"]["ab"]),
            }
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
        cross_check=lines("x1", {"a": "same", "b": "same", "c": "ambiguous"}),
    )
    labels = {record["pair_id"]: record["label"] for record in merged}
    assert labels == {
        "a": "same",  # the Claude consensus and the cross-family label agree
        "b": "excluded",  # they disagree
        "c": "ambiguous",
        "d": None,  # awaits adjudication
        "syn": "same",
    }
    assert report["agreed"] == 2 and report["disagreed"] == 2
    assert report["agreement"] == 0.5
    assert report["awaiting_adjudication"] == 1
    assert (report["cross_agreed"], report["excluded_by_cross_check"]) == (2, 1)
    by_id = {record["pair_id"]: record for record in merged}
    assert [vote["labeller"] for vote in by_id["b"]["labels"]] == [
        "m1",
        "m2",
        "m3",
        "x1",
    ]
    awaiting, report = merge_labels(
        fixture=fixture,
        labellers=[lines("m1", {"a": "same"}), lines("m2", {"a": "same"})],
        adjudication=[],
        cross_check=[],
    )
    assert awaiting[0]["label"] is None and report["awaiting_cross_check"] == 1
    assert by_id["syn"]["labels"][0]["labeller"] == "construction"
    with pytest.raises(ValueError, match="label must be one of"):
        merge_labels(
            fixture=fixture,
            labellers=[lines("m1", {"a": "yes"}), []],
            adjudication=[],
            cross_check=[],
        )


def test_merge_labels_refuses_reused_labeller_ids() -> None:
    fixture = [{**_record("a", None), "labels": []}]

    def vote(labeller: str, label: str) -> list[dict[str, str]]:
        state = labelling_state_sha256(_pair("a")["states"]["ab"])
        return [
            {
                "pair_id": "a",
                "labeller": labeller,
                "label": label,
                "rationale": "",
                "state_sha256": state,
            }
        ]

    with pytest.raises(ValueError, match="both vote files carry"):
        merge_labels(
            fixture=fixture,
            labellers=[vote("m1", "same"), vote("m1", "same")],
            adjudication=[],
            cross_check=[],
        )
    with pytest.raises(ValueError, match="also labelled this pair"):
        merge_labels(
            fixture=fixture,
            labellers=[vote("m1", "same"), vote("m2", "different")],
            adjudication=vote("m2", "different"),
            cross_check=[],
        )
    with pytest.raises(ValueError, match="cross-family labeller reuses"):
        merge_labels(
            fixture=fixture,
            labellers=[vote("m1", "same"), vote("m2", "same")],
            adjudication=[],
            cross_check=vote("m1", "same"),
        )


def test_merge_labels_refuses_votes_on_another_state() -> None:
    record = {**_record("a", None), "labels": []}

    def vote(labeller: str, state: Mapping[str, Any]) -> list[dict[str, str]]:
        return [
            {
                "pair_id": "a",
                "labeller": labeller,
                "label": "same",
                "rationale": "",
                "state_sha256": labelling_state_sha256(state),
            }
        ]

    shown = record["states"]["ab"]
    blinded = blind(record)["states"]["ab"]
    merged, _ = merge_labels(  # the plain and the blinded state both count
        fixture=[record],
        labellers=[vote("m1", shown), vote("m2", shown)],
        adjudication=[],
        cross_check=vote("x1", blinded),
    )
    assert merged[0]["label"] == "same"
    assert merged[0]["labels"][0]["state_sha256"] == labelling_state_sha256(shown)
    renamed = {**shown, "entity_a": {**shown["entity_a"], "names": ["Kat"]}}
    with pytest.raises(ValueError, match="another state than the fixture's"):
        merge_labels(
            fixture=[record],
            labellers=[vote("m1", renamed), vote("m2", shown)],
            adjudication=[],
            cross_check=vote("x1", shown),
        )


def test_merge_labels_requires_every_vote_field() -> None:
    vote = {"pair_id": "a", "labeller": "m1", "label": "same", "rationale": ""}
    with pytest.raises(ValueError, match="state_sha256"):
        merge_labels(
            fixture=[{**_record("a", None), "labels": []}],
            labellers=[[vote], []],
            adjudication=[],
            cross_check=[],
        )


def test_sample_round_robins_strata_and_keeps_every_synthetic() -> None:
    def real(pair_id: str, band: str, stratum: str = "main") -> dict[str, Any]:
        return {
            **_pair(pair_id),
            "stratum": stratum,
            "source": {"kind": "store", "store": "conv-26"},
            "nominated_by": ["vector"],
            "similarity_band": band,
        }

    extracted = [
        real(f"conv-26:big{index}:x", "vector:0.80-0.85") for index in range(10)
    ]
    extracted += [real("conv-26:small:x", "vector:0.95-1.00")]
    extracted += [
        real(f"conv-26:g{index}:x", "spelling:0.30-0.50", "guarded")
        for index in range(3)
    ]
    synthetic = [
        {
            **_pair("syn"),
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
    assert "conv-26:small:x" in ids and "syn" in ids
    assert sum(pair_id.startswith("conv-26:big") for pair_id in ids) == 3
    assert sum(pair_id.startswith("conv-26:g") for pair_id in ids) == 2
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
        "main|different": 162,
        "main|same": 162,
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


_REAL_TITLE = re.compile(r"LoCoMo conv-\d+ — session D\d+")
_SYNTHETIC_TITLE = re.compile(r"Conversation \d+ — session D\d+")


def _sources(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    state = record["states"]["ab"]
    return [s for side in ("entity_a", "entity_b") for s in state[side]["sources"]]


_FORMAT_RULES: dict[str, Callable[[Mapping[str, Any]], bool]] = {
    "title shape": lambda record: any(
        _SYNTHETIC_TITLE.fullmatch(source.get("title", source.get("document", "")))
        for source in _sources(record)
    ),
    "claim prefix": lambda record: any(
        re.match(r"^\w+ (mentioned|said):", source["claim"])
        for source in _sources(record)
    ),
    "claim equals a fact": lambda record: any(
        source["claim"] in record["states"]["ab"][side]["facts"]
        for side in ("entity_a", "entity_b")
        for source in record["states"]["ab"][side]["sources"]
    ),
}


def _counts(record: Mapping[str, Any]) -> tuple[int, int]:
    """The two records' fact counts, as a shortcut could read them."""
    state = record["states"]["ab"]
    return len(state["entity_a"]["facts"]), len(state["entity_b"]["facts"])


def _count_rules(records: Sequence[Mapping[str, Any]]) -> Iterator[list[bool]]:
    """Every ``feature >= cut`` rule's predictions, and their negations."""
    counts = [_counts(record) for record in records]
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
def test_no_count_or_source_format_shortcut_separates_the_labels(stratum: str) -> None:
    records = [
        record
        for record in read_jsonl(path=FIXTURE)
        if record["stratum"] == stratum and record["label"] in {"same", "different"}
    ]
    assert _best_accuracy(records, "label") <= 0.70
    for rule in _FORMAT_RULES.values():
        hits = sum(rule(record) == (record["label"] == "same") for record in records)
        assert max(hits, len(records) - hits) / len(records) <= 0.70


def test_real_states_keep_their_titles_and_synthetics_look_alike() -> None:
    for record in read_jsonl(path=FIXTURE):
        if record["pair_id"].startswith("synthetic:provenance:"):
            continue
        real = record["source"]["kind"] in {"store", "real_split"}
        for source in _sources(record):
            pattern = _REAL_TITLE if real else _SYNTHETIC_TITLE
            assert pattern.fullmatch(source["title"]), source["title"]
            assert not re.match(r"^\w+ (mentioned|said):", source["claim"])
        if not real:  # one conversation per synthetic pair, as for a real one
            assert len({s["title"].split(" — ")[0] for s in _sources(record)}) == 1


def test_blind_keeps_everything_but_the_title() -> None:
    record = {
        "pair_id": "conv-26:a:b",
        "source": {"kind": "store", "store": "conv-26"},
        "states": {"ab": _engine_state(), "ba": _swap_state(_engine_state())},
    }
    blinded = blind(record)
    state = blinded["states"]["ab"]
    titles = [s["title"] for s in state["entity_a"]["sources"]]
    assert len({title.split(" — ")[0] for title in titles}) == 1
    assert [title.split(" — ")[1] for title in titles] == ["session 1", "session 2"]
    assert blinded["source"]["titles"] == [
        "LoCoMo conv-1 — session D1",
        "LoCoMo conv-1 — session D2",
        "LoCoMo conv-1 — session D3",
    ]
    assert blinded["states"]["ba"] == _swap_state(state)
    for side in ("entity_a", "entity_b"):
        original = record["states"]["ab"][side]
        assert list(state[side]) == list(original)
        assert [{**source, "title": ""} for source in state[side]["sources"]] == [
            {**source, "title": ""} for source in original["sources"]
        ]


def test_estimate_bounds_the_spend_at_max_calls(tmp_path: Path) -> None:
    records = [_pair("p1"), _pair("p2")]
    path = tmp_path / "fixture.jsonl.gz"
    write_jsonl(path=path, records=records)
    report = estimate(records=read_jsonl(path=path), model="jev-1.14.0")
    assert report["calls"] == 4 and report["remeasure_calls"] == 0
    largest = len(request_bytes(model="jev-1.14.0", state=records[0]["states"]["ab"]))
    assert report["largest_request_bytes"] == largest
    per_attempt = (largest + 512) * 0.000000042
    assert float(report["bound_usd_per_attempt"]) == pytest.approx(
        per_attempt, abs=1e-6
    )
    assert float(report["bound_usd_at_max_calls"]) == pytest.approx(
        4 * 4 * per_attempt, abs=1e-4
    )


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


def test_duplicate_pair_ids_are_refused_everywhere(tmp_path: Path) -> None:
    twice = [_pair("p1"), _pair("p1")]
    with pytest.raises(ValueError, match="duplicate pair ids"):
        sample(extracted=twice, synthetic=[], main_real=10, guarded_real=10)
    with pytest.raises(RunRefusedError, match="duplicate pair ids"):
        _run(tmp_path / "answers.jsonl", _double(), records=twice)
    labelled = [{**_record("p1", "same"), "labels": []}] * 2
    with pytest.raises(ValueError, match="duplicate pair ids"):
        merge_labels(
            fixture=labelled, labellers=[[], []], adjudication=[], cross_check=[]
        )
    with pytest.raises(AnalysisRefusedError, match="duplicate pair ids"):
        analyze(fixture=labelled, rows=[])
    rows = _both("p1", _answer("same", 0.99))
    with pytest.raises(AnalysisRefusedError, match="answered more than once"):
        analyze(fixture=[_record("p1", "same")], rows=[*rows, rows[0]])


SYNTHETIC_CLASSES = {
    ("main", "different"): {
        "same_first_name",
        "same_name_other_role",
        "cross_container_same_name",
        "same_container_same_name",
        "family_member",
        "nickname",
        "inflection",
        "abbreviation",
        "endpoint_vs_service",
        "numbered_decisions",
        "provider_vs_product",
        "person_vs_group_or_event",
    },
    ("main", "same"): {
        "cross_container_shared_referent",
        "same_container_different_file",
        "nickname",
        "possessive",
        "inflection",
        "abbreviation",
        "thin_profile_fragment",
    },
    ("guarded", "different"): {
        "established_same_name",
        "many_document_fragments",
        "large_closure",
    },
    ("guarded", "same"): {
        "established_same_name",
        "many_document_fragments",
        "large_closure",
    },
}


def test_the_fixture_covers_every_failure_class() -> None:
    found: dict[tuple[str, str], set[str]] = {}
    for record in read_jsonl(path=FIXTURE):
        if record["source"]["kind"] == "synthetic":
            key = (record["stratum"], record["expected"])
            found.setdefault(key, set()).add(record["source"]["class"])
    assert found == SYNTHETIC_CLASSES


_YEAR = re.compile(r"\b(\d{4})\.$")


def test_every_synthetic_negative_shows_decisive_evidence_of_two_referents() -> None:
    for record in synthesize():
        if record["expected"] != "different":
            assert record["evidence"] is None
            continue
        evidence = record["evidence"]
        state = record["states"]["ab"]
        sides = [state["entity_a"], state["entity_b"]]
        where = [
            [index for index, side in enumerate(sides) if fact in side["facts"]]
            for fact in evidence["facts"]
        ]
        assert all(where), record["pair_id"]  # the generator never drops it
        if evidence["kind"] == "link":
            # one record states a relation naming both records
            (fact,) = evidence["facts"]
            assert all(any(name in fact for name in side["names"]) for side in sides), (
                record["pair_id"]
            )
        elif evidence["kind"] in {"container", "identifier"}:
            assert sorted(index for found in where for index in found) == [0, 1]
            sources = [side["sources"][0] for side in sides]
            if evidence["kind"] == "container":
                assert (
                    sources[0]["location"].split(":")[0]
                    != sources[1]["location"].split(":")[0]
                )
            else:
                assert sources[0]["location"] == sources[1]["location"]
                assert (
                    "MX-114" in evidence["facts"][0]
                    and "MX-372" in evidence["facts"][1]
                )
        else:
            assert evidence["kind"] in {"birth_year", "start_year", "founded_year"}
            # one year on each side, and they cannot both hold for one referent
            assert sorted(index for found in where for index in found) == [0, 1]
            found = [_YEAR.search(fact) for fact in evidence["facts"]]
            years = [int(match.group(1)) for match in found if match is not None]
            assert len(years) == 2, record["pair_id"]
            gap = 5 if evidence["kind"] == "birth_year" else 1
            assert abs(years[0] - years[1]) >= gap, record["pair_id"]


def test_a_ba_state_that_is_not_the_swap_is_refused(tmp_path: Path) -> None:
    copied = {**_pair("p1"), "states": {"ab": _pair("p1")["states"]["ab"]}}
    copied["states"]["ba"] = copied["states"]["ab"]
    with pytest.raises(RunRefusedError, match="not the engine's swap"):
        _run(tmp_path / "answers.jsonl", _double(), records=[copied])
    labelled = {
        **copied,
        "label": "same",
        "stratum": "main",
        "source": {"kind": "store"},
    }
    with pytest.raises(AnalysisRefusedError, match="not the engine's swap"):
        analyze(fixture=[labelled], rows=[])


def test_exported_votes_fold_back_into_the_same_labels(tmp_path: Path) -> None:
    fixture = read_jsonl(path=FIXTURE)
    files = export_votes(records=fixture)
    assert sorted(files) == [
        "claude-fable",
        "claude-opus",
        "claude-sonnet-adjudicator",
        "gpt-6.2-sol",
    ]
    assert all(set(row) == set(VOTE_FIELDS) for rows in files.values() for row in rows)
    unlabelled = [{**record, "label": None, "labels": []} for record in fixture]
    merged, _ = merge_labels(
        fixture=unlabelled,
        labellers=[files["claude-fable"], files["claude-opus"]],
        adjudication=files["claude-sonnet-adjudicator"],
        cross_check=files["gpt-6.2-sol"],
    )
    assert [(r["label"], r["labels"]) for r in merged] == [
        (r["label"], r["labels"]) for r in fixture
    ]


# --- the checked-in fixture -----------------------------------------------------------


def test_checked_in_fixture_is_labelled_and_meets_the_minimums() -> None:
    records = read_jsonl(path=FIXTURE)
    assert len({record["pair_id"] for record in records}) == len(records)
    assert all(
        record["label"] in {"same", "different", "ambiguous", "excluded"}
        for record in records
    )
    for stratum, minimum_pairs, minimum_same, minimum_different in (
        ("main", 300, 150, 100),
        ("guarded", 200, 130, 60),
    ):
        in_stratum = [
            record
            for record in records
            if record["stratum"] == stratum and record["label"] in {"same", "different"}
        ]
        assert len(in_stratum) >= minimum_pairs
        assert sum(record["label"] == "same" for record in in_stratum) >= minimum_same
        assert (
            sum(record["label"] == "different" for record in in_stratum)
            >= minimum_different
        )
    real = [record for record in records if record["source"]["kind"] == "store"]
    # two Claude labellers (plus an adjudicator on a dispute) and the sol check
    assert all(len(record["labels"]) >= 3 for record in real)
    assert {
        record["guard"] for record in records if record["stratum"] == "guarded"
    } == {"hub", "closure"}


def test_d174_rebuild_keeps_votes_and_renders_full_provenance() -> None:
    current = read_jsonl(path=FIXTURE)
    historical = []
    for row in deepcopy(current):
        if row["source"]["kind"] not in {"store", "real_split"}:
            continue
        state = row["states"]["ab"]
        for side in ("entity_a", "entity_b"):
            state[side]["sources"] = [
                historical_locomo_source(source=source, store=row["source"]["store"])
                for source in state[side]["sources"]
            ]
        row["states"]["ba"] = _swap_state(state)
        historical.append(row)
    assert upgrade_pairs(historical=historical) == current
    assert len(current) == 893
    assert sample_report(records=current)["real_splits"] == 112
    originals = {
        record["pair_id"]: record
        for record in historical
        if record["source"]["kind"] == "store"
    }
    assert len(originals) == 227
    for row in current:
        assert row["question_version"] == IDENTITY_PAIR_QUESTION_VERSION
        assert row["renderer"] == IDENTITY_STATE_RENDERER_VERSION
        assert json.dumps(row["states"]["ba"]) == json.dumps(
            _swap_state(row["states"]["ab"])
        )
        if row["pair_id"].startswith("synthetic:provenance:"):
            continue
        for source in _sources(row):
            assert list(source) == ["claim", "source_kind", "title", "location", "date"]
            assert source["source_kind"] == "locomo"
            title = (
                _SYNTHETIC_TITLE
                if row["source"]["kind"] == "synthetic"
                else _REAL_TITLE
            )
            assert title.fullmatch(source["title"])
        if row["pair_id"] in originals:
            old = originals.pop(row["pair_id"])
            assert row["labels"] == old["labels"]
    assert not originals

    real = next(r for r in current if r["source"]["kind"] == "store" and _sources(r))
    for field in ("names", "profile", "facts", "claim", "title", "date"):
        changed = deepcopy(real)
        state = changed["states"]["ab"]
        entity = next(
            state[side] for side in ("entity_a", "entity_b") if state[side]["sources"]
        )
        if field in entity:
            entity[field] = (
                "Edited profile" if field == "profile" else ["Edited evidence"]
            )
        else:
            entity["sources"][0][field] = {
                "claim": "Edited claim.",
                "title": f"LoCoMo {real['source']['store']} — session D99",
                "date": "2024-01-01",
            }[field]
        changed["states"]["ba"] = _swap_state(state)
        with pytest.raises(ValueError, match="another state"):
            remerge_embedded_labels(fixture=[changed])


def test_real_splits_are_genuine_same_pairs_in_the_real_format() -> None:
    splits = [
        record
        for record in read_jsonl(path=FIXTURE)
        if record["source"]["kind"] == "real_split"
    ]
    assert len(splits) >= 60
    for record in splits:
        assert record["label"] == record["expected"] == "same"
        state = record["states"]["ab"]
        a, b = state["entity_a"], state["entity_b"]
        assert not set(a["facts"]) & set(b["facts"])  # disjoint fragments
        assert a["sources"] and b["sources"]
        assert all(_REAL_TITLE.fullmatch(s["title"]) for s in _sources(record))
        assert state["facts_linking_a_and_b"] == []


def test_the_title_only_rule_does_not_publish_a_cannot_link_threshold() -> None:
    """Replay "a LoCoMo title means `different`" through the publication rule."""
    items = []
    for record in read_jsonl(path=FIXTURE):
        if record["label"] not in {"same", "different"}:
            continue
        titled = any(
            source.get("title", "").startswith("LoCoMo") for source in _sources(record)
        )
        items.append(
            Scored(
                pair_id=record["pair_id"],
                label=record["label"],
                real=record["source"]["kind"] == "store",
                answer=_answer("different", 0.99)
                if titled
                else _answer("insufficient", 0.5),
            )
        )
    selection = select_different_threshold(items=items)
    assert selection.threshold is None
    linked = [item for item in items if item.answer.choice == "different"]
    correct = sum(item.label == "different" for item in linked)
    assert wilson_lower_bound(successes=correct, n=len(linked)) < 0.95
