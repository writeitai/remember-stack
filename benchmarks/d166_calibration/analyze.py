"""Threshold selection from labels and Jev answers (D166 design §11 items 3, 4, 6).

No provider call. Every ``different`` label in the fixture is a hard negative:
each real pair was nominated by spelling or profile vector, and each synthetic
``different`` pair was built as a hard negative. "No hard-negative merge"
therefore means no ``different``-labelled pair among the merges.

A threshold ``t`` accepts a pair when Jev chose the option with probability
``≥ t``, as the engine's ``verdict_outcome`` does. Each distinct set of
accepted pairs is evaluated at the lowest cutoff that yields it (the lowest
observed score for the largest set, otherwise the next float above the
highest score it leaves out), and the chosen cutoff is published at full
round-trip precision, so applying the published value reproduces exactly the
decisions analysed.

Only a complete measurement publishes anything: when any labelled pair lacks
a valid answer in both orders, the result is provisional.
"""

from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
import math
from typing import Any

from benchmarks.d166_calibration.fixture import states_digest
from rememberstack.spine.identity_convergence import combine_orders
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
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


class AnalysisRefusedError(ValueError):
    """The answers cannot be analysed against this fixture."""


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


def select_merge_threshold(
    *, items: list[Scored], positives: int | None = None
) -> Selection:
    """The smallest ``merge_threshold`` meeting §11 item 3.

    A pair merges at threshold ``t`` when Jev chose ``same`` with
    ``p_same ≥ t``. ``t`` qualifies when no merge is labelled ``different``
    and the Wilson lower bound on ``same`` precision is at least 0.97.
    ``positives`` is the recall denominator, every labelled ``same`` pair
    (defaults to those in ``items``).
    """
    return _select(
        items=items,
        option="same",
        positives=positives,
        accepts=lambda selection: (
            selection.correct == selection.accepted
            and selection.lower_bound >= MERGE_PRECISION_FLOOR
        ),
    )


def select_different_threshold(
    *, items: list[Scored], positives: int | None = None
) -> Selection:
    """The smallest ``different_threshold`` whose Wilson bound is at least 0.95.

    Fitted on both strata: a cannot-link applies whatever the merge guards say.
    """
    return _select(
        items=items,
        option="different",
        positives=positives,
        accepts=lambda selection: selection.lower_bound >= DIFFERENT_PRECISION_FLOOR,
    )


def select_guarded_merge_accept(
    *, items: list[Scored], positives: int | None = None
) -> Selection:
    """The smallest ``guarded_merge_accept`` meeting §11 item 4, else unset.

    At value ``v`` the stratum's pairs at or above it (Jev chose ``same`` with
    ``p_same ≥ v``) must number at least 125, at least 50 of them real pairs
    from the stores, none labelled ``different``, with a Wilson lower bound on
    ``same`` precision of at least 0.97.
    """
    return _select(
        items=items,
        option="same",
        positives=positives,
        accepts=lambda selection: (
            selection.accepted >= GUARDED_MIN_QUALIFYING
            and selection.real >= GUARDED_MIN_REAL
            and selection.correct == selection.accepted
            and selection.lower_bound >= MERGE_PRECISION_FLOOR
        ),
    )


