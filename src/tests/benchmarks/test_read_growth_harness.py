"""The read-growth harness's pure rules (D180 §8.3–§8.5), with fakes only.

Gate arithmetic, the nearest-rank p95, known-violation handling, role
substitution, the cursor-oracle procedure and the outcome checks.
"""

from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import replace

from benchmarks.read_growth.outcome import bound_ids
from benchmarks.read_growth.outcome import CursorPage
from benchmarks.read_growth.outcome import follow_cursor
from benchmarks.read_growth.outcome import http_outcome
from benchmarks.read_growth.outcome import item_count
from benchmarks.read_growth.outcome import MAX_CURSOR_REQUESTS
from benchmarks.read_growth.outcome import MissingRole
from benchmarks.read_growth.outcome import nearest_rank_percentile
from benchmarks.read_growth.outcome import not_measured
from benchmarks.read_growth.outcome import OK
from benchmarks.read_growth.outcome import Outcome
from benchmarks.read_growth.outcome import page_items
from benchmarks.read_growth.outcome import sql_outcome
from benchmarks.read_growth.outcome import Status
from benchmarks.read_growth.outcome import substitute
from benchmarks.read_growth.report import build_report
from benchmarks.read_growth.report import growth_passes
from benchmarks.read_growth.report import judge
from benchmarks.read_growth.report import LatencyRun
from benchmarks.read_growth.report import markdown_summary
from benchmarks.read_growth.report import PatternResult
from benchmarks.read_growth.report import time_passes
from benchmarks.read_growth.report import Verdict
from benchmarks.read_growth.report import WorkRun
from benchmarks.read_growth.run import _failed_first_page
import pytest

from rememberstack.spine.query_space.workload.loader import EntryKind
from rememberstack.spine.query_space.workload.loader import Expectation
from rememberstack.spine.query_space.workload.loader import Gate
from rememberstack.spine.query_space.workload.loader import KnownViolation
from rememberstack.spine.query_space.workload.loader import load_catalog
from rememberstack.spine.query_space.workload.loader import Pair
from rememberstack.spine.query_space.workload.loader import WorkloadEntry

_CAPPED = Outcome(status=Status.CAPPED, category="timeout")
_BROKEN = not_measured(category="expect_rows", detail="0 row(s)")
_HUB = "00000000-0000-0000-0000-00000000000a"


def _work(work: int | None, outcome: Outcome = OK) -> WorkRun:
    return WorkRun(outcome=outcome, work=work)


def _result(
    *, small: WorkRun, large: WorkRun, latency: LatencyRun | None = None
) -> PatternResult:
    return PatternResult(
        pattern_id="console.list:default", small=small, large=large, latency=latency
    )


def _known(**gates: Sequence[Gate]) -> KnownViolation:
    return KnownViolation(
        pattern_id="console.list:default",
        ticket="ticket-1",
        gates={Pair(pair): tuple(listed) for pair, listed in gates.items()},
    )


def _entry(**fields: object) -> WorkloadEntry:
    entry = WorkloadEntry(
        pattern_id="console.list:default",
        kind=EntryKind.SQL,
        expect=Expectation.ROWS,
        sql="SELECT 1",
        parameters=(),
        options={},
        method=None,
        route=None,
        path={},
        query={},
        body=None,
        saved_query=None,
        oracle=None,
        next_page_of=None,
        page_by=None,
        page_size=None,
        not_null=(),
        boundaries=(),
        source=(),
        statement_hash=None,
    )
    return replace(entry, **fields)  # type: ignore[arg-type]


def _query_result(
    *,
    rows: Sequence[Sequence[object]] = ((1,),),
    columns: Sequence[str] = ("id",),
    **fields: object,
) -> dict[str, object]:
    return {
        "columns": [{"name": name} for name in columns],
        "rows": [list(row) for row in rows],
        "error_code": None,
        "truncated": False,
        "truncation_reason": None,
        "semantic_invocations": [],
        "graph_invocations": [],
        **fields,
    }


# -- gate arithmetic -----------------------------------------------------------


