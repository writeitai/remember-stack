"""Deterministic Jev recognition doubles for T4 integration tests (D167)."""

from collections.abc import Mapping
from typing import Any

from rememberstack.adapters.testing.systemone import recognition_choice
from rememberstack.adapters.testing.systemone import RecordingSystemOne

T4_WIRE_MODEL = "typesafe/jev-1.14"
"""The wire id tests pass for the pinned recognition release."""


def match_first_t4_candidate(state: Mapping[str, Any]) -> dict[str, Any]:
    """Choose the first selectable candidate (or NEW when none) confidently."""
    return recognition_choice(state)


def matching_systemone() -> RecordingSystemOne:
    """A recognition double that confidently matches the first selectable candidate."""
    return RecordingSystemOne(script=match_first_t4_candidate)


def unsure_systemone() -> RecordingSystemOne:
    """A recognition double that always answers UNSURE (every reference mints)."""
    return RecordingSystemOne(
        script=lambda state: recognition_choice(state, choice="UNSURE")
    )
