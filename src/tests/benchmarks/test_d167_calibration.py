"""D167 recognition calibration harness: cases, T3 routing, the run, the threshold."""

from collections import Counter
from collections.abc import Mapping
from collections.abc import Sequence
import json
import math
from pathlib import Path
from typing import Any

from benchmarks.d166_calibration import recognition
from benchmarks.d166_calibration.analyze import wilson_lower_bound
from benchmarks.d166_calibration.fixture import labelling_state_sha256
from benchmarks.d166_calibration.fixture import merge_labels
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.recognition import Asked
from benchmarks.d166_calibration.recognition import RecognitionRefusedError
from benchmarks.d166_calibration.recognition_cases import blocking
from benchmarks.d166_calibration.recognition_cases import candidate
from benchmarks.d166_calibration.recognition_cases import case
from benchmarks.d166_calibration.recognition_cases import similarity
from benchmarks.d166_calibration.recognition_cases import synthetic_cases
from benchmarks.d166_calibration.run import RunRefusedError
from benchmarks.d166_calibration.run import state_sha256
import pytest

from rememberstack.adapters.testing.systemone import recognition_answer
from rememberstack.adapters.testing.systemone import RecordingSystemOne
from rememberstack.spine.recognition_question import NEW
from rememberstack.spine.recognition_question import recognition_question
from rememberstack.spine.recognition_question import RECOGNITION_QUESTION_VERSION
from rememberstack.spine.recognition_question import RecognitionAnswer
from rememberstack.spine.recognition_question import UNSURE

FIXTURE = Path(__file__).parents[3] / "benchmarks/d166_calibration/recognition.jsonl.gz"
RELEASE = "jev-1.14"


# --- blocking and the case builder -------------------------------------------------


def test_similarity_is_pg_trgm_on_padded_words() -> None:
    assert similarity("decision 12", "decision 12") == 1.0
    assert similarity("", "x") == 0.0
    # "ab": {"  a", " ab", "ab "}; "ac": {"  a", " ac", "ac "}: 1 of 5 shared
    assert similarity("ab", "ac") == pytest.approx(1 / 5)


def test_blocking_shows_exact_candidates_alone_and_refuses_the_unreachable() -> None:
    jan = {"canonical_name": "Jan Novak", "aliases": ["Jan"]}
    other = {"canonical_name": "Jana Novakova", "aliases": []}
    far = {"canonical_name": "Petr Svoboda", "aliases": []}
    assert blocking(mention="Jan", candidates=[jan]) == [("T0", 1.0)]
    # an exact candidate is shown alone, so an exact and a loose one together
    # are not a snapshot production can show
    assert blocking(mention="Jan", candidates=[jan, other]) is None
    tiers = blocking(mention="Jan Novak", candidates=[other])
    assert tiers is not None and tiers[0][0] == "T1"
    assert blocking(mention="Jan Novak", candidates=[far]) is None
    assert blocking(mention="Jan", candidates=[]) is None


def _case(**overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "pair_id": "c1",
        "source": {"kind": "synthetic", "class": "test"},
        "expected": "same",
        "mention": "Jan",
        "claim": "Jan, the Leeds nurse, moved house.",
        "candidates": [
            candidate(
                key="leeds",
                name="Jan Novak",
                aliases=["Jan"],
                facts=["Jan Novak is a nurse in Leeds."],
            )
        ],
        "correct": "leeds",
    }
    built = case(**{**arguments, **overrides})
    assert built is not None
    return built


def test_a_same_lemma_snapshot_is_a_canary_and_a_loose_one_is_not() -> None:
    assert _case()["canary"] is True
    loose = _case(
        mention="Jan Novacek",
        claim="Jan Novacek moved house.",
        candidates=[candidate(key="x", name="Jan Novak", aliases=[], facts=["f"])],
        correct=None,
        expected="different",
    )
    assert loose["canary"] is False and loose["candidates"][0]["blocking_tier"] == "T1"
    assert _case(
        mention="Jan Novacek",
        claim="Jan Novacek moved house.",
        candidates=[candidate(key="x", name="Jan Novak", aliases=[], facts=["f"])],
        correct=None,
        canary=True,
    )["canary"]


def test_a_mention_must_occur_in_its_claim() -> None:
    with pytest.raises(ValueError, match="not in its claim"):
        _case(claim="Someone moved house.")