def test_growth_allows_at_most_twice_the_small_work() -> None:
    assert growth_passes(small=_work(100), large=_work(200))
    assert not growth_passes(small=_work(100), large=_work(201))
    assert growth_passes(small=_work(0), large=_work(0))
    assert not growth_passes(small=_work(0), large=_work(1))


def test_growth_fails_when_either_size_hit_the_cap() -> None:
    assert not growth_passes(small=_work(None, _CAPPED), large=_work(10))
    assert not growth_passes(small=_work(10), large=_work(None, _CAPPED))


def test_time_allows_one_second_at_the_95th_percentile() -> None:
    assert time_passes(latency=LatencyRun(outcome=OK, p95_ms=1_000))
    assert not time_passes(latency=LatencyRun(outcome=OK, p95_ms=1_000.1))
    assert not time_passes(latency=LatencyRun(outcome=_CAPPED))
    assert not time_passes(latency=None)


# -- nearest-rank p95 ----------------------------------------------------------


def test_nearest_rank_p95_of_twenty_samples_is_the_nineteenth() -> None:
    samples = [float(value) for value in range(20, 0, -1)]

    assert nearest_rank_percentile(samples=samples, percentile=95) == 19.0


@pytest.mark.parametrize(
    ("samples", "expected"), [([7.0], 7.0), ([1.0, 2.0], 2.0), ([3.0, 1.0, 2.0], 3.0)]
)
def test_nearest_rank_takes_a_sample_never_an_interpolation(
    samples: list[float], expected: float
) -> None:
    assert nearest_rank_percentile(samples=samples, percentile=95) == expected


def test_nearest_rank_needs_samples() -> None:
    with pytest.raises(ValueError, match="no samples"):
        nearest_rank_percentile(samples=[], percentile=95)


# -- known violations ----------------------------------------------------------


def test_unlisted_growth_failure_fails() -> None:
    judgement = judge(
        result=_result(small=_work(10), large=_work(100)),
        pair=Pair.PULL_REQUEST,
        known=None,
    )

    assert judgement.verdict is Verdict.FAIL
    assert judgement.failed == (Gate.GROWTH,)


def test_listed_failure_does_not_fail_the_run_measured_or_capped() -> None:
    known = _known(pull_request=[Gate.GROWTH])
    for large in (_work(100), _work(None, _CAPPED)):
        judgement = judge(
            result=_result(small=_work(10), large=large),
            pair=Pair.PULL_REQUEST,
            known=known,
        )

        assert judgement.verdict is Verdict.KNOWN
        assert judgement.ticket == "ticket-1"


def test_listed_gate_that_now_passes_is_stale() -> None:
    judgement = judge(
        result=_result(small=_work(10), large=_work(12)),
        pair=Pair.PULL_REQUEST,
        known=_known(pull_request=[Gate.GROWTH]),
    )

    assert judgement.verdict is Verdict.STALE
    assert judgement.stale == (Gate.GROWTH,)


def test_a_listing_for_the_other_pair_neither_excuses_nor_goes_stale() -> None:
    known = _known(reference=[Gate.GROWTH, Gate.TIME])

    passing = judge(
        result=_result(small=_work(10), large=_work(12)),
        pair=Pair.PULL_REQUEST,
        known=known,
    )
    failing = judge(
        result=_result(small=_work(10), large=_work(100)),
        pair=Pair.PULL_REQUEST,
        known=known,
    )

    assert passing.verdict is Verdict.PASS
    assert failing.verdict is Verdict.FAIL


def test_not_measured_is_never_excused_by_the_list() -> None:
    for small, large in (
        (_work(None, _BROKEN), _work(100)),
        (_work(10), _work(None, _BROKEN)),
    ):
        judgement = judge(
            result=_result(small=small, large=large),
            pair=Pair.PULL_REQUEST,
            known=_known(pull_request=[Gate.GROWTH]),
        )

        assert judgement.verdict is Verdict.NOT_MEASURED


