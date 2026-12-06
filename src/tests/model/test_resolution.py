"""D167 recognition T4 proofs without a database: question, validation, failures."""

from datetime import datetime
from datetime import timezone
from decimal import Decimal
import math
from typing import Any
from uuid import UUID
from uuid import uuid4

import pytest

from rememberstack.adapters.testing.systemone import recognition_answer
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.model import RecognitionCoordinate
from rememberstack.model import RecognitionJevRefusedError
from rememberstack.model import RecognitionJevUnavailableError
from rememberstack.model import ResolutionCandidate
from rememberstack.model import ResolutionThresholds
from rememberstack.model import T4_MATCH_ACCEPT_PLACEHOLDER
from rememberstack.spine.resolver import _classified_jev_failure
from rememberstack.spine.resolver import _T3Score
from rememberstack.spine.resolver import recognition_mention_id
from rememberstack.spine.resolver import t4_question
from rememberstack.spine.resolver import t4_state
from rememberstack.spine.resolver import validate_t4_answer

_USAGE = ProviderCallUsage(
    model_name="typesafe/jev-test",
    tokens_in=10,
    tokens_out=0,
    cost_usd=Decimal("0.000001"),
    latency_ms=1,
)
_OPTIONS = ("C1", "NEW", "UNSURE")


def _candidate(
    *, summary: str | None = None, facts: tuple[str, ...] = ()
) -> ResolutionCandidate:
    return ResolutionCandidate(
        entity_id=uuid4(),
        canonical_name="Jan Novak",
        blocking_tier="T0",
        aliases=("Jan Novak", "Jan Novak", "J. Novak"),
        profile_summary=summary,
        salient_facts=facts,
    )


def test_profile_evidence_is_a_description_or_a_fact() -> None:
    """Names alone are not evidence; a blank description is not either."""
    assert not _candidate().has_profile_evidence
    assert not _candidate(summary="   ").has_profile_evidence
    assert _candidate(summary="Works at Acme.").has_profile_evidence
    assert _candidate(facts=("Works at Acme.",)).has_profile_evidence


def test_match_threshold_is_the_named_placeholder() -> None:
    """The default threshold comes from one named constant (WP-R.1 sets it)."""
    assert ResolutionThresholds().t4_match_accept == T4_MATCH_ACCEPT_PLACEHOLDER


def test_question_offers_only_selectable_candidates_new_and_unsure() -> None:
    """A candidate without evidence is shown in the state but cannot be chosen."""
    handles = {
        "C1": _T3Score(
            candidate=_candidate(facts=("Works at Acme.",)), score=0.4, gate="scored"
        ),
        "C2": _T3Score(candidate=_candidate(), score=None, gate="profile_missing"),
    }
    question = t4_question(handles=handles, selectable=("C1",))["recognition"]
    assert isinstance(question, dict)
    assert question["type"] == "choice"
    assert tuple(question["criteria"]) == ("C1", "NEW", "UNSURE")
    state = t4_state(mention="Jan", claim_text="Jan joined Acme.", handles=handles)
    candidates: Any = state["candidates"]
    assert [c["selectable"] for c in candidates] == [True, False]
    assert candidates[0]["aliases"] == ["Jan Novak", "J. Novak"]
    assert candidates[0]["t3_score"] == 0.4


def test_valid_answer_returns_choice_and_distribution() -> None:
    """A well-formed distribution over exactly the options is accepted."""
    choice, probabilities = validate_t4_answer(
        answers=recognition_answer(
            choice="C1", probabilities={"C1": 0.9, "NEW": 0.06, "UNSURE": 0.04}
        ),
        options=_OPTIONS,
        usage=_USAGE,
    )
    assert choice == "C1"
    assert probabilities == {"C1": 0.9, "NEW": 0.06, "UNSURE": 0.04}


