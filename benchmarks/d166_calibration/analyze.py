"""Threshold selection from labels and Jev answers (D166 design §11 items 3, 4, 6).

No provider call. Every ``different`` label in the fixture is a hard negative:
each real pair was nominated by spelling or profile vector, and each synthetic
``different`` pair was built as a hard negative. "No hard-negative merge"
therefore means no ``different``-labelled pair among the merges.

A threshold ``t`` accepts a pair when Jev chose the option with probability
``≥ t``, as the engine's ``verdict_outcome`` does. Each distinct set of
accepted pairs is evaluated at the lowest cutoff that yields it: the next
float above the highest observed score it leaves out, or, for the set of
every pair, the lowest observed score. That cutoff is the value published, at
full round-trip precision, so applying it reproduces exactly the decisions
analysed. A guarded pair merges only when it is merge-worthy first, so
``guarded_merge_accept`` is fitted and reported on its effective cutoff,
``max(merge_threshold, guarded_merge_accept)``.

Nothing is published unless the measurement is complete: every fixture pair
labelled (none pending), each stratum's labelled minimums met, and every
labelled pair answered validly in both orders, and each stratum holding its
minimum of labelled (non-ambiguous) pairs, in total and per label. Otherwise
the result is provisional and lists why.
"""

from collections import Counter
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
import math
from typing import Any

from benchmarks.d166_calibration.fixture import duplicate_pair_ids
from benchmarks.d166_calibration.fixture import misordered_pairs
from benchmarks.d166_calibration.fixture import outdated_rows
from benchmarks.d166_calibration.run import answer_route
from benchmarks.d166_calibration.run import route_title
from benchmarks.d166_calibration.run import RunRefusedError
from benchmarks.d166_calibration.run import state_sha256
from benchmarks.d166_calibration.run import wire_model
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.ports.systemone import jev_served_as_requested
from rememberstack.spine.identity_convergence import combine_orders
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import PairAnswer
from rememberstack.spine.identity_convergence import validate_answer
from rememberstack.spine.identity_convergence import verdict_outcome

Z_95 = 1.959963984540054
"""Two-sided 95 % normal quantile used by the Wilson score interval."""

MERGE_PRECISION_FLOOR = 0.97
DIFFERENT_PRECISION_FLOOR = 0.95
ORDER_SWAP_TOLERANCE = 0.02
GUARDED_MIN_QUALIFYING = 125
GUARDED_MIN_REAL = 50
LABELLED_MINIMUMS: dict[str, tuple[int, int, int]] = {
    "main": (300, 150, 100),
    "guarded": (200, 130, 60),
}
"""Per stratum, the labelled pairs §11 requires: in total, ``same``, ``different``."""


SHIPPED_SETTINGS = IdentityConvergenceSettings.model_construct()
"""The engine's shipped defaults, never the environment: a fallback (an unset
threshold) must not depend on the deployment running the analysis."""


class AnalysisRefusedError(ValueError):
    """The answers cannot be analysed against this fixture."""


@dataclass(frozen=True)
class Scored:
    """One labelled pair with the answer it is measured on."""

    pair_id: str
    label: str
    real: bool
    answer: PairAnswer
    guarded: bool = False
    kind: str = "store"