def test_reference_pair_judges_time_separately() -> None:
    slow = LatencyRun(outcome=_CAPPED)
    known = _known(reference=[Gate.TIME])

    excused = judge(
        result=_result(small=_work(10), large=_work(12), latency=slow),
        pair=Pair.REFERENCE,
        known=known,
    )
    stale = judge(
        result=_result(
            small=_work(10), large=_work(12), latency=LatencyRun(outcome=OK, p95_ms=40)
        ),
        pair=Pair.REFERENCE,
        known=known,
    )
    missing = judge(
        result=_result(small=_work(10), large=_work(12), latency=None),
        pair=Pair.REFERENCE,
        known=None,
    )

    assert (excused.verdict, excused.failed) == (Verdict.KNOWN, (Gate.TIME,))
    assert (stale.verdict, stale.stale) == (Verdict.STALE, (Gate.TIME,))
    assert missing.verdict is Verdict.NOT_MEASURED


def test_an_unlisted_failure_outranks_a_stale_listing() -> None:
    judgement = judge(
        result=_result(
            small=_work(10), large=_work(100), latency=LatencyRun(outcome=OK, p95_ms=5)
        ),
        pair=Pair.REFERENCE,
        known=_known(reference=[Gate.TIME]),
    )

    assert judgement.verdict is Verdict.FAIL
    assert judgement.stale == (Gate.TIME,)


def test_report_passes_only_without_failing_verdicts() -> None:
    known = {"console.list:default": _known(pull_request=[Gate.GROWTH])}
    excused = build_report(
        pair=Pair.PULL_REQUEST,
        sizes=(1_000, 10_000),
        results=[_result(small=_work(10), large=_work(None, _CAPPED))],
        known=known,
        environment={},
    )
    broken = build_report(
        pair=Pair.PULL_REQUEST,
        sizes=(1_000, 10_000),
        results=[_result(small=_work(None, _BROKEN), large=_work(10))],
        known=known,
        environment={},
    )

    assert excused["passed"] is True
    assert broken["passed"] is False
    assert broken["not_measured_runs_by_category"] == {"expect_rows": 1}


def test_summary_names_caps_ratios_and_tickets() -> None:
    report = build_report(
        pair=Pair.REFERENCE,
        sizes=(10_000, 100_000),
        results=[
            _result(
                small=_work(1_000),
                large=_work(None, _CAPPED),
                latency=LatencyRun(outcome=_CAPPED),
            ),
            replace(
                _result(
                    small=_work(10),
                    large=_work(15),
                    latency=LatencyRun(outcome=OK, p95_ms=12.5),
                ),
                pattern_id="example.ok",
            ),
        ],
        known={"console.list:default": _known(reference=[Gate.GROWTH, Gate.TIME])},
        environment={},
    )

    summary = markdown_summary(report=report)

    assert (
        "| `console.list:default` | 1,000 | work above the cap |  "
        "| over the deadline | known violation | ticket-1 |"
    ) in summary
    assert "| `example.ok` | 10 | 15 | 1.50 | 12 ms | pass |  |" in summary


# -- role substitution ---------------------------------------------------------


def test_roles_are_substituted_wherever_a_value_stands() -> None:
    roles = {"deployment": "d", "hub_entity": _HUB, "tags": ["t1", "t2"]}

    value = substitute(
        value={
            "entity_ids": [{"role": "hub_entity"}, "literal"],
            "documents": {"tags": {"all": {"role": "tags"}}},
            "nested": [[{"role": "deployment"}]],
            "k": 5,
        },
        roles=roles,
    )

    assert value == {
        "entity_ids": [_HUB, "literal"],
        "documents": {"tags": {"all": ["t1", "t2"]}},
        "nested": [["d"]],
        "k": 5,
    }
    assert substitute(value=[{"role": "deployment"}, 3], roles=roles) == ["d", 3]


def test_a_missing_role_is_named() -> None:
    with pytest.raises(MissingRole, match="next_cursor"):
        substitute(value={"cursor": {"role": "next_cursor"}}, roles={})


# -- the cursor-oracle procedure -----------------------------------------------


def _pages(
    *pages: tuple[Sequence[str], str | None],
) -> tuple[Callable[[str | None], CursorPage], list[str | None]]:
    """A fake read serving the pages in order; records the cursors it got."""
    asked: list[str | None] = []

    def fetch(cursor: str | None) -> CursorPage:
        ids, next_cursor = pages[len(asked)]
        asked.append(cursor)
        return CursorPage(outcome=OK, ids=ids, next_cursor=next_cursor)

    return fetch, asked