def _select(
    *,
    items: list[Scored],
    option: str,
    positives: int | None,
    accepts: Callable[[Selection], bool],
) -> Selection:
    """Scan the acceptance sets from largest to smallest; return the first accepted.

    Each set is evaluated at the lowest cutoff that yields it, which is the
    value published.
    """
    if positives is None:
        positives = sum(item.label == option for item in items)
    scores = sorted(
        {_p(item.answer, option) for item in items if item.answer.choice == option}
    )
    cutoffs = [
        score if index == 0 else math.nextafter(scores[index - 1], math.inf)
        for index, score in enumerate(scores)
    ]
    for cutoff in cutoffs:
        chosen = [
            item
            for item in items
            if item.answer.choice == option and _p(item.answer, option) >= cutoff
        ]
        correct = sum(item.label == option for item in chosen)
        selection = Selection(
            threshold=cutoff,
            accepted=len(chosen),
            correct=correct,
            lower_bound=wilson_lower_bound(successes=correct, n=len(chosen)),
            recall=correct / positives if positives else 0.0,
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
    *,
    fixture: list[dict[str, Any]],
    header: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Apply design §11 to a labelled fixture and its answers ledger.

    Refuses a ledger written for other states, another question or renderer,
    or answered by more than one served model.
    """
    expected = {
        "fixture_states_sha256": states_digest(records=fixture),
        "question_version": IDENTITY_PAIR_QUESTION_VERSION,
        "renderer": IDENTITY_STATE_RENDERER_VERSION,
    }
    for key, value in expected.items():
        if header.get(key) != value:
            raise AnalysisRefusedError(
                f"the answers ledger's {key} is {header.get(key)!r}, not {value!r}"
            )
    served = sorted({str(row["served_model"]) for row in rows if "served_model" in row})
    if len(served) > 1:
        raise AnalysisRefusedError(f"answers come from several served models: {served}")
    by_order: dict[tuple[str, str], PairAnswer] = {}
    for row in rows:
        key = (str(row["pair_id"]), str(row["order"]))
        if row["kind"] == "answer":
            by_order[key] = PairAnswer(
                choice=str(row["choice"]),
                p_same=float(row["p_same"]),
                p_different=float(row["p_different"]),
                p_insufficient=float(row["p_insufficient"]),
                confidence=float(row["confidence"]),
            )
        else:
            by_order.pop(key, None)  # a later attempt supersedes an earlier answer
    labelled = [
        record for record in fixture if record.get("label") in ("same", "different")
    ]
    complete = [
        record
        for record in labelled
        if (record["pair_id"], "ab") in by_order
        and (record["pair_id"], "ba") in by_order
    ]
    report: dict[str, Any] = {
        "header": dict(header),
        "served_model": served[0] if served else None,
        "labelled": len(labelled),
        "measured": len(complete),
        "missing": len(labelled) - len(complete),
        "provisional": len(complete) < len(labelled),
    }
    if report["provisional"]:
        return report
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
    report.update(
        {
            "order_swap_disagreement": disagreement,
            "ask_both_orders": both,
            "single_order": single,
            "result": (
                _measure(records=complete, by_order=by_order, both_orders=True)
                if both
                else single
            ),
        }
    )
    return report


def _measure(
    *,
    records: list[dict[str, Any]],
    by_order: Mapping[tuple[str, str], PairAnswer],
    both_orders: bool,
) -> dict[str, Selection]:
    """The three selections on one answer per pair (canonical or combined).

    ``merge_threshold`` is fitted on the main stratum, ``guarded_merge_accept``
    on the guarded one, and ``different_threshold`` on both. Recall counts
    every labelled positive of the pairs fitted.
    """
    scored: dict[str, list[Scored]] = {"main": [], "guarded": []}
    for record in records:
        forward = by_order[(record["pair_id"], "ab")]
        answer = (
            combine_orders(first=forward, second=by_order[(record["pair_id"], "ba")])
            if both_orders
            else forward
        )
        scored[record["stratum"]].append(
            Scored(
                pair_id=str(record["pair_id"]),
                label=str(record["label"]),
                real=record["source"]["kind"] == "store",
                answer=answer,
            )
        )
    return {
        "merge": select_merge_threshold(items=scored["main"]),
        "different": select_different_threshold(
            items=scored["main"] + scored["guarded"]
        ),
        "guarded": select_guarded_merge_accept(items=scored["guarded"]),
    }


def published(selection: Selection) -> str:
    """A threshold as published: full round-trip precision, or ``unset``."""
    return "unset" if selection.threshold is None else repr(selection.threshold)


def markdown(
    *, report: Mapping[str, Any], fixture_sha256: str, answers_sha256: str
) -> str:
    """The ``benchmarks/d166.md`` results section for one calibration run."""
    header = report["header"]
    lines = [
        f"### Calibration run, {date.today().isoformat()}",
        "",
        f"- Question version `{header['question_version']}`, renderer "
        f"`{header['renderer']}`.",
        f"- Route `{header['route']}`, release `{header['release']}` (wire model "
        f"`{header['wire_model']}`); served model: `{report['served_model']}`.",
        f"- Fixture SHA-256 `{fixture_sha256}` (states "
        f"`{header['fixture_states_sha256']}`); answers SHA-256 `{answers_sha256}`.",
        f"- Coverage: {report['measured']} of {report['labelled']} labelled pairs "
        f"have a valid answer in both orders; {report['missing']} do not.",
    ]
    if report["provisional"]:
        lines += [
            "",
            "**Provisional.** Some labelled pairs lack a valid answer in both "
            "orders, so no threshold and no `ask_both_orders` recommendation is "
            "published. Complete the run and analyse again.",
        ]
        return "\n".join(lines) + "\n"
    result = report["result"]
    merge, different, guarded = result["merge"], result["different"], result["guarded"]
    order = (
        "set, measured on both orders combined"
        if report["ask_both_orders"]
        else "unset"
    )
    lines += [
        f"- Order-swap disagreement: {report['order_swap_disagreement']:.2%} "
        f"(tolerance {ORDER_SWAP_TOLERANCE:.0%}); `ask_both_orders`: {order}.",
        "",
        "| Setting | Value | Accepted | Correct | Wilson 95 % lower bound | Recall |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, selection in (
        ("merge_threshold", merge),
        ("different_threshold", different),
        ("guarded_merge_accept", guarded),
    ):
        lines.append(
            f"| `{name}` | `{published(selection)}` | {selection.accepted} "
            f"| {selection.correct} | {selection.lower_bound:.4f} "
            f"| {selection.recall:.2%} |"
        )
    lines.append("")
    if guarded.threshold is None:
        lines.append(
            "`guarded_merge_accept` stays unset: no value had at least "
            f"{GUARDED_MIN_QUALIFYING} qualifying pairs, {GUARDED_MIN_REAL} of them "
            "real, no hard negative and a lower bound of at least 0.97 (§11 item 4)."
        )
    else:
        lines.append(f"Real pairs at `guarded_merge_accept`: {guarded.real}.")
    return "\n".join(lines) + "\n"
