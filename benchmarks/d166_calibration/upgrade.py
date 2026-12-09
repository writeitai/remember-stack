"""Rebuild the D174 pair fixture from the saved evidence, entirely offline."""

from collections.abc import Mapping
from collections.abc import Sequence
import hashlib
import re
from typing import Any

from benchmarks.d166_calibration.fixture import locomo_source
from benchmarks.d166_calibration.fixture import misordered_pairs
from benchmarks.d166_calibration.fixture import remerge_embedded_labels
from benchmarks.d166_calibration.synthesize import synthesize
from rememberstack.spine.identity_convergence import _swap_state
from rememberstack.spine.identity_convergence import IDENTITY_PAIR_QUESTION_VERSION
from rememberstack.spine.identity_convergence import IDENTITY_STATE_RENDERER_VERSION
from rememberstack.spine.identity_convergence import IdentityConvergenceSettings
from rememberstack.spine.identity_convergence import render_identity_sources

_SYNTHETIC_DATASET = hashlib.sha256(b"d166 synthetic conversations").hexdigest()[:40]
_SYNTHETIC_TITLE = re.compile(r"Conversation ([0-9]+) — session (D[0-9]+)")


def upgrade_pairs(*, historical: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Upgrade real evidence in place in the row order, then regenerate synthetics."""
    misordered = misordered_pairs(records=historical)
    if misordered:
        raise ValueError(f"{misordered[0]} does not preserve the two orders")
    real = [
        _upgrade(record, store=record["source"]["store"])
        for record in historical
        if record["source"]["kind"] in {"store", "real_split"}
    ]
    if not real:
        raise ValueError("the historical fixture contains no real LoCoMo evidence")
    synthetic = [_upgrade(record, store=None) for record in synthesize()]
    merged, _ = remerge_embedded_labels(fixture=[*real, *synthetic])
    for old, new in zip(real, merged[: len(real)], strict=True):
        if old["labels"] != new["labels"] or old["label"] != new["label"]:
            raise ValueError(f"{old['pair_id']}: rebuilding changed the saved labels")
    return merged


def _upgrade(record: Mapping[str, Any], *, store: str | None) -> dict[str, Any]:
    state = record["states"]["ab"]
    limit = IdentityConvergenceSettings.model_construct().max_chars_per_text
    sides = {}
    for side in ("entity_a", "entity_b"):
        entity = state[side]
        if store is not None:
            sources = [
                locomo_source(historical=s, store=store) for s in entity["sources"]
            ]
        else:
            sources = [_synthetic_source(s) for s in entity["sources"]]
        sides[side] = {
            **entity,
            "sources": render_identity_sources(
                sources=[
                    (
                        s["claim"],
                        {key: value for key, value in s.items() if key != "claim"},
                    )
                    for s in sources
                ],
                max_chars_per_text=limit,
            ),
        }
    upgraded = {**state, **sides}
    return {
        **record,
        "question_version": IDENTITY_PAIR_QUESTION_VERSION,
        "renderer": IDENTITY_STATE_RENDERER_VERSION,
        "states": {"ab": upgraded, "ba": _swap_state(upgraded)},
    }


def _synthetic_source(source: Mapping[str, Any]) -> dict[str, Any]:
    """Give conversation-shaped synthetics the same field shape as LoCoMo."""
    match = _SYNTHETIC_TITLE.fullmatch(source.get("title", ""))
    if match is None:
        # The four provenance-specific cases already carry repository context.
        return dict(source)
    return {
        **source,
        "source_kind": "locomo",
        "location": f"{_SYNTHETIC_DATASET}/conv-{match[1]}/{match[2]}",
    }