_ORACLE = [f"id-{n:03d}" for n in range(101)]


def test_two_full_pages_match_the_oracle_prefix() -> None:
    fetch, asked = _pages((_ORACLE[:50], "c1"), (_ORACLE[50:100], "c2"))

    outcome, first_cursor = follow_cursor(fetch=fetch, oracle=_ORACLE, page_size=50)

    assert outcome == OK
    assert first_cursor == "c1"
    assert asked == [None, "c1"]


def test_short_and_empty_pages_are_followed_to_the_target() -> None:
    fetch, asked = _pages(
        (_ORACLE[:10], "c1"),
        ([], "c2"),
        (_ORACLE[10:60], "c3"),
        (_ORACLE[60:110], "c4"),
    )

    outcome, first_cursor = follow_cursor(fetch=fetch, oracle=_ORACLE, page_size=50)

    assert outcome == OK
    assert first_cursor == "c1"
    assert asked == [None, "c1", "c2", "c3"]


def test_the_target_is_the_oracle_count_when_it_is_smaller() -> None:
    oracle = _ORACLE[:30]
    fetch, _ = _pages((oracle[:20], "c1"), (oracle[20:], None))

    outcome, _ = follow_cursor(fetch=fetch, oracle=oracle, page_size=20)

    assert outcome == OK


def test_an_early_end_fails() -> None:
    fetch, _ = _pages((_ORACLE[:50], "c1"), (_ORACLE[50:70], None))

    outcome, _ = follow_cursor(fetch=fetch, oracle=_ORACLE, page_size=50)

    assert (outcome.status, outcome.category) == (Status.NOT_MEASURED, "cursor")
    assert "70 of 100" in outcome.detail


def test_a_repeated_cursor_fails() -> None:
    fetch, _ = _pages((_ORACLE[:10], "c1"), (_ORACLE[10:20], "c1"))

    outcome, _ = follow_cursor(fetch=fetch, oracle=_ORACLE, page_size=50)

    assert outcome.detail == "a cursor repeated"


def test_the_request_limit_fails() -> None:
    pages = [([], f"c{n}") for n in range(MAX_CURSOR_REQUESTS)]
    fetch, asked = _pages(*pages)

    outcome, _ = follow_cursor(fetch=fetch, oracle=_ORACLE, page_size=50)

    assert outcome.category == "cursor"
    assert len(asked) == MAX_CURSOR_REQUESTS


def test_skipped_repeated_or_extra_items_fail() -> None:
    skipped = _ORACLE[:49] + _ORACLE[50:51]
    for second in (skipped, _ORACLE[49:99]):
        fetch, _ = _pages((_ORACLE[:50], "c1"), (second, "c2"))

        outcome, _ = follow_cursor(fetch=fetch, oracle=_ORACLE, page_size=50)

        assert outcome.detail == "the items differ from the oracle's sequence"
    fetch, _ = _pages((_ORACLE[:3] + ["extra"], None))
    outcome, _ = follow_cursor(fetch=fetch, oracle=_ORACLE[:3], page_size=50)
    assert outcome.category == "cursor"


def test_a_failed_page_ends_the_procedure_with_its_outcome() -> None:
    def fetch(cursor: str | None) -> CursorPage:
        return CursorPage(outcome=_CAPPED, ids=(), next_cursor=None)

    outcome, _ = follow_cursor(fetch=fetch, oracle=_ORACLE, page_size=50)

    assert outcome == _CAPPED


def test_page_items_take_each_items_first_id_field() -> None:
    body = {
        "temporal_scope": {"mode": "current"},
        "entities": [],
        "facts": [{"kind": "relation", "fact_id": "F1"}, {"fact_id": "F2"}],
        "next_cursor": "c",
    }

    assert page_items(body=body) == ["f1", "f2"]
    assert page_items(body={"documents": [], "next_cursor": "c"}) == []


# -- outcome checks ------------------------------------------------------------