@dataclass(frozen=True)
class Selection:
    """A threshold, or ``None``, with the evidence at that threshold."""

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
    This is §11's criterion as written; the real splits (genuine ``same``
    pairs with real titles) make a source-format shortcut such as "a real
    title means `different`" fail it without a separate gate.
    """
    return _select(
        items=items,
        option="different",
        positives=positives,
        accepts=lambda selection: selection.lower_bound >= DIFFERENT_PRECISION_FLOOR,
    )


def select_guarded_merge_accept(
    *, items: list[Scored], merge_threshold: float, positives: int | None = None
) -> Selection:
    """The smallest ``guarded_merge_accept`` meeting §11 item 4, else unset.

    A guarded pair merges only when it is merge-worthy and clears the guard,
    so at value ``v`` the pairs accepted are those where Jev chose ``same``
    with ``p_same ≥ max(merge_threshold, v)``. They must number at least 125,
    at least 50 of them real pairs from the stores, none labelled
    ``different``, with a Wilson lower bound on ``same`` precision of at least
    0.97.
    """
    return _select(
        items=items,
        option="same",
        positives=positives,
        floor=merge_threshold,
        accepts=lambda selection: (
            selection.accepted >= GUARDED_MIN_QUALIFYING
            and selection.real >= GUARDED_MIN_REAL
            and selection.correct == selection.accepted
            and selection.lower_bound >= MERGE_PRECISION_FLOOR
        ),
    )


def evaluate_at(
    *,
    items: list[Scored],
    option: str,
    threshold: float | None,
    floor: float | None = None,
) -> Selection:
    """The decisions one threshold makes on ``items`` (``None`` accepts nothing).

    ``floor`` is a threshold the pair must also clear (``merge_threshold`` for
    a guarded pair).
    """
    positives = sum(item.label == option for item in items)
    cutoff = None if threshold is None else max(threshold, floor or threshold)
    chosen = (
        []
        if cutoff is None
        else [
            item
            for item in items
            if item.answer.choice == option and _p(item.answer, option) >= cutoff
        ]
    )
    correct = sum(item.label == option for item in chosen)
    return Selection(
        threshold=threshold,
        accepted=len(chosen),
        correct=correct,
        lower_bound=wilson_lower_bound(successes=correct, n=len(chosen)),
        recall=correct / positives if positives else 0.0,
        real=sum(item.real for item in chosen),
    )


def _select(
    *,
    items: list[Scored],
    option: str,
    positives: int | None,
    accepts: Callable[[Selection], bool],
    floor: float | None = None,
) -> Selection:
    """Scan the acceptance sets from largest to smallest; return the first accepted.

    Each set is evaluated at its lowest cutoff: the lowest observed score for
    the largest set (``floor`` itself when the pair must also clear it), then
    the next float above each observed score at or above that start.
    """
    if positives is None:
        positives = sum(item.label == option for item in items)
    scores = sorted(
        {_p(item.answer, option) for item in items if item.answer.choice == option}
    )
    if not scores:
        return Selection(
            threshold=None, accepted=0, correct=0, lower_bound=0.0, recall=0.0
        )
    start = scores[0] if floor is None else floor
    cutoffs = [start] + [
        math.nextafter(score, math.inf) for score in scores if score >= start
    ]
    for cutoff in cutoffs:
        found = evaluate_at(items=items, option=option, threshold=cutoff, floor=floor)
        selection = Selection(
            threshold=cutoff,
            accepted=found.accepted,
            correct=found.correct,
            lower_bound=found.lower_bound,
            recall=found.correct / positives if positives else 0.0,
            real=found.real,
        )
        if accepts(selection):
            return selection
    return Selection(threshold=None, accepted=0, correct=0, lower_bound=0.0, recall=0.0)


def _p(answer: PairAnswer, option: str) -> float:
    return answer.p_same if option == "same" else answer.p_different


def swap_outcome(
    *,
    answer: PairAnswer,
    guarded: bool,
    settings: IdentityConvergenceSettings,
    guarded_accept: float | None,
) -> str:
    """The outcome one order leads to, with the guard for a guarded pair.

    A guarded pair that is merge-worthy merges (``guard_merged``) only at or
    above a fitted ``guarded_merge_accept``, and is otherwise refused
    (``guard_refused``); with none fitted, ``merge_threshold`` alone decides.
    """
    outcome = verdict_outcome(
        choice=answer.choice,
        p_same=answer.p_same,
        p_different=answer.p_different,
        settings=settings,
        same_name=False,
    )
    if guarded and outcome == "merge_worthy" and guarded_accept is not None:
        return "guard_merged" if answer.p_same >= guarded_accept else "guard_refused"
    return outcome


def order_swap_disagreement(
    *,
    pairs: Sequence[tuple[PairAnswer, PairAnswer, bool]],
    settings: IdentityConvergenceSettings,
    guarded_accept: float | None = None,
) -> float:
    """Share of pairs whose outcome changes when A and B are swapped (§11 item 6).

    Each pair is ``(forward, reverse, guarded)``.
    """
    if not pairs:
        return 0.0
    changed = sum(
        swap_outcome(
            answer=forward,
            guarded=guarded,
            settings=settings,
            guarded_accept=guarded_accept,
        )
        != swap_outcome(
            answer=reverse,
            guarded=guarded,
            settings=settings,
            guarded_accept=guarded_accept,
        )
        for forward, reverse, guarded in pairs
    )
    return changed / len(pairs)


def analyze(
    *, fixture: list[dict[str, Any]], rows: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Apply design §11 to a labelled fixture and the run's answers.

    Refuses a fixture row rendered by another question or renderer version,
    an answer to a state other than the fixture's, and answers from another
    question version, several releases or several served models.
    """
    duplicates = duplicate_pair_ids(records=fixture)
    if duplicates:
        raise AnalysisRefusedError(f"duplicate pair ids, first {duplicates[0]}")
    answered = Counter((str(row["pair_id"]), str(row["order"])) for row in rows)
    repeated = sorted(key for key, count in answered.items() if count > 1)
    if repeated:
        raise AnalysisRefusedError(f"{repeated[0]} was answered more than once")
    misordered = misordered_pairs(records=fixture)
    if misordered:
        raise AnalysisRefusedError(
            f"{len(misordered)} pair(s), first {misordered[0]}, have a `ba` state "
            "that is not the engine's swap of `ab`"
        )
    outdated = outdated_rows(records=fixture)
    if outdated:
        raise AnalysisRefusedError(
            f"{len(outdated)} fixture row(s), first {outdated[0]}, were rendered by "
            "another question or renderer version"
        )
    states = {
        (str(record["pair_id"]), order): state_sha256(record["states"][order])
        for record in fixture
        for order in ("ab", "ba")
    }
    for row in rows:
        key = (str(row["pair_id"]), str(row["order"]))
        if states.get(key) != row["state_sha256"]:
            raise AnalysisRefusedError(f"{key} was answered on another state")
        if row["question_version"] != IDENTITY_PAIR_QUESTION_VERSION:
            raise AnalysisRefusedError(
                f"{key} was asked with question {row['question_version']!r}"
            )
    try:
        route = answer_route(rows)
    except RunRefusedError as error:
        raise AnalysisRefusedError(str(error)) from error
    for field in ("release", "served_model"):
        found = sorted({str(row[field]) for row in rows})
        if len(found) > 1:
            raise AnalysisRefusedError(f"answers come from several {field}s: {found}")
    if route is not None:
        try:
            requested = wire_model(release=str(rows[0]["release"]), route=route)
        except RunRefusedError as error:
            raise AnalysisRefusedError(str(error)) from error
        for row in rows:
            if row.get("requested_model") != requested:
                raise AnalysisRefusedError(
                    f"{row['pair_id']} did not ask {requested!r} on the {route} route"
                )
            if not jev_served_as_requested(
                served_model=str(row["served_model"]), wire_model=requested
            ):
                raise AnalysisRefusedError(
                    f"{row['served_model']!r} did not serve the pinned release "
                    f"{row['release']!r} as requested by {requested!r}"
                )
    else:
        requested = None
    by_order: dict[tuple[str, str], PairAnswer] = {}
    for row in rows:
        answer = _saved_answer(row=row)
        if answer is not None:
            by_order[(str(row["pair_id"]), str(row["order"]))] = answer
    labelled = [
        record for record in fixture if record.get("label") in ("same", "different")
    ]
    complete = [
        record
        for record in labelled
        if (record["pair_id"], "ab") in by_order
        and (record["pair_id"], "ba") in by_order
    ]
    reasons = _incomplete(fixture=fixture, labelled=labelled, complete=complete)
    report: dict[str, Any] = {
        "release": rows[0]["release"] if rows else None,
        "route": route,
        "rows": len(rows),
        "served_model": rows[0]["served_model"] if rows else None,
        # the adapter records the requested id when a response names no
        # model, so these rows cannot prove which model served them
        "served_as_requested": sum(
            str(row["served_model"])
            == (f"typesafe/{requested}" if route == "typesafe" else requested)
            for row in rows
        ),
        "labelled": len(labelled),
        "measured": len(complete),
        "missing": len(labelled) - len(complete),
        "excluded": sum(record.get("label") == "excluded" for record in fixture),
        "provisional": bool(reasons),
        "reasons": reasons,
    }
    if reasons:
        return report
    defaults = SHIPPED_SETTINGS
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
            (
                by_order[(record["pair_id"], "ab")],
                by_order[(record["pair_id"], "ba")],
                record["stratum"] == "guarded",
            )
            for record in complete
        ],
        settings=thresholds,
        guarded_accept=single["guarded"].threshold,
    )
    both = disagreement > ORDER_SWAP_TOLERANCE
    result = (
        _measure(records=complete, by_order=by_order, both_orders=True)
        if both
        else single
    )
    report.update(
        {
            "order_swap_disagreement": disagreement,
            "ask_both_orders": both,
            "single_order": single,
            "result": result,
            "by_source": _by_source(
                records=complete, by_order=by_order, both_orders=both, result=result
            ),
            "fallback": _fallbacks(
                records=complete, by_order=by_order, both_orders=both, result=result
            ),
        }
    )
    return report


