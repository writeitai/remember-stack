"""Recording System One double: scripted Choice answers, no provider calls."""

from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
import json
from threading import Lock
from typing import Any

import httpx

from rememberstack.model import ProviderCallUsage

#: What a script returns for one call: the port's ``answers`` mapping, or an
#: exception the double raises instead (an outage or an invalid response).
ScriptedAnswer = Mapping[str, Any] | Exception


@dataclass(frozen=True)
class RecordedEvaluation:
    """One evaluation the double received."""

    model: str | None
    state: Mapping[str, Any]
    questions: Mapping[str, Any]


class RecordingSystemOne:
    """Implement ``SystemOnePort`` from a script and record every call.

    ``script`` receives the state and returns the answers or an exception.
    Every successful call reports ``served_model`` and a fixed small cost, so
    metering can be asserted without any real provider.
    """

    def __init__(
        self,
        *,
        script: Callable[[Mapping[str, Any]], ScriptedAnswer],
        served_model: str | None = None,
    ) -> None:
        """Bind the script; calls start empty."""
        self._script = script
        self._explicit_served_model = served_model
        self._served_model = served_model or "typesafe/jev-test"
        self._lock = Lock()
        self.calls: list[RecordedEvaluation] = []

    def evaluate(
        self,
        *,
        model: str | None = None,
        state: Mapping[str, Any],
        questions: Mapping[str, Any],
        timeout_s: float | None = None,
    ) -> tuple[Mapping[str, Any], ProviderCallUsage]:
        """Record the call, then answer from the script or raise its exception."""
        del timeout_s
        with self._lock:
            self.calls.append(
                RecordedEvaluation(model=model, state=state, questions=questions)
            )
        answer = self._script(state)
        if isinstance(answer, Exception):
            raise answer
        return answer, ProviderCallUsage(
            model_name=self._served_model,
            tokens_in=100,
            tokens_out=0,
            cost_usd=Decimal("0.000004"),
            latency_ms=1,
        )

    def transport(self) -> httpx.MockTransport:
        """Answer the real System One client's HTTP requests from the script.

        Each request is recorded like ``evaluate``; the reply is an
        OpenRouter-shaped System One body (serving model, billed usage, a
        generation id), so the client's own route, parsing and metering run.
        The reply echoes the wire model unless a serving model was configured.
        """

        def handle(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            state = payload["state"]
            wire_model = payload.get("model")
            with self._lock:
                self.calls.append(
                    RecordedEvaluation(
                        model=wire_model, state=state, questions=payload["questions"]
                    )
                )
                generation = len(self.calls)
            answer = self._script(state)
            if isinstance(answer, Exception):
                raise answer
            served_model = self._explicit_served_model
            if served_model is None:
                served_model = (
                    wire_model
                    if isinstance(wire_model, str) and wire_model
                    else self._served_model
                )
            return httpx.Response(
                200,
                json={
                    "id": f"gen-recording-{generation}",
                    "model": served_model,
                    "answers": dict(answer),
                    "usage": {"input_tokens": 100, "output_tokens": 0, "cost": 4e-06},
                },
            )

        return httpx.MockTransport(handle)


def identity_answer(
    *, choice: str, p_same: float, p_different: float, p_insufficient: float
) -> dict[str, Any]:
    """The answers mapping of one identity Choice question (D166 §7.2)."""
    probabilities = {
        "same": p_same,
        "different": p_different,
        "insufficient": p_insufficient,
    }
    return {
        "identity": {
            "type": "choice",
            "choice": choice,
            "confidence": probabilities[choice],
            "probabilities": probabilities,
        }
    }


def recognition_answer(
    *, choice: str, probabilities: Mapping[str, float]
) -> dict[str, Any]:
    """The answers mapping of one recognition T4 Choice question (D167 §3.2)."""
    return {
        "recognition": {
            "type": "choice",
            "choice": choice,
            "confidence": probabilities[choice],
            "probabilities": dict(probabilities),
        }
    }


def recognition_options(state: Mapping[str, Any]) -> tuple[str, ...]:
    """The options a recognition state offers: selectable handles, NEW, UNSURE."""
    selectable = tuple(
        str(candidate["handle"])
        for candidate in state["candidates"]
        if candidate["selectable"]
    )
    return (*selectable, "NEW", "UNSURE")


def recognition_choice(
    state: Mapping[str, Any], *, choice: str | None = None, probability: float = 0.95
) -> dict[str, Any]:
    """Choose ``choice`` (default: the first option) with ``probability``.

    The remaining mass is spread evenly over the other options, so the answer
    is always a valid distribution whose argmax is the choice.
    """
    options = recognition_options(state)
    chosen = options[0] if choice is None else choice
    rest = (1.0 - probability) / (len(options) - 1)
    return recognition_answer(
        choice=chosen,
        probabilities={
            option: probability if option == chosen else rest for option in options
        },
    )