def test_synthetic_cases_are_deterministic_distinct_and_meet_the_plan() -> None:
    cases = synthetic_cases()
    assert cases == synthetic_cases()
    assert len({c["pair_id"] for c in cases}) == len(cases)
    contents = {
        json.dumps([c["mention"], c["candidates"]], sort_keys=True) for c in cases
    }
    assert len(contents) == len(cases)
    multi = [c for c in cases if c["multi"]]
    assert len(multi) >= 50
    # every multi-candidate same case names one of its candidates
    for c in multi:
        keys = {item["key"] for item in c["candidates"]}
        assert (c["correct"] in keys) == (c["expected"] == "same")
    counts = Counter(c["expected"] for c in cases)
    assert counts["same"] >= 150 and counts["different"] >= 100


# --- T3 and routing --------------------------------------------------------------


def _leeds_embed(texts: Sequence[str]) -> list[list[float]]:
    """Leeds texts point one way, the rest the other: cosine 1 or 0."""
    return [[1.0, 0.0] if "Leeds" in text else [0.0, 1.0] for text in texts]


def _scored(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return recognition.score(records=records, embed=_leeds_embed, model="m")


def test_score_routes_as_production_decides() -> None:
    bare = candidate(key="bare", name="Jan Novak", aliases=["Jan"], facts=[])
    york = candidate(
        key="york", name="Jan Dvorak", aliases=["Jan"], facts=["Jan Dvorak is in York."]
    )
    names_only, t3, t4_low, t4_multi = _scored(
        [
            _case(pair_id="names", candidates=[bare], correct=None),
            _case(pair_id="t3"),
            _case(pair_id="low", candidates=[york], correct=None),
            _case(pair_id="multi", candidates=[york, _case()["candidates"][0]]),
        ]
    )
    assert names_only["routing"] == "names_only" and names_only["t3"]["scores"] == {}
    assert t3["routing"] == "T3" and t3["t3"]["scores"] == {"leeds": 1.0}
    assert t4_low["routing"] == "T4" and t4_low["t3"]["scores"] == {"york": 0.0}
    # a perfect cosine does not decide a multi-candidate snapshot at T3
    assert t4_multi["routing"] == "T4"
    assert t4_multi["handles"] == {"C1": "leeds", "C2": "york"}
    assert t4_multi["options"] == ["C1", "C2", NEW, UNSURE]
    assert t4_multi["state"] == recognition.render(t4_multi).state
    assert recognition.stale_cases(records=[names_only, t3, t4_low, t4_multi]) == []


def test_a_changed_render_or_question_version_is_stale() -> None:
    (record,) = _scored([_case(pair_id="low", candidates=_york())])
    changed = {**record, "state": {**record["state"], "mention": {"name": "x"}}}
    old = {**record, "question_version": "recognition-t4-retired"}
    assert recognition.stale_cases(records=[record, changed, old]) == ["low", "low"]


def _york() -> list[dict[str, Any]]:
    return [
        candidate(
            key="york",
            name="Jan Dvorak",
            aliases=["Jan"],
            facts=["Jan Dvorak is in York."],
        )
    ]


# --- the paid run -----------------------------------------------------------------


def _t4_records() -> list[dict[str, Any]]:
    return _scored(
        [
            _case(pair_id="a", candidates=_york(), correct=None, expected="different"),
            _case(pair_id="t3"),
            _case(pair_id="b", candidates=_york(), correct=None, expected="different"),
        ]
    )


def _double(choice: str = NEW) -> RecordingSystemOne:
    def script(state: Mapping[str, Any]) -> Mapping[str, Any]:
        del state
        return recognition_answer(
            choice=choice, probabilities={"C1": 0.1, NEW: 0.8, UNSURE: 0.1}
        )

    return RecordingSystemOne(script=script, served_model="typesafe/jev-1.14.0")


def _run(path: Path, client: Any, **overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "records": _t4_records(),
        "client": client,
        "route": "typesafe",
        "release": RELEASE,
        "max_calls": 100,
        "answers_path": path,
    }
    return recognition.run(**{**arguments, **overrides})


def test_run_asks_each_t4_case_once_with_the_shared_question(tmp_path: Path) -> None:
    double = _double()
    path = tmp_path / "answers.jsonl"
    assert _run(path, double) == {"calls": 2, "spent_usd": "0.000008", "stopped": None}
    records = _t4_records()
    assert [call.state for call in double.calls] == [
        records[0]["state"],
        records[2]["state"],
    ]
    assert all(
        call.questions == recognition_question(options=["C1", NEW, UNSURE])
        for call in double.calls
    )
    assert {call.model for call in double.calls} == {"jev-1.14.0"}
    rows = read_jsonl(path=path)
    assert [row["pair_id"] for row in rows] == ["a", "b"]
    assert rows[0]["choice"] == NEW and rows[0]["probabilities"][NEW] == 0.8
    assert rows[0]["state_sha256"] == state_sha256(records[0]["state"])
    assert rows[0]["question_version"] == RECOGNITION_QUESTION_VERSION
    assert rows[0]["served_model"] == "typesafe/jev-1.14.0"


def test_run_stops_at_max_calls(tmp_path: Path) -> None:
    double = _double()
    report = _run(tmp_path / "answers.jsonl", double, max_calls=1)
    assert report["calls"] == 1 and report["stopped"] == "max_calls"
    assert len(double.calls) == 1


def test_run_records_an_invalid_answer_without_stopping(tmp_path: Path) -> None:
    double = _double(choice="C1")  # not the argmax
    assert _run(tmp_path / "answers.jsonl", double)["calls"] == 2
    rows = read_jsonl(path=tmp_path / "answers.jsonl")
    assert all("largest probability" in row["error"] for row in rows)
    assert all("choice" not in row for row in rows)


@pytest.mark.parametrize(
    ("override", "message"),
    [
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


def test_run_refuses_a_stale_fixture(tmp_path: Path) -> None:
    records = _t4_records()
    records[0] = {**records[0], "question_version": "recognition-t4-retired"}
    with pytest.raises(RunRefusedError, match="score the fixture again"):
        _run(tmp_path / "answers.jsonl", _double(), records=records)


def test_estimate_bounds_the_spend_at_four_attempts_per_call() -> None:
    report = recognition.estimate(records=_t4_records(), model="jev-1.14.0")
    assert report["calls"] == 2 and report["routing"] == {"T4": 2, "T3": 1}
    per_attempt = (report["largest_request_bytes"] + 512) * 0.042 / 1_000_000
    assert float(report["bound_usd_at_max_calls"]) == pytest.approx(
        2 * 4 * per_attempt, abs=1e-4
    )


# --- choosing t4_match_accept ----------------------------------------------------


def _asked(
    *,
    label: str,
    choice: str,
    p: float,
    canary: bool = False,
    correct: str = "k1",
    n: int = 1,
) -> list[Asked]:
    """``n`` answered cases whose C1 is ``k1`` and C2 is ``k2``."""
    rest = (1.0 - p) / 3
    probabilities = dict.fromkeys(("C1", "C2", NEW, UNSURE), rest) | {choice: p}
    return [
        Asked(
            record={
                "pair_id": f"{label}-{choice}-{p}-{index}",
                "label": label,
                "correct": correct if label == "same" else None,
                "canary": canary,
                "candidates": [{"key": "k1"}, {"key": "k2"}],
                "source": {"class": "test"},
            },
            answer=RecognitionAnswer(choice=choice, probabilities=probabilities),
            handles={"C1": "k1", "C2": "k2"},
        )
        for index in range(n)
    ]


def test_the_bound_needs_125_correct_matches_with_no_false_one() -> None:
    assert (
        recognition.select_t4_match_accept(
            asked=_asked(label="same", choice="C1", p=0.9, n=124), t3=[], same_total=124
        )
        is None
    )
    found = recognition.select_t4_match_accept(
        asked=_asked(label="same", choice="C1", p=0.9, n=125), t3=[], same_total=125
    )
    assert found is not None and found.threshold == 0.9
    assert found.lower_bound == pytest.approx(wilson_lower_bound(successes=125, n=125))


def test_the_threshold_is_the_lowest_cutoff_above_a_false_match() -> None:
    asked = [
        *_asked(label="same", choice="C1", p=0.95, n=150),
        *_asked(label="different", choice="C1", p=0.7),
        *_asked(label="different", choice=NEW, p=0.9, n=30),
        *_asked(label="same", choice="C1", p=0.6, n=5),
    ]
    # at 0.6, 155 of 156 matches are correct: the bound is below 0.97
    assert wilson_lower_bound(successes=155, n=156) < 0.97
    found = recognition.select_t4_match_accept(asked=asked, t3=[], same_total=155)
    assert found is not None
    assert found.threshold == math.nextafter(0.7, math.inf)
    assert (found.committed, found.correct, found.canary_false) == (150, 150, 0)
    assert found.t4_recall == pytest.approx(150 / 155)


def test_a_non_canary_false_match_within_the_bound_is_tolerated() -> None:
    asked = [
        *_asked(label="same", choice="C1", p=0.95, n=200),
        *_asked(label="different", choice="C1", p=0.7),
    ]
    found = recognition.select_t4_match_accept(asked=asked, t3=[], same_total=200)
    assert found is not None and found.threshold == 0.7
    assert (found.committed, found.correct) == (201, 200)


def test_a_canary_false_match_blocks_every_threshold_at_or_below_it() -> None:
    asked = [
        *_asked(label="same", choice="C1", p=0.95, n=300),
        *_asked(label="different", choice="C1", p=0.99, canary=True),
    ]
    # one false match among 301 would pass the bound; the canary forbids it
    assert wilson_lower_bound(successes=300, n=301) >= 0.97
    assert (
        recognition.select_t4_match_accept(asked=asked, t3=[], same_total=300) is None
    )


def test_a_multi_candidate_pick_is_scored_against_the_labelled_candidate() -> None:
    wrong = _asked(label="same", choice="C2", p=0.99, canary=True)
    point = recognition.at_threshold(asked=wrong, t3=[], same_total=1, threshold=0.5)
    assert (point.committed, point.correct, point.canary_false) == (1, 0, 1)
    right = _asked(label="same", choice="C2", p=0.99, correct="k2")
    point = recognition.at_threshold(asked=right, t3=[], same_total=1, threshold=0.5)
    assert (point.committed, point.correct) == (1, 1)


def test_new_unsure_and_sub_threshold_choices_commit_nothing() -> None:
    asked = [
        *_asked(label="same", choice=NEW, p=0.9),
        *_asked(label="same", choice=UNSURE, p=0.9),
        *_asked(label="same", choice="C1", p=0.4),
    ]
    point = recognition.at_threshold(asked=asked, t3=[], same_total=3, threshold=0.5)
    assert point.committed == 0 and point.recognition_recall == 0.0


def test_the_cascade_pools_t3_accepts_and_counts_their_canaries() -> None:
    asked = _asked(label="same", choice="C1", p=0.9, n=2)
    t3 = [
        {"label": "same", "correct": "k", "canary": True, "candidates": [{"key": "k"}]},
        {"label": "different", "correct": None, "canary": True, "candidates": []},
    ]
    point = recognition.at_threshold(asked=asked, t3=t3, same_total=4, threshold=0.5)
    assert (point.pooled_committed, point.pooled_correct) == (4, 3)
    assert point.pooled_canary_false == 1 and point.recognition_recall == 0.75


# --- analysis ---------------------------------------------------------------------


def _labelled(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{**record, "label": record["expected"]} for record in records]


def _rows(
    records: Sequence[Mapping[str, Any]], choice: str, p: float
) -> list[dict[str, Any]]:
    rows = []
    for record in records:
        if record["routing"] != "T4":
            continue
        rest = (1.0 - p) / (len(record["options"]) - 1)
        rows.append(
            {
                "pair_id": record["pair_id"],
                "state_sha256": state_sha256(record["state"]),
                "release": RELEASE,
                "question_version": RECOGNITION_QUESTION_VERSION,
                "served_model": "typesafe/jev-1.14.0",
                "choice": choice,
                "probabilities": dict.fromkeys(record["options"], rest) | {choice: p},
            }
        )
    return rows


def test_analyze_is_provisional_below_the_quotas() -> None:
    fixture = _labelled(_t4_records())
    report = recognition.analyze(fixture=fixture, rows=_rows(fixture, NEW, 0.8))
    assert report["provisional"] is True
    assert any("300 needed" in reason for reason in report["reasons"])
    assert "selected" not in report


def test_analyze_selects_and_publishes_once_the_quotas_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        recognition, "QUOTAS", {"cases": 2, "same": 0, "different": 2, "multi": 0}
    )
    fixture = _labelled(_t4_records())
    rows = _rows(fixture, NEW, 0.8)
    report = recognition.analyze(fixture=fixture, rows=rows)
    assert report["provisional"] is False and report["selected"] is None
    assert report["served_model"] == "typesafe/jev-1.14.0"
    text = recognition.markdown(report=report, fixture_sha256="f", answers_sha256="a")
    assert "No threshold qualifies" in text and "| `0.9` |" in text


def test_analyze_refuses_answers_it_cannot_trust() -> None:
    fixture = _labelled(_t4_records())
    rows = _rows(fixture, NEW, 0.8)
    for bad, message in [
        ([rows[0], rows[0]], "more than once"),
        ([{**rows[0], "pair_id": "t3"}], "not a T4 case"),
        ([{**rows[0], "state_sha256": "0" * 64}], "another state"),
        ([{**rows[0], "question_version": "old"}], "question"),
        ([rows[0], {**rows[1], "served_model": "typesafe/jev-1.15.0"}], "several"),
        ([{**rows[0], "served_model": "typesafe/jev-1.15.0"}], "pinned release"),
    ]:
        with pytest.raises(RecognitionRefusedError, match=message):
            recognition.analyze(fixture=fixture, rows=bad)


def test_an_answer_that_fails_validation_is_counted_invalid() -> None:
    fixture = _labelled(_t4_records())
    rows = _rows(fixture, NEW, 0.8)
    rows[0] = {**rows[0], "probabilities": {**rows[0]["probabilities"], NEW: 0.5}}
    report = recognition.analyze(fixture=fixture, rows=rows)
    assert report["invalid"] == 1
    assert any("lack a valid answer" in reason for reason in report["reasons"])


# --- labels ----------------------------------------------------------------------


def test_votes_on_a_real_case_carry_the_hash_of_what_the_labeller_saw() -> None:
    real = _case(
        pair_id="real:x",
        source={"kind": "store", "class": "real_root", "store": "conv-1"},
        context={"claim_source": {}, "candidate_sources": {}},
    )
    synthetic = _case(pair_id="syn")
    seen = labelling_state_sha256(recognition.labelling_view(real))

    def vote(labeller: str, label: str, state: str = seen) -> dict[str, Any]:
        return {
            "pair_id": "real:x",
            "labeller": labeller,
            "label": label,
            "rationale": "r",
            "state_sha256": state,
        }

    merged, report = merge_labels(
        fixture=[real, synthetic],
        labellers=[[vote("a", "different")], [vote("b", "different")]],
        adjudication=[],
        cross_check=[vote("x", "different")],
        allowed_states=recognition.labelling_states,
    )
    assert [record["label"] for record in merged] == ["different", "same"]
    assert report["cross_agreed"] == 1
    # a labelled same real case names its one candidate
    assert recognition.correct_key({**real, "label": "same"}) == "leeds"
    assert recognition.correct_key({**real, "label": "different"}) is None
    with pytest.raises(ValueError, match="another state"):
        merge_labels(
            fixture=[real],
            labellers=[[vote("a", "same", "0" * 64)], [vote("b", "same")]],
            adjudication=[],
            cross_check=[],
            allowed_states=recognition.labelling_states,
        )
    assert recognition.packets(records=[real, synthetic])[0]["state_sha256"] == seen


# --- the checked-in fixture -------------------------------------------------------


def test_checked_in_fixture_is_current_labelled_and_meets_the_quotas() -> None:
    fixture = read_jsonl(path=FIXTURE)
    assert recognition.stale_cases(records=fixture) == []
    assert len({record["pair_id"] for record in fixture}) == len(fixture)
    assert all(record["label"] is not None for record in fixture)
    t4 = [
        record
        for record in fixture
        if record["routing"] == "T4" and record["label"] in ("same", "different")
    ]
    assert len(t4) >= recognition.QUOTAS["cases"]
    assert sum(r["label"] == "same" for r in t4) >= recognition.QUOTAS["same"]
    assert sum(r["label"] == "different" for r in t4) >= recognition.QUOTAS["different"]
    assert sum(bool(r["multi"]) for r in t4) >= recognition.QUOTAS["multi"]
    # synthetic cases are the builder's, unchanged
    synthetic = {c["pair_id"]: c for c in synthetic_cases()}
    for record in fixture:
        if record["source"]["kind"] == "synthetic":
            built = synthetic.pop(record["pair_id"])
            assert record["mention"] == built["mention"]
            assert record["candidates"] == built["candidates"]
    assert synthetic == {}


def test_checked_in_answers_reproduce_the_recorded_threshold() -> None:
    """``benchmarks/d167.md``: the record's numbers come from these two files."""
    report = recognition.analyze(
        fixture=read_jsonl(path=FIXTURE),
        rows=read_jsonl(
            path=FIXTURE.with_name("recognition-answers-2026-12-06.jsonl.gz")
        ),
    )
    assert report["provisional"] is False and report["invalid"] == 0
    assert report["served_model"] == "typesafe/jev-1.14.0"
    selected = report["selected"]
    assert selected is not None and selected.threshold == 0.51
    assert (selected.committed, selected.correct, selected.canary_false) == (
        166,
        166,
        0,
    )
    assert selected.lower_bound >= recognition.MATCH_PRECISION_FLOOR
    assert selected.pooled_canary_false == 0
