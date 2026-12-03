"""The paid calibration run: the exact identity question, both orders (§11 item 2).

Deliberately simple. TypeSafe's direct route only (its price is applied
locally, so the spend is bounded in advance), a pinned release, and one hard
``max_calls`` limit the run refuses to start without. Calls are made one after
another and every answer is appended to a JSONL file, which the run starts
afresh each time: if it fails partway, run it again from the beginning.

The spend bound is ``max_calls`` × the adapter's at most four HTTP attempts
per call × the price of the largest request (see ``fixture.estimate``).
"""

from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from typing import Any
from typing import Literal

from benchmarks.d166_calibration.fixture import duplicate_pair_ids
from benchmarks.d166_calibration.fixture import misordered_pairs
from benchmarks.d166_calibration.fixture import ORDERS
from benchmarks.d166_calibration.fixture import outdated_rows
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import validate_answer

Route = Literal["typesafe", "openrouter"]

PAID_ROUTE: Route = "typesafe"
"""The only route whose charge is known before the call."""

_RELEASE = re.compile(r"jev-(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


class RunRefusedError(ValueError):
    """The paid run may not start as asked."""


def wire_model(*, release: str, route: Route) -> str:
    """A pinned ``jev-X.Y`` release's wire id on one route (design §7.3).

    Floating aliases such as ``jev-latest`` are refused. This is slice 2's
    ``jev_wire_model_id`` (#743); call that once it is on main.
    """
    if _RELEASE.fullmatch(release) is None:
        raise RunRefusedError(
            f"Jev release {release!r} is not a pinned jev-<major>.<minor> release"
        )
    return f"{release}.0" if route == "typesafe" else f"typesafe/{release}"


def served_by_release(*, served_model: str, release: str) -> bool:
    """Whether a served model id belongs to the pinned ``jev-X.Y`` release.

    The wire ids are ``jev-X.Y.<patch>`` (direct, recorded as
    ``typesafe/jev-X.Y.<patch>``) and ``typesafe/jev-X.Y`` (OpenRouter),
    optionally followed by a dated build such as ``-20261120``.
    """
    pattern = rf"(typesafe/)?{re.escape(release)}(\.\d+)?(-\d{{8}})?"
    return re.fullmatch(pattern, served_model) is not None


def check_run(
    *, records: list[dict[str, Any]], route: Route, release: str, max_calls: int | None
) -> str:
    """Every refusal of a paid run; returns the wire model to ask."""
    if route != PAID_ROUTE:
        raise RunRefusedError(
            "the paid run supports only REMEMBERSTACK_TYPESAFE_ROUTE=typesafe: on "
            f"{route!r} the charge is known only after the call"
        )
    if max_calls is None or max_calls <= 0:
        raise RunRefusedError("the paid run needs a positive --max-calls")
    duplicates = duplicate_pair_ids(records=records)
    if duplicates:
        raise RunRefusedError(f"duplicate pair ids, first {duplicates[0]}")
    misordered = misordered_pairs(records=records)
    if misordered:
        raise RunRefusedError(
            f"{len(misordered)} pair(s), first {misordered[0]}, have a `ba` state "
            "that is not the engine's swap of `ab`"
        )
    outdated = outdated_rows(records=records)
    if outdated:
        raise RunRefusedError(
            f"{len(outdated)} fixture row(s), first {outdated[0]}, were rendered by "
            "another question or renderer version: rebuild the fixture"
        )
    return wire_model(release=release, route=route)


TYPESAFE_BASE_URL = "https://api.typesafe.ai/v1"
"""TypeSafe's official API, the only endpoint the paid run sends states to."""


def check_endpoint(*, base_url: str) -> None:
    """Refuse any System One endpoint but TypeSafe's own.

    ``REMEMBERSTACK_TYPESAFE_BASE_URL`` could otherwise send the key and the
    states to another host while the run still prices calls as TypeSafe does.
    """
    if base_url.rstrip("/") != TYPESAFE_BASE_URL:
        raise RunRefusedError(
            f"the paid run sends states only to {TYPESAFE_BASE_URL}; unset "
            f"REMEMBERSTACK_TYPESAFE_BASE_URL (it is {base_url!r})"
        )


def state_sha256(state: Any) -> str:
    """SHA-256 of a state as sent, so an answer is tied to the exact state asked."""
    return hashlib.sha256(
        json.dumps(state, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def run(
    *,
    records: list[dict[str, Any]],
    client: SystemOnePort,
    route: Route,
    release: str,
    max_calls: int | None,
    answers_path: Path,
) -> dict[str, Any]:
    """Ask every pair in both orders, at most ``max_calls`` calls, from scratch.

    An invalid answer is recorded and the run goes on; any other failure is
    raised after the answers already received are written, together with the
    failed call's receipt when the provider billed it. The report gives the
    actual spend, summed from every call's receipt.
    """
    model = check_run(
        records=records, route=route, release=release, max_calls=max_calls
    )
    limit = max_calls or 0  # positive: checked above
    questions = identity_question()
    calls = 0
    spent = Decimal(0)
    answers_path.parent.mkdir(parents=True, exist_ok=True)
    with answers_path.open("w", encoding="utf-8") as handle:
        for record in records:
            for order in ORDERS:
                if calls >= limit:
                    return _report(calls=calls, spent=spent, stopped="max_calls")
                state = record["states"][order]
                calls += 1
                key = {
                    "pair_id": record["pair_id"],
                    "order": order,
                    "state_sha256": state_sha256(state),
                    "release": release,
                    "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                }
                try:
                    answers, usage = client.evaluate(
                        model=model, state=state, questions=questions
                    )
                    row = _answer(answers=answers)
                except ProviderCallError as error:
                    if error.usage is not None:  # a billed failure: keep its receipt
                        spent += error.usage.cost_usd
                        _write(
                            handle,
                            {
                                **key,
                                "error": str(error),
                                "status_code": error.status_code,
                                **_usage(usage=error.usage),
                            },
                        )
                    if isinstance(error, ProviderInvalidResponseError) and (
                        error.usage is not None
                    ):
                        continue
                    raise
                spent += usage.cost_usd
                _write(handle, {**key, **row, **_usage(usage=usage)})
    return _report(calls=calls, spent=spent, stopped=None)


def _write(handle: Any, row: dict[str, Any]) -> None:
    handle.write(json.dumps(row) + "\n")
    handle.flush()


def _report(*, calls: int, spent: Decimal, stopped: str | None) -> dict[str, Any]:
    """Calls made and the actual spend, summed from the provider's receipts."""
    return {"calls": calls, "spent_usd": str(spent), "stopped": stopped}


def _answer(*, answers: Any) -> dict[str, Any]:
    """The validated answer, or the validation error, as JSON fields."""
    try:
        answer = validate_answer(answers=answers)
    except ProviderInvalidResponseError as error:
        return {"error": str(error)}
    return {
        "choice": answer.choice,
        "p_same": answer.p_same,
        "p_different": answer.p_different,
        "p_insufficient": answer.p_insufficient,
        "confidence": answer.confidence,
    }


def _usage(*, usage: ProviderCallUsage) -> dict[str, Any]:
    return {
        "served_model": usage.model_name,
        "tokens_in": usage.tokens_in,
        "tokens_out": usage.tokens_out,
        "cost_usd": str(usage.cost_usd),
    }
