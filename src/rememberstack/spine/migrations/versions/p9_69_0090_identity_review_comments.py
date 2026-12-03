"""D166 §8.4: describe explicit decisions and the review queue without identity.

Comment-only: the stored label ``human`` now means an explicit decision
recorded by a principal, resolver versions carry no identity review-routing
keys, and the review queue holds no identity items. ``COMMENT ON`` takes
``SHARE UPDATE EXCLUSIVE``, which blocks no reader or row writer, so one
revision over three tables closes no lock cycle. The downgrade restores the
previous texts.
"""

from collections.abc import Sequence

from rememberstack.spine.migrations._helpers import set_comment

revision: str = "p9_69_0090"
down_revision: str | None = "p9_68_0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# target -> (this revision's text, the previous text restored on downgrade)
_COMMENTS: dict[str, tuple[str, str | None]] = {
    "COLUMN resolution_decisions.method": (
        "current: T0 | T3 | T4_small | human (an explicit decision recorded by a"
        " principal); T4_frontier is historical (NOT T1/T2)",
        "T0 | T3 | T4_small | T4_frontier | human (NOT T1/T2 — see CHECK)",
    ),
    "COLUMN resolver_versions.tier_config": (
        "T0–T4 order, trigram floor, blocking limit; no identity review-routing"
        " keys (D166)",
        "T0–T4 enable/order, blocking floors, escalation bands, review band"
        " boundaries + hub-merge blast-radius cutoff (D24)",
    ),
    "TABLE resolver_versions": (
        "Versioned global resolution thresholds plus tier config"
        " (D17/D22/D96); no identity review-routing bands (D166 decides identity"
        " without review). Block-loose and decide-tight; thresholds are"
        " golden-set-measured starting points to be re-measured, never"
        " committed constants.",
        "Versioned global resolution thresholds plus tier config and"
        " review-routing bands (D17/D22/D24/D96). Block-loose and decide-tight;"
        " thresholds are golden-set-measured starting points to be re-measured,"
        " never committed constants.",
    ),
    "COLUMN review_queue.review_id": (
        "historical merge_cluster rows (HAC, D99; earlier identity_pair"
        " proposals, D166) and unmerge ripple split_cluster rows are retired at"
        " setup; D166 writes none",
        None,
    ),
    "COLUMN review_queue.item_kind": (
        "contradiction | support_withdrawn; merge_cluster and split_cluster"
        " historical only (retired at setup, D166); type_conflict inert since"
        " D96, generic_identifier inert since D103 — retained for historical"
        " rows, never produced",
        "merge_cluster | split_cluster | type_conflict | generic_identifier |"
        " contradiction",
    ),
    "COLUMN review_queue.candidate": (
        "the proposal payload of the item kind",
        "the cluster: entity/mention ids + the Splink-style per-feature score"
        " waterfall + cluster card",
    ),
    "TABLE review_queue": (
        "Review queue (D24). Holds no identity items: D166 decides identity"
        " pairs without review, unmerge writes no ripple item, and setup retires"
        " every pending or deferred merge_cluster item and"
        " unmerge_supersession_ripple split_cluster item. Resolved history is"
        " never rewritten. Verdicts append reversible, provenance-stamped rows.",
        "Cluster-level human review queue (D24). Only the middle expected_impact"
        " band (boundaries in resolver_versions.tier_config) is routed to"
        " humans; hub merges never auto-accept. Verdicts append reversible,"
        " provenance-stamped rows to resolution_decisions/merge_events. verdict"
        " covers all item_kinds, not only merges.",
    ),
}


def upgrade() -> None:
    """Set the D166 texts."""
    for target, (comment, _) in _COMMENTS.items():
        set_comment(target=target, comment=comment)


def downgrade() -> None:
    """Restore the previous texts."""
    for target, (_, previous) in _COMMENTS.items():
        set_comment(target=target, comment=previous)
