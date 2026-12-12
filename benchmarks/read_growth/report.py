"""Gates, known violations and the run's report (D180 §8.4–§8.6).

Pure: the harness hands in each pattern's measured runs; this module decides
the verdicts and writes the JSON report and the Markdown summary.
"""

from collections import Counter
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import json
from pathlib import Path
from typing import Any
from typing import Final

from benchmarks.read_growth.outcome import Outcome
from benchmarks.read_growth.outcome import Status
from rememberstack.spine.query_space.workload.loader import Gate
from rememberstack.spine.query_space.workload.loader import KnownViolation
from rememberstack.spine.query_space.workload.loader import Pair

#: Growth gate: work at the large size at most this many times the small.
GROWTH_FACTOR: Final = 2
#: Time gate: p95 at the large size of the reference pair, in milliseconds.
TIME_LIMIT_MS: Final = 1_000

#: The gates each pair runs (design §8.4).
PAIR_GATES: Final = {
    Pair.PULL_REQUEST: (Gate.GROWTH,),
    Pair.REFERENCE: (Gate.GROWTH, Gate.TIME),
}

ABOVE_THE_CAP: Final = "work above the cap"
OVER_THE_DEADLINE: Final = "over the deadline"


class Verdict(StrEnum):
    """One pattern's verdict; every one but ``pass`` and ``known`` fails the run."""

    PASS = "pass"
    KNOWN = "known violation"
    FAIL = "fail"
    STALE = "stale known violation"
    NOT_MEASURED = "not measured"


#: Verdicts that fail the run.
FAILING: Final = frozenset({Verdict.FAIL, Verdict.STALE, Verdict.NOT_MEASURED})


@dataclass(frozen=True)
class WorkRun:
    """One pattern's work run at one size: its outcome and, when ok, its work."""

    outcome: Outcome
    work: int | None = None


@dataclass(frozen=True)
class LatencyRun:
    """One pattern's latency run at the large size."""

    outcome: Outcome
    p95_ms: float | None = None


@dataclass(frozen=True)
class PatternResult:
    """Everything measured for one pattern in one pair."""

    pattern_id: str
    small: WorkRun
    large: WorkRun
    latency: LatencyRun | None


@dataclass(frozen=True)
class Judgement:
    """A pattern's verdict and the gates behind it."""

    verdict: Verdict
    failed: tuple[Gate, ...]
    stale: tuple[Gate, ...]
    ticket: str | None


def growth_passes(*, small: WorkRun, large: WorkRun) -> bool:
    """Work at the large size is at most twice the work at the small size."""
    if small.work is None or large.work is None:
        return False
    return large.work <= GROWTH_FACTOR * small.work


def time_passes(*, latency: LatencyRun | None) -> bool:
    """The p95 at the large size is at most one second."""
    return (
        latency is not None
        and latency.p95_ms is not None
        and (latency.p95_ms <= TIME_LIMIT_MS)
    )


def judge(
    *, result: PatternResult, pair: Pair, known: KnownViolation | None
) -> Judgement:
    """Apply the gates and ``known_violations.json`` to one pattern (§8.4, §8.5).

    A "not measured" run is never excused by the list. A listed failure of a
    listed gate in this pair does not fail the run, whether it failed by
    measurement or by hitting a cap; a listed gate that now passes does.
    """
    ticket = known.ticket if known is not None else None
    runs = [result.small.outcome, result.large.outcome]
    if Gate.TIME in PAIR_GATES[pair]:
        runs.append(
            result.latency.outcome
            if result.latency is not None
            else Outcome(status=Status.NOT_MEASURED, category="latency_not_run")
        )
    if any(run.status is Status.NOT_MEASURED for run in runs):
        return Judgement(
            verdict=Verdict.NOT_MEASURED, failed=(), stale=(), ticket=ticket
        )
    passed = {
        Gate.GROWTH: growth_passes(small=result.small, large=result.large),
        Gate.TIME: time_passes(latency=result.latency),
    }
    listed = set(known.gates.get(pair, ())) if known is not None else set()
    gates = PAIR_GATES[pair]
    failed = tuple(gate for gate in gates if not passed[gate])
    stale = tuple(gate for gate in gates if passed[gate] and gate in listed)
    if any(gate not in listed for gate in failed):
        verdict = Verdict.FAIL
    elif stale:
        verdict = Verdict.STALE
    elif failed:
        verdict = Verdict.KNOWN
    else:
        verdict = Verdict.PASS
    return Judgement(verdict=verdict, failed=failed, stale=stale, ticket=ticket)