def _saved_answer(*, row: Mapping[str, Any]) -> PairAnswer | None:
    """A saved answer re-validated by the engine's own ``validate_answer``.

    A row without an answer, or with one the engine would reject (an unknown
    choice, a probability outside [0, 1], probabilities not summing to 1),
    counts as a missing order.
    """
    if "choice" not in row:
        return None
    try:
        return validate_answer(
            answers={
                "identity": {
                    "choice": row["choice"],
                    "confidence": row.get("confidence"),
                    "probabilities": {
                        "same": row.get("p_same"),
                        "different": row.get("p_different"),
                        "insufficient": row.get("p_insufficient"),
                    },
                }
            }
        )
    except ProviderInvalidResponseError:
        return None


def _incomplete(
    *,
    fixture: list[dict[str, Any]],
    labelled: list[dict[str, Any]],
    complete: list[dict[str, Any]],
) -> list[str]:
    """Why nothing may be published yet; empty when the measurement is complete."""
    reasons = []
    pending = sum(record.get("label") is None for record in fixture)
    if pending:
        reasons.append(f"{pending} pair(s) are unlabelled or await adjudication")
    for stratum, (total, minimum_same, minimum_different) in LABELLED_MINIMUMS.items():
        same = sum(r["stratum"] == stratum and r["label"] == "same" for r in labelled)
        different = sum(
            r["stratum"] == stratum and r["label"] == "different" for r in labelled
        )
        if (
            same + different < total
            or same < minimum_same
            or different < minimum_different
        ):
            reasons.append(
                f"the {stratum} stratum has {same + different} labelled pairs, "
                f"{same} `same` and {different} `different`; it needs {total}, "
                f"{minimum_same} and {minimum_different}"
            )
    if len(complete) < len(labelled):
        reasons.append(
            f"{len(labelled) - len(complete)} labelled pair(s) lack a valid answer "
            "in both orders"
        )
    return reasons


