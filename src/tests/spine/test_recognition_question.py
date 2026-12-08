"""D167 recognition T4 contract: state, options, validation and basis (§3.2)."""

import math

import pytest

from rememberstack.adapters.testing.systemone import recognition_answer
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.spine.recognition_question import ALIASES_PER_CANDIDATE
from rememberstack.spine.recognition_question import NEW
from rememberstack.spine.recognition_question import QUESTION_KEY
from rememberstack.spine.recognition_question import recognition_basis
from rememberstack.spine.recognition_question import recognition_question
from rememberstack.spine.recognition_question import recognition_request
from rememberstack.spine.recognition_question import RecognitionAnswer
from rememberstack.spine.recognition_question import RecognitionCandidate
from rememberstack.spine.recognition_question import t3_accepts
from rememberstack.spine.recognition_question import UNSURE
from rememberstack.spine.recognition_question import validate_recognition_answer


def _candidate(
    key: str,
    *,
    score: float | None,
    facts: tuple[str, ...] = ("Works as a nurse in Leeds.",),
    aliases: tuple[str, ...] = (),
) -> RecognitionCandidate:
    return RecognitionCandidate(
        key=key,
        canonical_name="Jan Novak",
        aliases=aliases,
        profile="; ".join(facts) or None,
        facts=facts,
        t3_score=score,
        t3_gate="scored" if score is not None else "profile_missing",
    )


def test_state_orders_by_t3_and_offers_only_selectable_candidates() -> None:
    """Scored candidates by descending score, unscored last in blocking order;
    candidates without evidence are shown but are not options."""
    request = recognition_request(
        mention="Jan",
        claim="Jan, the Leeds nurse, moved house.",
        candidates=(
            _candidate("bare-1", score=None, facts=()),
            _candidate("low", score=0.41),
            _candidate("bare-2", score=None, facts=()),
            _candidate("high", score=0.7349),
        ),
    )
    assert request.handles == {
        "C1": "high",
        "C2": "low",
        "C3": "bare-1",
        "C4": "bare-2",
    }
    assert request.options == ("C1", "C2", NEW, UNSURE)
    rendered = request.state["candidates"]
    assert isinstance(rendered, list)
    assert [item["selectable"] for item in rendered] == [True, True, False, False]
    assert rendered[0] == {
        "handle": "C1",
        "name": "Jan Novak",
        "aliases": [],
        "profile": "Works as a nurse in Leeds.",
        "facts": ["Works as a nurse in Leeds."],
        "sources": [],
        "t3_score": 0.735,
        "t3_gate": "scored",
        "selectable": True,
    }
    assert rendered[2]["profile"] == "" and rendered[2]["t3_score"] is None
    assert rendered[2]["sources"] == []
    assert request.state["mention"] == {
        "name": "Jan",
        "claim": "Jan, the Leeds nurse, moved house.",
    }


def test_aliases_are_distinct_capped_and_exclude_the_canonical_name() -> None:
    aliases = ("Jan Novak", "Jan", "Jan", *(f"J{index}" for index in range(30)))
    request = recognition_request(
        mention="Jan",
        claim="Jan called.",
        candidates=(_candidate("one", score=0.5, aliases=aliases),),
    )
    shown = request.state["candidates"][0]["aliases"]  # type: ignore[index]
    assert shown[0] == "Jan" and "Jan Novak" not in shown
    assert len(shown) == ALIASES_PER_CANDIDATE == len(set(shown))


def test_question_names_every_option_once() -> None:
    question = recognition_question(options=("C1", "C2", NEW, UNSURE))
    body = question[QUESTION_KEY]
    assert isinstance(body, dict)
    assert body["type"] == "choice"
    assert list(body["criteria"]) == ["C1", "C2", NEW, UNSURE]
    assert "not evidence" in body["instructions"]
    assert "numbers, versions" in body["instructions"]


_OPTIONS = ("C1", "C2", NEW, UNSURE)


