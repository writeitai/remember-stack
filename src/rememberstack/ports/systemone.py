"""D61/D126 substrate seam for System One model evaluations."""

import re
from typing import Any
from typing import Mapping
from typing import Protocol
from typing import runtime_checkable

from rememberstack.model import ProviderCallUsage


@runtime_checkable
class SystemOnePort(Protocol):
    """Substrate seam for System One model evaluations (D61/D126)."""

    def evaluate(
        self,
        *,
        model: str | None = None,
        state: Mapping[str, Any],
        questions: Mapping[str, Any],
        timeout_s: float | None = None,
    ) -> tuple[Mapping[str, Any], ProviderCallUsage]:
        """Evaluate a state dictionary against a map of typed questions."""
        ...


def jev_served_as_requested(*, served_model: str, wire_model: str) -> bool:
    """Whether a Jev call's recorded serving model is the wire model it asked.

    On TypeSafe's own route the adapter records ``typesafe/`` and the model
    the response names; over OpenRouter, the serving model verbatim. Either
    may name a dated build of the requested id (``-YYYYMMDD``): ``jev-1.14.0``
    is served as ``typesafe/jev-1.14.0``, ``typesafe/jev-1.14`` as
    ``typesafe/jev-1.14-20261014``.
    """
    requested = re.escape(wire_model.removeprefix("typesafe/"))
    return re.fullmatch(rf"typesafe/{requested}(-\d{{8}})?", served_model) is not None