def test_sql_timeouts_and_confirmed_temp_file_limits_are_capped() -> None:
    entry = _entry()

    def outcome(code: str, sqlstates: frozenset[str] = frozenset()) -> Outcome:
        return sql_outcome(
            entry=entry,
            result=_query_result(error_code=code, error_message="m"),
            sqlstates=sqlstates,
            ids=frozenset(),
            page_size=None,
            first_row_id=None,
        )

    assert outcome("statement_timeout").status is Status.CAPPED
    assert outcome("resource_limit", frozenset({"53400"})).category == (
        "temp_file_limit"
    )
    assert outcome("resource_limit").status is Status.NOT_MEASURED
    assert outcome("quota_exceeded").status is Status.NOT_MEASURED
    assert outcome("execution_error", frozenset({"25P04"})).category == "timeout"


def test_sql_boundaries_must_be_listed_and_deadlines_cap() -> None:
    def outcome(entry: WorkloadEntry, **fields: object) -> Outcome:
        return sql_outcome(
            entry=entry,
            result={**_query_result(), **fields},
            sqlstates=frozenset(),
            ids=frozenset(),
            page_size=None,
            first_row_id=None,
        )

    row_cap = {"truncated": True, "truncation_reason": "row_cap"}
    ann = {"semantic_invocations": [{"termination_reason": "p1_ann_scan_bound"}]}
    complete = {"semantic_invocations": [{"termination_reason": "completed"}]}
    timed = {
        "graph_invocations": [{"truncated": True, "truncation_reason": "time_budget"}]
    }

    assert outcome(_entry(), **row_cap).category == "boundary"
    assert outcome(_entry(boundaries=("row_cap",)), **row_cap) == OK
    assert outcome(_entry(), **ann).detail == "ann_scan_bound"
    assert outcome(_entry(), **complete) == OK
    assert outcome(_entry(), **timed).status is Status.CAPPED


def test_sql_expectations() -> None:
    def outcome(
        entry: WorkloadEntry, rows: Sequence[Sequence[object]], **kw: object
    ) -> Outcome:
        return sql_outcome(
            entry=entry,
            result=_query_result(rows=rows, columns=("item", "source_text")),
            sqlstates=frozenset(),
            ids=frozenset({_HUB}),
            page_size=kw.get("page_size"),  # type: ignore[arg-type]
            first_row_id=None,
        )

    more = _entry(expect=Expectation.MORE)
    item = _entry(expect=Expectation.ITEM)
    full = [({"entity_id": "x"}, "t")] * 3

    assert outcome(more, full, page_size=2) == OK
    assert outcome(more, full[:2], page_size=2).category == "expect_more"
    assert outcome(_entry(expect=Expectation.EMPTY), []) == OK
    assert outcome(_entry(), []).category == "expect_rows"
    assert outcome(item, [({"entity_id": _HUB.upper()}, "t")]) == OK
    assert outcome(item, [(None, "t")]).category == "expect_item"
    assert outcome(item, [({"entity_id": "other"}, "t")]).category == "expect_item"
    assert (
        outcome(_entry(not_null=("source_text",)), [({}, None)]).category == "not_null"
    )


def test_sql_next_page_starts_at_the_lookahead_row() -> None:
    entry = _entry(page_by="id", next_page_of="console.list:default", page_size=2)

    def outcome(first: str) -> Outcome:
        return sql_outcome(
            entry=entry,
            result=_query_result(rows=[(first,), ("z",)]),
            sqlstates=frozenset(),
            ids=frozenset(),
            page_size=2,
            first_row_id="c",
        )

    assert outcome("c") == OK
    assert outcome("d").category == "keyset"


def test_http_failures_are_capped_only_for_timeouts() -> None:
    entry = _entry(kind=EntryKind.HTTP)

    def outcome(
        status: int, *, sqlstates: frozenset[str] = frozenset(), timed_out: bool = False
    ) -> Outcome:
        return http_outcome(
            entry=entry,
            status_code=status,
            body={"detail": "live graph timed out"},
            sqlstates=sqlstates,
            timed_out=timed_out,
            ids=frozenset(),
            cursor_page=False,
        )

    assert outcome(503, sqlstates=frozenset({"57014"})).status is Status.CAPPED
    assert outcome(503, sqlstates=frozenset({"25P04"})).status is Status.CAPPED
    assert outcome(503, timed_out=True).status is Status.CAPPED
    assert outcome(503).category == "http_503"
    assert outcome(500).status is Status.NOT_MEASURED


