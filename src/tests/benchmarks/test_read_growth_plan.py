"""The read-growth fixture's pure plan: shares, floors, IDs, vectors, samples."""

from datetime import datetime
from datetime import UTC
import hashlib
import json
from pathlib import Path
from uuid import UUID

from benchmarks.read_growth import checks
from benchmarks.read_growth import plan
from benchmarks.read_growth.roles import FixtureCheckError
import pytest

from rememberstack.core.core_manifest import CORE_MANIFEST
from rememberstack.ports.p1_index import P1_VECTOR_DIMENSIONS


def test_plan_counts_apply_the_shares_with_a_ceiling() -> None:
    counts = plan.plan_counts(size=10_000)

    assert counts == plan.PlanCounts(
        size=10_000,
        late=4_000,
        archived=200,
        forgotten=100,
        superseded=250,
        hub=2_500,
        role_tags=plan.FLOOR,
        hub_evidence=100,
        markdown=1_000,
        failed=plan.SMALL_PAGE_FLOOR,
        converting=20,
    )
    assert plan.plan_counts(size=1_001).forgotten == 11


def test_plan_counts_raise_small_shares_to_the_floors() -> None:
    counts = plan.plan_counts(size=1_000)

    assert counts.archived == plan.FLOOR == 101
    assert counts.role_tags == plan.FLOOR
    assert counts.markdown == plan.FLOOR
    assert counts.failed == plan.SMALL_PAGE_FLOOR == 60
    assert counts.hub == 250
    assert plan.plan_counts(size=300).hub == plan.FLOOR
    assert plan.plan_counts(size=300).converting == 1


def test_minimum_size_is_the_smallest_feasible_size() -> None:
    smallest = plan.minimum_size()

    assert plan.plan_counts(size=smallest).feasible()
    assert not plan.plan_counts(size=smallest - 1).feasible()
    assert smallest == 518


def test_claim_cycle_averages_the_typical_count_below_the_heaviest() -> None:
    assert sum(plan.CLAIM_CYCLE) / len(plan.CLAIM_CYCLE) == plan.TYPICAL_CLAIMS
    assert max(plan.CLAIM_CYCLE) < plan.HEAVIEST_CLAIMS


def test_words_are_distinct_and_fixed_width() -> None:
    assert len(plan.WORDS) == 64
    assert len(set(plan.WORDS)) == 64
    assert {len(word) for word in plan.WORDS} == {6}
    assert plan.SEGMENT_LENGTH == 1 + plan.CLAIM_LENGTH + 1 + 8 * 7


def test_calendar_spans_2026_with_a_late_share_and_today_after_it() -> None:
    late_end = plan.LATE_START.timestamp() + plan.LATE_SPAN_SECONDS

    assert plan.START == datetime(2026, 1, 1, tzinfo=UTC)
    assert plan.START.timestamp() + plan.EARLY_SPAN_SECONDS == (
        plan.LATE_START.timestamp()
    )
    assert [month.month for month in plan.MONTHS] == list(range(1, 12))
    assert {month.year for month in plan.MONTHS} == {2026}
    assert late_end + 3 * 86_400 < plan.PROJECTION_AT.timestamp()
    assert plan.PROJECTION_AT < plan.TODAY == datetime(2026, 12, 1, tzinfo=UTC)


def test_common_term_is_a_vocabulary_word() -> None:
    assert plan.COMMON_TERM in plan.WORDS


def test_predicate_names_put_the_role_predicate_first_then_core() -> None:
    names = plan.predicate_names()
    core = {definition.predicate for definition in CORE_MANIFEST.predicates}

    assert len(names) == plan.PREDICATE_COUNT
    assert len(set(names)) == plan.PREDICATE_COUNT
    assert names[0] == plan.ROLE_PREDICATE
    assert set(names[: len(core)]) == core
    assert all(name.startswith("other:") for name in names[len(core) :])


def test_synthetic_id_matches_the_sql_md5_form() -> None:
    expected = hashlib.md5(b"read-growth-1:doc:1").hexdigest()

    assert plan.synthetic_id(kind="doc", key="1") == UUID(expected)
    assert plan.synthetic_id(kind="doc", key="1") != plan.synthetic_id(
        kind="doc", key="2"
    )


def test_vector_literal_is_distinct_non_zero_and_full_width() -> None:
    first = json.loads(plan.vector_literal(n=1))
    second = json.loads(plan.vector_literal(n=2))

    assert len(first) == P1_VECTOR_DIMENSIONS
    assert first[1] == 1
    assert first != second
    assert all(value == 0 for value in first[2:])


@pytest.mark.parametrize(
    ("requested", "available"), [(3, 10), (10, 3), (7, 7), (10_000, 65_123)]
)
def test_sampled_positions_take_the_sample_size_spread_evenly(
    requested: int, available: int
) -> None:
    positions = plan.sampled_positions(requested=requested, available=available)
    expected = plan.sample_size(requested=requested, available=available)

    assert len(positions) == expected
    assert len(set(positions)) == expected
    if requested < available:
        gaps = {b - a for a, b in zip(positions, positions[1:], strict=False)}
        assert max(gaps) - min(gaps) <= 1


def test_compare_expected_passes_equal_values_and_names_differences(
    tmp_path: Path,
) -> None:
    path = tmp_path / "1000.json"
    recorded = {"size": 1000, "tables": {"claims": {"rows": 2, "checksum": "a"}}}
    checks.write_expected(expected_path=path, actual=recorded)

    checks.compare_expected(expected_path=path, actual=recorded)
    changed = {"size": 1000, "tables": {"claims": {"rows": 3, "checksum": "b"}}}
    with pytest.raises(FixtureCheckError, match="table claims"):
        checks.compare_expected(expected_path=path, actual=changed)


def test_compare_expected_refuses_a_size_without_expected_values(
    tmp_path: Path,
) -> None:
    with pytest.raises(FixtureCheckError, match="--rewrite-expected"):
        checks.compare_expected(expected_path=tmp_path / "missing.json", actual={})
