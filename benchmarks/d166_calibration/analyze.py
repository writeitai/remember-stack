"""Threshold selection from labels and Jev answers (D166 design §11 items 3, 4, 6).

No provider call. Every ``different`` label in the fixture is a hard negative:
each real pair was nominated by spelling or profile vector, and each synthetic
``different`` pair was built as a hard negative. "No hard-negative merge"
therefore means no ``different``-labelled pair among the merges.
"""

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
import math
from typing import Any

from rememberstack.spine.identity_convergence import combine_orders
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import PairAnswer
from rememberstack.spine.identity_convergence import verdict_outcome

Z_95 = 1.959963984540054
"""Two-sided 95 % normal quantile used by the Wilson score interval."""

MERGE_PRECISION_FLOOR = 0.97
DIFFERENT_PRECISION_FLOOR = 0.95
ORDER_SWAP_TOLERANCE = 0.02
GUARDED_MIN_QUALIFYING = 125
GUARDED_MIN_REAL = 50


@dataclass(frozen=True)
class Scored:
    """One labelled pair with the answer it is measured on."""

    pair_id: str
    label: str
    real: bool
    answer: PairAnswer


@dataclass(frozen=True)
class Selection:
    """A chosen threshold, or ``None``, with the evidence at that threshold."""

    threshold: float | None
    accepted: int
    correct: int
    lower_bound: float
    recall: float
    real: int = 0


def wilson_lower_bound(*, successes: int, n: int, z: float = Z_95) -> float:
    """Lower end of the Wilson score interval for a proportion.

    With no error it is ``n / (n + z²)``: 125 of 125 correct gives 0.9702,
    124 of 124 gives 0.9699. ``n = 0`` gives 0.
    """
    if n == 0:
        return 0.0
    p = successes / n
    z2 = z * z
    centre = p + z2 / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    return (centre - spread) / (1 + z2 / n)


def select_merge_threshold(*, items: list[Scored]) -> Selection:
    """The smallest ``merge_threshold`` meeting §11 item 3.

    A pair merges at threshold ``t`` when Jev chose ``same`` with
    ``p_same ≥ t``. ``t`` qualifies when no merge is labelled ``different``
    and the Wilson lower bound on ``same`` precision is at least 0.97.
    """
    return _select(
        items=items,
        option="same",
        accepts=lambda selection: (
            selection.correct == selection.accepted
            and selection.lower_bound >= MERGE_PRECISION_FLOOR
        ),
    )


def select_different_threshold(*, items: list[Scored]) -> Selection:
    """The smallest ``different_threshold`` whose Wilson bound is at least 0.95."""
    return _select(
        items=items,
        option="different",
        accepts=lambda selection: selection.lower_bound >= DIFFERENT_PRECISION_FLOOR,
    )


def select_guarded_merge_accept(*, items: list[Scored]) -> Selection:
    """The smallest ``guarded_merge_accept`` meeting §11 item 4, else unset.

    At value ``v`` the stratum's pairs at or above it (Jev chose ``same`` with
    ``p_same ≥ v``) must number at least 125, at least 50 of them real pairs
    from the stores, none labelled ``different``, with a Wilson lower bound on
    ``same`` precision of at least 0.97.
    """
    return _select(
        items=items,
        option="same",
        accepts=lambda selection: (
            selection.accepted >= GUARDED_MIN_QUALIFYING
            and selection.real >= GUARDED_MIN_REAL
            and selection.correct == selection.accepted
            and selection.lower_bound >= MERGE_PRECISION_FLOOR
        ),
    )


def _select(
    *, items: list[Scored], option: str, accepts: Callable[[Selection], bool]
) -> Selection:
    """Scan candidate thresholds upwards; return the first that ``accepts``."""
    labelled = sum(item.label == option for item in items)
    candidates = sorted(
        {_p(item.answer, option) for item in items if item.answer.choice == option}
    )
    for threshold in candidates:
        chosen = [
            item
            for item in items
            if item.answer.choice == option and _p(item.answer, option) >= threshold
        ]
        correct = sum(item.label == option for item in chosen)
        selection = Selection(
            threshold=threshold,
            accepted=len(chosen),
            correct=correct,
            lower_bound=wilson_lower_bound(successes=correct, n=len(chosen)),
            recall=correct / labelled if labelled else 0.0,
            real=sum(item.real for item in chosen),
        )
        if accepts(selection):
            return selection
    return Selection(threshold=None, accepted=0, correct=0, lower_bound=0.0, recall=0.0)


def _p(answer: PairAnswer, option: str) -> float:
    return answer.p_same if option == "same" else answer.p_different


def order_swap_disagreement(
    *, pairs: list[tuple[PairAnswer, PairAnswer]], settings: IdentityConvergenceSettings
) -> float:
    """Share of pairs whose outcome changes when A and B are swapped (§11 item 6)."""
    if not pairs:
        return 0.0
    changed = sum(
        _outcome(answer=forward, settings=settings)
        != _outcome(answer=reverse, settings=settings)
        for forward, reverse in pairs
    )
    return changed / len(pairs)


def _outcome(*, answer: PairAnswer, settings: IdentityConvergenceSettings) -> str:
    return verdict_outcome(
        choice=answer.choice,
        p_same=answer.p_same,
        p_different=answer.p_different,
        settings=settings,
    )