def _scored(
    *,
    records: list[dict[str, Any]],
    by_order: Mapping[tuple[str, str], PairAnswer],
    both_orders: bool,
) -> list[Scored]:
    """One answer per pair: the canonical order, or both orders combined."""
    found = []
    for record in records:
        forward = by_order[(record["pair_id"], "ab")]
        answer = (
            combine_orders(first=forward, second=by_order[(record["pair_id"], "ba")])
            if both_orders
            else forward
        )
        found.append(
            Scored(
                pair_id=str(record["pair_id"]),
                label=str(record["label"]),
                real=record["source"]["kind"] == "store",
                kind=str(record["source"]["kind"]),
                answer=answer,
                guarded=record["stratum"] == "guarded",
            )
        )
    return found


def _measure(
    *,
    records: list[dict[str, Any]],
    by_order: Mapping[tuple[str, str], PairAnswer],
    both_orders: bool,
) -> dict[str, Selection]:
    """The three selections (``merge_threshold`` on the main stratum,
    ``guarded_merge_accept`` on the guarded one, ``different_threshold`` on both).
    """
    scored = _scored(records=records, by_order=by_order, both_orders=both_orders)
    main = [item for item in scored if not item.guarded]
    guarded = [item for item in scored if item.guarded]
    merge = select_merge_threshold(items=main)
    return {
        "merge": merge,
        "different": select_different_threshold(items=scored),
        "guarded": select_guarded_merge_accept(
            items=guarded, merge_threshold=_merge_cutoff(merge)
        ),
    }