def test_an_answer_after_the_operation_budget_ran_out_is_capped() -> None:
    # The engine answers an expired budget with an empty boundary envelope.
    outcome = http_outcome(
        entry=_entry(kind=EntryKind.HTTP),
        status_code=200,
        body={"facts": [], "negative": {"kind": "boundary"}},
        sqlstates=frozenset(),
        timed_out=True,
        ids=frozenset(),
        cursor_page=False,
    )

    assert (outcome.status, outcome.category) == (Status.CAPPED, "deadline_boundary")


def test_http_truncations_that_are_the_page_are_not_boundaries() -> None:
    def envelope(reason: str | None) -> dict[str, object]:
        return {
            "facts": [{"fact_id": _HUB}],
            "truncation": {
                "truncated": True,
                "returned": 1,
                "estimated_total": 9,
                "reason": reason,
            },
            "next_cursor": None,
        }

    def outcome(body: object, entry: WorkloadEntry | None = None) -> Outcome:
        return http_outcome(
            entry=entry or _entry(kind=EntryKind.HTTP),
            status_code=200,
            body=body,
            sqlstates=frozenset(),
            timed_out=False,
            ids=frozenset({_HUB}),
            cursor_page=False,
        )

    assert outcome(envelope(None)) == OK
    assert outcome(envelope("p1_k_filled")) == OK
    assert outcome(envelope("p1_deadline")).category == "deadline_boundary"
    assert outcome(envelope("entity_scope_too_broad")).category == "boundary"
    assert (
        outcome(
            {"claims_and_sources": envelope("result_budget")},
            _entry(kind=EntryKind.HTTP, boundaries=("result_budget",)),
        )
        == OK
    )


def test_http_expectations() -> None:
    def outcome(expect: Expectation, body: object) -> Outcome:
        return http_outcome(
            entry=_entry(kind=EntryKind.HTTP, expect=expect),
            status_code=200,
            body=body,
            sqlstates=frozenset(),
            timed_out=False,
            ids=frozenset({_HUB}),
            cursor_page=False,
        )

    negative = {"facts": [], "evidence": [], "negative": {"kind": "absent"}}

    assert outcome(Expectation.ROWS, negative).category == "expect_rows"
    assert outcome(Expectation.ROWS, {"build_revision": "x"}) == OK
    assert outcome(Expectation.ROWS, [{"name": "op"}]) == OK
    assert outcome(Expectation.MORE, {"documents": [{}], "next_cursor": "c"}) == OK
    assert outcome(Expectation.MORE, {"documents": [{}], "next_cursor": None}) != OK
    assert outcome(Expectation.ITEM, {"facts": [{"fact_id": _HUB}]}) == OK
    assert outcome(Expectation.ITEM, {"facts": []}) != OK


def test_item_count_counts_every_array_element() -> None:
    assert item_count(body=[]) == 0
    assert item_count(body={"a": [1, 2], "b": {"c": [3]}}) == 3
    assert item_count(body={"a": [], "b": {"c": []}}) == 0
    assert item_count(body={"build_revision": "x"}) == 1


# -- next pages ----------------------------------------------------------------


def test_a_next_page_fails_as_its_failed_first_page_without_a_read() -> None:
    page2 = _entry(
        pattern_id="console.list:default:page2", next_page_of="console.list:default"
    )

    assert _failed_first_page(entry=page2, outcomes={}) is None
    assert (
        _failed_first_page(entry=page2, outcomes={"console.list:default": OK}) is None
    )
    assert _failed_first_page(
        entry=page2, outcomes={"console.list:default": _CAPPED}
    ) == Outcome(status=Status.CAPPED, category="first_page_timeout")
    assert _failed_first_page(entry=_entry(), outcomes={"": _BROKEN}) is None


class _EveryRole(dict[str, object]):
    def __missing__(self, key: str) -> object:
        return key


def test_every_item_read_binds_a_row_id() -> None:
    """An item expectation passes only on a bound ID, so each needs one."""
    unbound = [
        entry.pattern_id
        for entry in load_catalog().entries
        if entry.expect is Expectation.ITEM
        and not bound_ids(entry=entry, roles=_EveryRole())
    ]
    assert unbound == []
