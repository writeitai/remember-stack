"""The paid calibration run: the exact identity question, both orders (§11 item 2).

Only TypeSafe's direct route is supported, because only there is a call's
charge known before it is made: TypeSafe prices input tokens locally
(``adapters/typesafe.py``), and output is free. OpenRouter bills from its own
response, so a budget could only be checked after the money is spent.

The answers file is a ledger. Its first line is a header that binds it to the
fixture's states, the question and renderer versions, the route and the
pinned release; a resume or an analysis with anything else is refused, and
so is a fixture row rendered by another question or renderer version.

One runner at a time: the run holds an exclusive lock on ``<ledger>.lock``
from before it reads the ledger until it ends, and a second runner is refused
at once. The client is built without internal retries, so one ledger attempt
is exactly one HTTP request.

Before each call the run reserves an upper bound of its charge and writes a
``pending`` row; it never starts a call whose reservation would exceed the
remaining budget, nor more than ``max_calls`` calls in the ledger's life. The
bound: a token is at least one byte, so the billable input tokens are at most
the UTF-8 bytes of the request body plus ``RESERVED_OVERHEAD_TOKENS`` for any
tokens the provider adds; TypeSafe's direct route charges input only. A
charge above its reservation still stops the run. After the call it writes
exactly one resolving row:

- ``answer``: a valid answer, with the served model and charge;
- ``invalid``: Jev answered, but not validly (the charge is recorded);
- ``provider_error``: the call failed and the provider reported its charge;
  the run stops;
- ``unresolved``: the call failed and its charge is unknown; the run stops
  (and re-raises an error that is not a classified provider failure).

A ``pending`` row with no resolving row (a crash mid-call) or an
``unresolved`` row blocks every resume until someone reconciles it with the
provider's billing and removes or replaces it by hand. A resume skips only
orders that already have a valid answer: an ``invalid`` or ``provider_error``
order is asked again, and its earlier charges and attempts stay in the ledger,
counted against the budget and ``max_calls``.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import fcntl
import json
from pathlib import Path
import re
from typing import Any
from typing import Literal

from benchmarks.d166_calibration.fixture import ORDERS
from benchmarks.d166_calibration.fixture import outdated_rows
from benchmarks.d166_calibration.fixture import request_bytes
from benchmarks.d166_calibration.fixture import RESERVED_OVERHEAD_TOKENS
from benchmarks.d166_calibration.fixture import states_digest
from benchmarks.d166_calibration.fixture import TYPESAFE_USD_PER_INPUT_TOKEN
from rememberstack.model import ProviderCallError
from rememberstack.model import ProviderCallUsage
from rememberstack.model import ProviderInvalidResponseError
from rememberstack.ports.systemone import SystemOnePort
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import identity_question
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
from rememberstack.spine.identity_convergence import validate_answer

Route = Literal["typesafe", "openrouter"]

PAID_ROUTE: Route = "typesafe"
"""The only route whose charge is known before the call."""

TYPESAFE_USD_PER_OUTPUT_TOKEN = Decimal(0)
"""TypeSafe's direct route charges input tokens only, so output reserves nothing."""

RESOLVED = ("answer", "invalid", "provider_error")