def _merge_cutoff(merge: Selection) -> float:
    """The merge threshold a guarded pair must clear first: fitted, else default."""
    if merge.threshold is not None:
        return merge.threshold
    return SHIPPED_SETTINGS.merge_threshold


_SOURCES: tuple[tuple[str, str], ...] = (
    ("real", "store"),
    ("real split", "real_split"),
    ("synthetic", "synthetic"),
)
"""How the result breaks down: nominated store pairs, real splits, synthetics."""

_SETTINGS: tuple[tuple[str, str, str], ...] = (
    ("merge", "merge_threshold", "same"),
    ("different", "different_threshold", "different"),
    ("guarded", "guarded_merge_accept", "same"),
)


def _by_source(
    *,
    records: list[dict[str, Any]],
    by_order: Mapping[tuple[str, str], PairAnswer],
    both_orders: bool,
    result: Mapping[str, Selection],
) -> dict[str, dict[str, Selection]]:
    """Each published threshold's decisions on real and on synthetic pairs."""
    scored = _scored(records=records, by_order=by_order, both_orders=both_orders)
    pools = {
        "merge": [item for item in scored if not item.guarded],
        "different": scored,
        "guarded": [item for item in scored if item.guarded],
    }
    return {
        name: {
            source: evaluate_at(
                items=[item for item in pools[name] if item.kind == kind],
                option=option,
                threshold=result[name].threshold,
                floor=_merge_cutoff(result["merge"]) if name == "guarded" else None,
            )
            for source, kind in _SOURCES
        }
        for name, _, option in _SETTINGS
    }


_SHIPPED_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("merge", "merge_threshold"),
    ("different", "different_threshold"),
)
"""The calibrated settings with a shipped default an unset value falls back to
(``guarded_merge_accept`` has none: unset, every guard refusal holds)."""


def _fallbacks(
    *,
    records: list[dict[str, Any]],
    by_order: Mapping[tuple[str, str], PairAnswer],
    both_orders: bool,
    result: Mapping[str, Selection],
) -> dict[str, Selection]:
    """For each unset setting, what its shipped default measurably does."""
    scored = _scored(records=records, by_order=by_order, both_orders=both_orders)
    pools = {
        "merge": [item for item in scored if not item.guarded],
        "different": scored,
    }
    return {
        name: evaluate_at(
            items=pools[name],
            option="same" if name == "merge" else "different",
            threshold=float(getattr(SHIPPED_SETTINGS, setting)),
        )
        for name, setting in _SHIPPED_DEFAULTS
        if result[name].threshold is None
    }