def build_report(
    *,
    pair: Pair,
    sizes: tuple[int, int],
    results: Sequence[PatternResult],
    known: Mapping[str, KnownViolation],
    environment: Mapping[str, Any],
) -> dict[str, Any]:
    """The JSON report: per pattern, both work runs, the ratio, the p95, the verdict."""
    patterns = []
    verdicts: Counter[str] = Counter()
    not_measured: Counter[str] = Counter()
    for result in results:
        judgement = judge(result=result, pair=pair, known=known.get(result.pattern_id))
        verdicts[judgement.verdict.value] += 1
        for run in _runs(result=result):
            if run.status is Status.NOT_MEASURED:
                not_measured[run.category] += 1
        patterns.append(
            {
                "pattern_id": result.pattern_id,
                "work": {
                    "small": _work_json(run=result.small),
                    "large": _work_json(run=result.large),
                },
                "ratio": _ratio(result=result),
                "latency": (
                    None
                    if result.latency is None
                    else {
                        **_outcome_json(outcome=result.latency.outcome),
                        "p95_ms": result.latency.p95_ms,
                    }
                ),
                "verdict": judgement.verdict.value,
                "failed_gates": [gate.value for gate in judgement.failed],
                "stale_gates": [gate.value for gate in judgement.stale],
                "ticket": judgement.ticket,
            }
        )
    return {
        "pair": pair.value,
        "sizes": {"small": sizes[0], "large": sizes[1]},
        "gates": [gate.value for gate in PAIR_GATES[pair]],
        "passed": not any(verdicts[verdict.value] for verdict in FAILING),
        "verdicts": dict(sorted(verdicts.items())),
        "not_measured_runs_by_category": dict(sorted(not_measured.items())),
        "environment": dict(environment),
        "patterns": patterns,
    }


def write_reports(*, report: Mapping[str, Any], directory: Path) -> None:
    """Write ``report.json`` and ``summary.md`` into ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    (directory / "summary.md").write_text(markdown_summary(report=report))


def markdown_summary(*, report: Mapping[str, Any]) -> str:
    """Per pattern: work at both sizes, ratio, p95, verdict and ticket (§8.6)."""
    sizes = report["sizes"]
    timed = "time" in report["gates"]
    lines = [
        f"# Read growth: {report['pair']} pair "
        f"({sizes['small']:,} / {sizes['large']:,} documents)",
        "",
        f"**{'Passed' if report['passed'] else 'Failed'}.** Verdicts: "
        + ", ".join(f"{name} {count}" for name, count in report["verdicts"].items()),
        "",
    ]
    if report["not_measured_runs_by_category"]:
        lines += [
            "Not-measured runs by category: "
            + ", ".join(
                f"{name} {count}"
                for name, count in report["not_measured_runs_by_category"].items()
            ),
            "",
        ]
    lines += [
        f"| Pattern | Work ({sizes['small']:,}) | Work ({sizes['large']:,}) | Ratio "
        "| p95 | Verdict | Ticket |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for pattern in report["patterns"]:
        ratio = pattern["ratio"]
        lines.append(
            "| "
            + " | ".join(
                (
                    f"`{pattern['pattern_id']}`",
                    _work_cell(run=pattern["work"]["small"]),
                    _work_cell(run=pattern["work"]["large"]),
                    "" if ratio is None else f"{ratio:.2f}",
                    _latency_cell(latency=pattern["latency"]) if timed else "not run",
                    pattern["verdict"],
                    pattern["ticket"] or "",
                )
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def _runs(*, result: PatternResult) -> list[Outcome]:
    """The outcomes of every run of one pattern."""
    runs = [result.small.outcome, result.large.outcome]
    if result.latency is not None:
        runs.append(result.latency.outcome)
    return runs


def _ratio(*, result: PatternResult) -> float | None:
    """Large work over small work, when both were measured and small is not zero."""
    if result.small.work is None or result.large.work is None:
        return None
    if result.small.work == 0:
        return None
    return round(result.large.work / result.small.work, 3)


def _outcome_json(*, outcome: Outcome) -> dict[str, str]:
    """An outcome as JSON."""
    return {
        "status": outcome.status.value,
        "category": outcome.category,
        "detail": outcome.detail,
    }


def _work_json(*, run: WorkRun) -> dict[str, Any]:
    """A work run as JSON."""
    return {**_outcome_json(outcome=run.outcome), "work": run.work}


def _work_cell(*, run: Mapping[str, Any]) -> str:
    """A work run in the summary table."""
    if run["status"] == Status.OK:
        return f"{run['work']:,}"
    if run["status"] == Status.CAPPED:
        return ABOVE_THE_CAP
    return f"not measured ({run['category']})"


def _latency_cell(*, latency: Mapping[str, Any] | None) -> str:
    """A latency run in the summary table."""
    if latency is None:
        return "not run"
    if latency["status"] == Status.OK:
        return f"{latency['p95_ms']:,.0f} ms"
    if latency["status"] == Status.CAPPED:
        return OVER_THE_DEADLINE
    return f"not measured ({latency['category']})"
