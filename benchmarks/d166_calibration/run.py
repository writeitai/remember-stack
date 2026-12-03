"""The paid calibration run: the exact identity question, both orders (§11 item 2).

Refuses to start without an authorized budget and stops before a call whose
estimated cost would exceed it. Answers are appended to a JSONL file, one line
per pair and order, so a stopped run resumes where it left off. A failed call
that is not an invalid answer (an outage, a refused key, a rejected request)
stops the run after the answers already received are written.
"""

from decimal import Decimal
import json
from pathlib import Path
from typing import Any
from typing import Literal

from benchmarks.d166_calibration.fixture import estimated_tokens
from benchmarks.d166_calibration.fixture import ORDERS
from benchmarks.d166_calibration.fixture import read_jsonl
from benchmarks.d166_calibration.fixture import TYPESAFE_USD_PER_INPUT_TOKEN
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import validate_answer


class BudgetNotAuthorizedError(ValueError):
    """The paid run was started without a positive authorized budget."""


def wire_model(*, release: str, route: Literal["typesafe", "openrouter"]) -> str:
    """A pinned ``jev-X.Y`` release's wire id on one route (design §7.3).

    The same mapping as slice 2's ``jev_wire_model_id``; use that function
    once it is on main.
    """
    return f"{release}.0" if route == "typesafe" else f"typesafe/{release}"


def run(
    *,
    records: list[dict[str, Any]],
    client: SystemOnePort,
    release: str,
    model: str,
    authorized_budget_usd: Decimal | None,
    answers_path: Path,
) -> dict[str, Any]:
    """Ask every pair in both orders until done, out of budget or failing."""
    if authorized_budget_usd is None or authorized_budget_usd <= 0:
        raise BudgetNotAuthorizedError(
            "the paid run needs --authorized-budget-usd from the owner"
        )
    previous = read_jsonl(path=answers_path) if answers_path.exists() else []
    done = {(row["pair_id"], row["order"]) for row in previous}
    spent = sum((Decimal(str(row["cost_usd"])) for row in previous), Decimal(0))
    questions = identity_question()
    calls = 0
    stopped: str | None = None
    answers_path.parent.mkdir(parents=True, exist_ok=True)
    with answers_path.open("a", encoding="utf-8") as handle:
        for record in records:
            for order in ORDERS:
                if (record["pair_id"], order) in done:
                    continue
                state = record["states"][order]
                projected = estimated_tokens(state=state) * TYPESAFE_USD_PER_INPUT_TOKEN
                if spent + projected > authorized_budget_usd:
                    stopped = "budget"
                    break
                row: dict[str, Any] = {
                    "pair_id": record["pair_id"],
                    "order": order,
                    "release": release,
                    "model": model,
                    "question_version": IDENTITY_PAIR_QUESTION_VERSION,
                }
                try:
                    answers, usage = client.evaluate(
                        model=model, state=state, questions=questions
                    )
                    row.update(_answer(answers=answers))
                except ProviderInvalidResponseError as error:
                    if error.usage is None:
                        raise
                    usage = error.usage
                    row["error"] = str(error)
                calls += 1
                spent += usage.cost_usd
                row.update(_usage(usage=usage))
                handle.write(json.dumps(row, sort_keys=True) + "\n")
                handle.flush()
            if stopped:
                break
    return {
        "calls": calls,
        "spent_usd": f"{spent:.6f}",
        "authorized_budget_usd": f"{authorized_budget_usd:.6f}",
        "stopped": stopped,
        "answers": str(answers_path),
    }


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