def test_a_valid_answer_keeps_the_full_distribution() -> None:
    answer = validate_recognition_answer(
        answers=recognition_answer(
            choice="C2", probabilities={"C1": 0.1, "C2": 0.7, NEW: 0.05, UNSURE: 0.15}
        ),
        options=_OPTIONS,
    )
    assert answer.choice == "C2"
    assert answer.probability == 0.7
    assert answer.probabilities == {"C1": 0.1, "C2": 0.7, NEW: 0.05, UNSURE: 0.15}


@pytest.mark.parametrize(
    ("choice", "probabilities"),
    [
        ("C3", {"C1": 0.1, "C2": 0.7, NEW: 0.05, UNSURE: 0.15}),  # unsupplied
        ("C2", {"C1": 0.1, "C2": 0.75, NEW: 0.15}),  # missing option
        ("C2", {"C1": 0.1, "C2": 0.7, NEW: 0.05, UNSURE: 0.15, "C3": 0.0}),  # extra
        ("C2", {"C1": 0.1, "C2": math.nan, NEW: 0.05, UNSURE: 0.15}),  # non-finite
        ("C2", {"C1": -0.1, "C2": 0.9, NEW: 0.05, UNSURE: 0.15}),  # out of range
        ("C2", {"C1": 0.1, "C2": 0.7, NEW: 0.05, UNSURE: 0.16}),  # sum off one
        ("C1", {"C1": 0.1, "C2": 0.7, NEW: 0.05, UNSURE: 0.15}),  # not argmax
        ("C2", {"C1": False, "C2": 0.85, NEW: 0.0, UNSURE: 0.15}),  # a boolean
        ("C2", {"C1": 10**400, "C2": 0.85, NEW: 0.0, UNSURE: 0.15}),  # huge int
    ],
)
def test_invalid_answers_are_provider_errors(
    choice: str, probabilities: dict[str, float]
) -> None:
    with pytest.raises(ProviderInvalidResponseError):
        validate_recognition_answer(
            answers={QUESTION_KEY: {"choice": choice, "probabilities": probabilities}},
            options=_OPTIONS,
        )


def test_an_unselectable_handle_is_not_an_option() -> None:
    request = recognition_request(
        mention="Jan",
        claim="Jan called.",
        candidates=(
            _candidate("bare", score=None, facts=()),
            _candidate("one", score=0.5),
        ),
    )
    with pytest.raises(ProviderInvalidResponseError):
        validate_recognition_answer(
            answers=recognition_answer(
                choice="C2", probabilities={"C1": 0.2, "C2": 0.8}
            ),
            options=request.options,
        )


def test_basis_matches_only_a_candidate_at_the_bar() -> None:
    def basis(choice: str, p: float) -> str:
        rest = (1.0 - p) / 3
        probabilities = dict.fromkeys(_OPTIONS, rest) | {choice: p}
        return recognition_basis(
            answer=RecognitionAnswer(choice=choice, probabilities=probabilities),
            t4_match_accept=0.9,
        )

    assert basis("C1", 0.9) == "t4_match"
    assert basis("C1", 0.89) == "t4_unsure"
    assert basis(NEW, 0.99) == "t4_new"
    assert basis(UNSURE, 0.99) == "t4_unsure"


def test_t3_accepts_only_a_sole_candidate_at_the_bar() -> None:
    assert t3_accepts(scores=[0.88], t3_accept=0.88)
    assert not t3_accepts(scores=[math.nextafter(0.88, 0.0)], t3_accept=0.88)
    assert not t3_accepts(scores=[None], t3_accept=0.88)
    assert not t3_accepts(scores=[0.99, 0.2], t3_accept=0.88)
    assert not t3_accepts(scores=[], t3_accept=0.88)


def test_a_snapshot_without_evidence_is_names_only() -> None:
    bare = recognition_request(
        mention="Jan",
        claim="Jan called.",
        candidates=(_candidate("bare", score=None, facts=()),),
    )
    assert bare.names_only and bare.options == (NEW, UNSURE)
    assert not recognition_request(
        mention="Jan", claim="Jan called.", candidates=(_candidate("one", score=None),)
    ).names_only