_RELEASE = re.compile(r"jev-(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


class RunRefusedError(ValueError):
    """The paid run may not start or resume as asked."""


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


def ledger_header(
    *, records: list[dict[str, Any]], route: Route, release: str
) -> dict[str, Any]:
    """The identity every row of one answers ledger is measured under."""
    return {
        "kind": "header",
        "fixture_states_sha256": states_digest(records=records),
        "question_version": IDENTITY_PAIR_QUESTION_VERSION,
        "renderer": IDENTITY_STATE_RENDERER_VERSION,
        "route": route,
        "release": release,
        "wire_model": wire_model(release=release, route=route),
    }


def read_ledger(*, path: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The header and the rows of an answers ledger (``None, []`` if absent)."""
    if not path.exists():
        return None, []
    lines = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not lines or lines[0].get("kind") != "header":
        raise RunRefusedError(f"{path} does not start with a ledger header")
    return lines[0], lines[1:]


def unresolved_attempts(*, rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Calls whose last row is ``pending`` or ``unresolved``: charge unknown."""
    last: dict[tuple[str, str], str] = {}
    for row in rows:
        last[(row["pair_id"], row["order"])] = row["kind"]
    return [key for key, kind in last.items() if kind not in RESOLVED]


def check_run(
    *,
    records: list[dict[str, Any]],
    route: Route,
    release: str,
    authorized_budget_usd: Decimal | None,
    max_calls: int | None,
    answers_path: Path,
) -> "Approved":
    """Every refusal of a paid run; returns what the run may proceed with."""
    if route != PAID_ROUTE:
        raise RunRefusedError(
            "the paid run supports only REMEMBERSTACK_TYPESAFE_ROUTE=typesafe: on "
            f"{route!r} the charge is known only after the call"
        )
    if authorized_budget_usd is None or not authorized_budget_usd.is_finite():
        raise RunRefusedError("the paid run needs a finite --authorized-budget-usd")
    if authorized_budget_usd <= 0:
        raise RunRefusedError("--authorized-budget-usd must be positive")
    if max_calls is None or max_calls <= 0:
        raise RunRefusedError("the paid run needs a positive --max-calls")
    outdated = outdated_rows(records=records)
    if outdated:
        raise RunRefusedError(
            f"{len(outdated)} fixture row(s), first {outdated[0]}, were rendered by "
            "another question or renderer version: rebuild the fixture"
        )
    header = ledger_header(records=records, route=route, release=release)
    previous, rows = read_ledger(path=answers_path)
    if previous is not None and previous != header:
        raise RunRefusedError(
            f"{answers_path} was written for another fixture, question, renderer, "
            "route or release"
        )
    blocked = unresolved_attempts(rows=rows)
    if blocked:
        raise RunRefusedError(
            f"{len(blocked)} call(s) have an unknown charge, first {blocked[0]}: "
            "reconcile them with the provider's billing and remove or replace "
            "their rows by hand before resuming"
        )
    return Approved(
        header=header,
        previous=previous,
        rows=rows,
        budget=authorized_budget_usd,
        max_calls=max_calls,
    )


@dataclass(frozen=True)
class Approved:
    """A paid run that passed every refusal: its header, ledger and limits."""

    header: dict[str, Any]
    previous: dict[str, Any] | None
    rows: list[dict[str, Any]]
    budget: Decimal
    max_calls: int


def run(
    *,
    records: list[dict[str, Any]],
    client: SystemOnePort,
    route: Route,
    release: str,
    authorized_budget_usd: Decimal | None,
    max_calls: int | None,
    answers_path: Path,
) -> dict[str, Any]:
    """Ask every pair in both orders until done, out of budget or failing."""
    with _exclusive_lock(path=answers_path.with_name(answers_path.name + ".lock")):
        return _run_locked(
            records=records,
            client=client,
            route=route,
            release=release,
            authorized_budget_usd=authorized_budget_usd,
            max_calls=max_calls,
            answers_path=answers_path,
        )


@contextmanager
def _exclusive_lock(*, path: Path) -> Iterator[None]:
    """Hold an exclusive ``flock`` on ``path``; refuse at once if another holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RunRefusedError(
                f"another calibration run holds {path}; only one may run at a time"
            ) from error
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _run_locked(
    *,
    records: list[dict[str, Any]],
    client: SystemOnePort,
    route: Route,
    release: str,
    authorized_budget_usd: Decimal | None,
    max_calls: int | None,
    answers_path: Path,
) -> dict[str, Any]:
    approved = check_run(
        records=records,
        route=route,
        release=release,
        authorized_budget_usd=authorized_budget_usd,
        max_calls=max_calls,
        answers_path=answers_path,
    )
    header, rows, budget = approved.header, approved.rows, approved.budget
    done = {(row["pair_id"], row["order"]) for row in rows if row["kind"] == "answer"}
    spent = sum(
        (Decimal(row["cost_usd"]) for row in rows if row["kind"] in RESOLVED),
        Decimal(0),
    )
    attempts = sum(row["kind"] == "pending" for row in rows)
    model = header["wire_model"]
    questions = identity_question()
    calls = 0
    stopped: str | None = None
    answers_path.parent.mkdir(parents=True, exist_ok=True)
    with answers_path.open("a", encoding="utf-8") as handle:

        def write(row: dict[str, Any]) -> None:
            handle.write(json.dumps(row) + "\n")
            handle.flush()

        if approved.previous is None:
            write(header)
        for record in records:
            for order in ORDERS:
                if (record["pair_id"], order) in done:
                    continue
                state = record["states"][order]
                reserved = reservation(model=model, state=state)
                if attempts >= approved.max_calls:
                    stopped = "max_calls"
                elif spent + reserved > budget:
                    stopped = "budget"
                if stopped:
                    break
                key = {"pair_id": record["pair_id"], "order": order}
                write({"kind": "pending", **key, "reserved_usd": str(reserved)})
                attempts += 1
                calls += 1
                try:
                    row, usage, stop = _call(
                        client=client, model=model, state=state, questions=questions
                    )
                except Exception as error:
                    # not a classified provider failure: the charge is unknown,
                    # so the attempt blocks resumes, and the error surfaces
                    write(
                        {
                            "kind": "unresolved",
                            **key,
                            "error_code": type(error).__name__,
                            "error": str(error),
                        }
                    )
                    raise
                if usage is not None:
                    spent += usage.cost_usd
                    row.update(_usage(usage=usage))
                    if usage.cost_usd > reserved:
                        stop = stop or "reservation_exceeded"
                write({**row, **key})
                stopped = stop
                if stopped:
                    break
            if stopped:
                break
    return {
        "calls": calls,
        "spent_usd": f"{spent:.6f}",
        "authorized_budget_usd": f"{budget:.6f}",
        "max_calls": approved.max_calls,
        "stopped": stopped,
        "answers": str(answers_path),
    }


def reservation(*, model: str, state: Any) -> Decimal:
    """Upper bound of one call's charge on TypeSafe's direct route."""
    tokens = len(request_bytes(model=model, state=state)) + RESERVED_OVERHEAD_TOKENS
    return tokens * TYPESAFE_USD_PER_INPUT_TOKEN + TYPESAFE_USD_PER_OUTPUT_TOKEN


def _call(
    *, client: SystemOnePort, model: str, state: Any, questions: Any
) -> tuple[dict[str, Any], ProviderCallUsage | None, str | None]:
    """One call: its resolving row, its usage if known, and a stop reason."""
    try:
        answers, usage = client.evaluate(model=model, state=state, questions=questions)
    except ProviderInvalidResponseError as error:
        if error.usage is None:
            return {"kind": "unresolved", "error": str(error)}, None, "unresolved"
        return {"kind": "invalid", "error": str(error)}, error.usage, None
    except ProviderCallError as error:
        code = (
            f"http_{error.status_code}" if error.status_code else type(error).__name__
        )
        if error.usage is None:
            row = {"kind": "unresolved", "error_code": code, "error": str(error)}
            return row, None, "unresolved"
        row = {"kind": "provider_error", "error_code": code, "error": str(error)}
        return row, error.usage, "provider_error"
    try:
        answer = validate_answer(answers=answers)
    except ProviderInvalidResponseError as error:
        return {"kind": "invalid", "error": str(error)}, usage, None
    row = {
        "kind": "answer",
        "choice": answer.choice,
        "p_same": answer.p_same,
        "p_different": answer.p_different,
        "p_insufficient": answer.p_insufficient,
        "confidence": answer.confidence,
    }
    return row, usage, None


def _usage(*, usage: ProviderCallUsage) -> dict[str, Any]:
    return {
        "served_model": usage.model_name,
        "tokens_in": usage.tokens_in,
        "tokens_out": usage.tokens_out,
        "cost_usd": str(usage.cost_usd),
    }
