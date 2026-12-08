"""D167 recognition proofs without a database: evidence, mention ids, failures.

The T4 question and its answer validation are proved in
``tests/spine/test_recognition_question.py``.
"""

from datetime import datetime
from datetime import timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID
from uuid import uuid4

import pytest

from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import RecognitionCoordinate
from rememberstack.model import RecognitionJevRefusedError
from rememberstack.model import RecognitionJevUnavailableError
from rememberstack.model import ResolutionCandidate
from rememberstack.model import ResolutionThresholds
from rememberstack.model import T4_MATCH_ACCEPT
from rememberstack.spine.resolver import _classified_jev_failure
from rememberstack.spine.resolver import recognition_mention_id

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


def test_match_threshold_is_the_calibrated_constant() -> None:
    """The default threshold is the one WP-R.1 measured: the value
    ``benchmarks/d167.md`` publishes, which its checked-in answers reproduce
    (``test_checked_in_answers_reproduce_the_recorded_threshold``)."""
    record = Path(__file__).parents[3] / "benchmarks" / "d167.md"
    assert ResolutionThresholds().t4_match_accept == T4_MATCH_ACCEPT
    assert f"`t4_match_accept` = `{T4_MATCH_ACCEPT:g}`" in record.read_text(
        encoding="utf-8"
    )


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
    *, status: int | None, model_unknown: bool = False
) -> tuple[ProviderCallError, _Meter]:
    meter = _Meter()
    error = ProviderCallError(
        "provider call failed",
        usage=_USAGE,
        status_code=status,
        model_unknown=model_unknown,
    )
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
    error, meter = _classify(status=404, model_unknown=True)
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
    unmetered = _classified_jev_failure(
        error=ProviderCallError("failed", usage=_USAGE, status_code=status),
        meter=None,
        receipt_key="resolve:t4:jev",
    )
    assert isinstance(unmetered, RecognitionJevRefusedError)
    assert unmetered.usage == _USAGE  # nothing metered it, so the error keeps it