@pytest.mark.parametrize(
    ("choice", "probabilities"),
    (
        ("C2", {"C1": 0.9, "NEW": 0.06, "UNSURE": 0.04}),
        ("C1", {"C1": 0.9, "NEW": 0.1}),
        ("C1", {"C1": 0.9, "NEW": 0.05, "UNSURE": 0.03, "C2": 0.02}),
        ("C1", {"C1": math.nan, "NEW": 0.5, "UNSURE": 0.5}),
        ("C1", {"C1": 1.2, "NEW": -0.1, "UNSURE": -0.1}),
        ("C1", {"C1": True, "NEW": 0.0, "UNSURE": 0.0}),
        ("C1", {"C1": 10**400, "NEW": 0, "UNSURE": 0}),  # too large for a float
        ("C1", {"C1": 0.5, "NEW": 0.4, "UNSURE": 0.2}),
        ("NEW", {"C1": 0.6, "NEW": 0.3, "UNSURE": 0.1}),
    ),
)
def test_malformed_answers_are_invalid_responses_with_usage(
    choice: str, probabilities: dict[str, Any]
) -> None:
    """Unknown choice, wrong keys, bad numbers, bad sum or non-argmax are refused."""
    answers = {"recognition": {"choice": choice, "probabilities": probabilities}}
    with pytest.raises(ProviderInvalidResponseError) as raised:
        validate_t4_answer(answers=answers, options=_OPTIONS, usage=_USAGE)
    assert raised.value.usage == _USAGE


def test_missing_answer_is_invalid() -> None:
    """No recognition answer at all is an invalid response."""
    with pytest.raises(ProviderInvalidResponseError):
        validate_t4_answer(answers={}, options=_OPTIONS, usage=_USAGE)


def test_mention_id_is_deterministic_per_reference() -> None:
    """Retries of one reference share a mention id; other references do not."""
    deployment_id, claim_id = uuid4(), uuid4()
    at = datetime(2026, 12, 6, tzinfo=timezone.utc)

    def mention(output_coordinate: str, version: str = "e3-v") -> UUID:
        return recognition_mention_id(
            deployment_id=deployment_id,
            claim_id=claim_id,
            coordinate=RecognitionCoordinate(
                normalizer_version=version,
                output_coordinate=output_coordinate,
                normalized_at=at,
            ),
        )

    assert mention("relation:0:subject") == mention("relation:0:subject")
    assert mention("relation:0:subject") != mention("relation:0:object")
    assert mention("relation:0:subject") != mention("relation:0:subject", "e3-w")
    assert mention("relation:0:subject").version == 5


class _Meter:
    def __init__(self) -> None:
        self.records: list[tuple[str, str | None, str]] = []

    def record(
        self,
        *,
        call_key: str,
        tier: str | None,
        usage: ProviderCallUsage,
        outcome: str = "ok",
    ) -> None:
        del usage
        self.records.append((call_key, tier, outcome))


def _classify(
    *, status: int | None, message: str = "failed"
) -> tuple[ProviderCallError, _Meter]:
    meter = _Meter()
    error = ProviderCallError(message, usage=_USAGE, status_code=status)
    return (
        _classified_jev_failure(
            error=error,
            meter=meter,  # type: ignore[arg-type]
            receipt_key="resolve:t4:jev",
        ),
        meter,
    )


def test_unknown_model_is_classified_before_outage() -> None:
    """A model the route does not serve is an outage with its own code."""
    error, meter = _classify(status=404, message="model_not_found")
    assert isinstance(error, RecognitionJevUnavailableError)
    assert error.code == "recognition_jev_model_unknown"
    assert error.usage == _USAGE
    assert meter.records == []


@pytest.mark.parametrize("status", (None, 401, 402, 404, 429, 500, 503))
def test_route_failures_are_dependency_outages(status: int | None) -> None:
    """Every status that does not blame this request is an outage, kept retryable."""
    error, meter = _classify(status=status)
    assert isinstance(error, RecognitionJevUnavailableError)
    assert error.code == "recognition_jev_unavailable"
    assert meter.records == []


@pytest.mark.parametrize("status", (400, 413, 422))
def test_request_refusals_are_non_retryable_and_metered(status: int) -> None:
    """A refusal of this request's content fails visibly and never mints."""
    error, meter = _classify(status=status)
    assert isinstance(error, RecognitionJevRefusedError)
    assert error.code == "recognition_jev_refused"
    assert error.usage is None
    assert meter.records == [("resolve:t4:jev:failure", "T4_small", "provider_error")]