def analyze(
    *, fixture: Iterable[Mapping[str, Any]], answers: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    """Apply design §11 to a labelled fixture and its answers."""
    by_order: dict[tuple[str, str], PairAnswer] = {}
    served: set[str] = set()
    releases: set[str] = set()
    for row in answers:
        if row.get("error"):
            continue
        by_order[(str(row["pair_id"]), str(row["order"]))] = PairAnswer(
            choice=str(row["choice"]),
            p_same=float(row["p_same"]),
            p_different=float(row["p_different"]),
            p_insufficient=float(row["p_insufficient"]),
            confidence=float(row["confidence"]),
        )
        served.add(str(row["served_model"]))
        releases.add(str(row["release"]))
    labelled = [
        record for record in fixture if record.get("label") in ("same", "different")
    ]
    complete = [
        record
        for record in labelled
        if (record["pair_id"], "ab") in by_order
        and (record["pair_id"], "ba") in by_order
    ]
    defaults = IdentityConvergenceSettings.model_validate({})
    single = _measure(records=complete, by_order=by_order, both_orders=False)
    thresholds = defaults.model_copy(
        update={
            "merge_threshold": single["merge"].threshold or defaults.merge_threshold,
            "different_threshold": single["different"].threshold
            or defaults.different_threshold,
        }
    )
    disagreement = order_swap_disagreement(
        pairs=[
            (by_order[(record["pair_id"], "ab")], by_order[(record["pair_id"], "ba")])
            for record in complete
        ],
        settings=thresholds,
    )
    both = disagreement > ORDER_SWAP_TOLERANCE
    chosen = (
        _measure(records=complete, by_order=by_order, both_orders=True)
        if both
        else single
    )
    return {
        "labelled": len(labelled),
        "measured": len(complete),
        "unanswered": len(labelled) - len(complete),
        "served_models": sorted(served),
        "releases": sorted(releases),
        "order_swap_disagreement": disagreement,
        "ask_both_orders": both,
        "single_order": single,
        "result": chosen,
    }


def _measure(
    *,
    records: list[Mapping[str, Any]],
    by_order: Mapping[tuple[str, str], PairAnswer],
    both_orders: bool,
) -> dict[str, Selection]:
    """The three selections on one answer per pair (canonical or combined)."""

    def scored(stratum: str) -> list[Scored]:
        found = []
        for record in records:
            if record["stratum"] != stratum:
                continue
            forward = by_order[(record["pair_id"], "ab")]
            answer = (
                combine_orders(
                    first=forward, second=by_order[(record["pair_id"], "ba")]
                )
                if both_orders
                else forward
            )
            found.append(
                Scored(
                    pair_id=str(record["pair_id"]),
                    label=str(record["label"]),
                    real=record["source"]["kind"] == "store",
                    answer=answer,
                )
            )
        return found

    main = scored("main")
    return {
        "merge": select_merge_threshold(items=main),
        "different": select_different_threshold(items=main),
        "guarded": select_guarded_merge_accept(items=scored("guarded")),
    }


def markdown(
    *, report: Mapping[str, Any], fixture_sha256: str, answers_sha256: str
) -> str:
    """The ``benchmarks/d166.md`` results section for one calibration run."""
    result = report["result"]
    merge, different, guarded = result["merge"], result["different"], result["guarded"]

    def value(selection: Selection) -> str:
        return (
            "unset" if selection.threshold is None else f"`{selection.threshold:.4f}`"
        )

    lines = [
        f"### Calibration run, {date.today().isoformat()}",
        "",
        f"- Release: {', '.join(report['releases']) or 'none'}; served model: "
        f"{', '.join(report['served_models']) or 'none'}.",
        f"- Fixture SHA-256 `{fixture_sha256}`; answers SHA-256 `{answers_sha256}`.",
        f"- Labelled pairs: {report['labelled']}; measured in both orders: "
        f"{report['measured']}; without a valid answer: {report['unanswered']}.",
        f"- Order-swap disagreement: {report['order_swap_disagreement']:.2%} "
        f"(tolerance {ORDER_SWAP_TOLERANCE:.0%}); `ask_both_orders`: "
        f"{'set, measured on both orders combined' if report['ask_both_orders'] else 'unset'}.",
        "",
        "| Setting | Value | Accepted | Correct | Wilson 95 % lower bound | Recall |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
        f"| `merge_threshold` | {value(merge)} | {merge.accepted} | {merge.correct} "
        f"| {merge.lower_bound:.4f} | {merge.recall:.2%} |",
        f"| `different_threshold` | {value(different)} | {different.accepted} "
        f"| {different.correct} | {different.lower_bound:.4f} | {different.recall:.2%} |",
        f"| `guarded_merge_accept` | {value(guarded)} | {guarded.accepted} "
        f"| {guarded.correct} | {guarded.lower_bound:.4f} | {guarded.recall:.2%} |",
        "",
    ]
    if guarded.threshold is None:
        lines.append(
            "`guarded_merge_accept` stays unset: no value had at least "
            f"{GUARDED_MIN_QUALIFYING} qualifying pairs, {GUARDED_MIN_REAL} of them "
            "real, no hard negative and a lower bound of at least 0.97 (§11 item 4)."
        )
    else:
        lines.append(f"Real pairs at `guarded_merge_accept`: {guarded.real}.")
    return "\n".join(lines) + "\n"
