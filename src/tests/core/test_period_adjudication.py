"""D140 §8.2 (WP-ET.7) pieces that need no database."""

from datetime import datetime
from datetime import UTC
from decimal import Decimal
from uuid import uuid4

from pydantic import ValidationError
import pytest

from rememberstack.adapters.testing import FakeModelProvider
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model.claims import ClaimValidPrecision
from rememberstack.spine.fact_adjudication import _single_in_force_window
from rememberstack.spine.fact_window_review import FactWindowReviewer
from rememberstack.spine.fact_window_review import PromptWindowReview
from rememberstack.spine.fact_window_review import review_prompt
from rememberstack.workers.base import Worker
from tests.workers.e3_test_doubles import RecordingCostMeter

_START = datetime(2015, 1, 1, tzinfo=UTC)
_END = datetime(2024, 1, 1, tzinfo=UTC)


def test_one_closed_period_is_a_day_window_and_an_open_one_is_ongoing() -> None:
    """In-force bounds are already canonical: the end is not advanced."""
    closed = _single_in_force_window(
        {"source_in_force": [{"from": _START.isoformat(), "until": _END.isoformat()}]}
    )
    assert closed is not None
    assert (closed.valid_from, closed.valid_until, closed.valid_precision) == (
        _START,
        _END,
        ClaimValidPrecision.DAY,
    )
    ongoing = _single_in_force_window(
        {"source_in_force": [{"from": _START.isoformat(), "until": None}]}
    )
    assert ongoing is not None
    assert ongoing.valid_precision is ClaimValidPrecision.OPEN
    assert ongoing.valid_until is None


def test_no_single_period_window_for_none_or_several_periods() -> None:
    """Several periods (text that left and came back) are left to the model."""
    assert _single_in_force_window(None) is None
    assert _single_in_force_window({"source_in_force": []}) is None
    assert (
        _single_in_force_window(
            {
                "source_in_force": [
                    {"from": _START.isoformat(), "until": _END.isoformat()},
                    {"from": "2025-01-01T00:00:00+00:00", "until": None},
                ]
            }
        )
        is None
    )


def test_review_answer_shape_is_enforced() -> None:
    """Replace needs a grounded window; keep must not carry one."""
    with pytest.raises(ValidationError):
        PromptWindowReview(
            decision="replace", window=None, confidence=0.9, rationale="x"
        )
    kept = PromptWindowReview(
        decision="keep", window=None, confidence=0.9, rationale="x"
    )
    assert kept.window is None
    assert "IN-FORCE PERIODS" in review_prompt(presentation={"claims": []})


def test_window_review_failure_is_metered_once_at_the_worker_boundary() -> None:
    usage = ProviderCallUsage(
        model_name="review-chat-model",
        tokens_in=180,
        tokens_out=15,
        cost_usd=Decimal("0.001"),
        latency_ms=20,
    )
    error = ProviderCallError("paid provider failure", usage=usage)

    def fail(_prompt: str, _type_name: str) -> dict[str, object]:
        raise error

    reviewer = FactWindowReviewer(
        engine=None,  # type: ignore[arg-type]
        model_provider=FakeModelProvider(generate_router=fail),
        model="review-chat-model",
    )
    meter = RecordingCostMeter()
    with pytest.raises(ProviderCallError) as failure:
        reviewer._infer(
            inputs={"digest": "same-input", "presentation": {}},
            meter=meter,
            call_key="review",
            fact_id=uuid4(),
        )
    assert failure.value is error
    assert meter.records == []
    Worker._record_failed_provider_usage(meter=meter, exception=failure.value)
    assert meter.records == [("provider_failure", "failed_response")]