def published(selection: Selection) -> str:
    """A threshold as published: full round-trip precision, or ``unset``."""
    return "unset" if selection.threshold is None else repr(selection.threshold)


def markdown(
    *, report: Mapping[str, Any], fixture_sha256: str, answers_sha256: str
) -> str:
    """The ``benchmarks/d166.md`` results section for one calibration run."""
    lines = [
        f"### Calibration run, {date.today().isoformat()}",
        "",
        f"- Question version `{IDENTITY_PAIR_QUESTION_VERSION}`, renderer "
        f"`{IDENTITY_STATE_RENDERER_VERSION}`.",
        f"- {route_title(report['route'])}, release `{report['release']}`; served model: "
        f"`{report['served_model']}`.",
        f"- Fixture SHA-256 `{fixture_sha256}`; answers SHA-256 `{answers_sha256}`.",
        f"- Rows whose served model equals the requested wire id (possibly the "
        f"adapter's fallback when a response names no model): "
        f"{report['served_as_requested']} of {report['rows']}.",
        f"- Coverage: {report['measured']} of {report['labelled']} labelled pairs "
        f"have a valid answer in both orders; {report['missing']} do not. "
        f"{report['excluded']} real pair(s) are excluded because the cross-family "
        "labeller disagreed with the Claude consensus.",
    ]
    if report["provisional"]:
        lines += [
            "",
            "**Provisional.** No threshold and no `ask_both_orders` recommendation "
            "is published:",
            "",
            *(f"- {reason}" for reason in report["reasons"]),
        ]
        return "\n".join(lines) + "\n"
    result, by_source = report["result"], report["by_source"]
    order = (
        "set, measured on both orders combined"
        if report["ask_both_orders"]
        else "unset"
    )
    lines += [
        f"- Order-swap disagreement: {report['order_swap_disagreement']:.2%} "
        f"(tolerance {ORDER_SWAP_TOLERANCE:.0%}); `ask_both_orders`: {order}.",
        "",
        "| Setting | Value | Pairs | Accepted | Correct "
        "| Wilson 95 % lower bound | Recall |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: |",
    ]
    for name, setting, _ in _SETTINGS:
        for pairs, selection in (
            ("all", result[name]),
            *((source, by_source[name][source]) for source, _ in _SOURCES),
        ):
            metrics = (
                "| n/a | n/a | n/a | n/a |"
                if result[name].threshold is None
                else f"| {selection.accepted} | {selection.correct} "
                f"| {selection.lower_bound:.4f} | {selection.recall:.2%} |"
            )
            lines.append(
                f"| `{setting}` | `{published(result[name])}` | {pairs} {metrics}"
            )
    lines.append("")
    if report["fallback"]:
        lines += [
            "Unset settings fall back to the shipped default, measured here:",
            "",
            "| Setting | Shipped default | Accepted | Correct "
            "| Wilson 95 % lower bound | Recall |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for name, setting in _SHIPPED_DEFAULTS:
            found = report["fallback"].get(name)
            if found is not None:
                lines.append(
                    f"| `{setting}` | `{found.threshold!r}` | {found.accepted} "
                    f"| {found.correct} | {found.lower_bound:.4f} "
                    f"| {found.recall:.2%} |"
                )
        lines.append("")
    if result["different"].threshold is None:
        lines.append(
            "`different_threshold` stays unset (the default applies): no value "
            "reached a Wilson lower bound of at least 0.95 on `different` "
            "precision."
        )
    guarded = result["guarded"]
    if guarded.threshold is None:
        lines.append(
            "`guarded_merge_accept` stays unset: no value had at least "
            f"{GUARDED_MIN_QUALIFYING} qualifying pairs, {GUARDED_MIN_REAL} of them "
            "real, no hard negative and a lower bound of at least 0.97 (§11 item 4)."
        )
    else:
        lines.append(f"Real pairs at `guarded_merge_accept`: {guarded.real}.")
    return "\n".join(lines) + "\n"
