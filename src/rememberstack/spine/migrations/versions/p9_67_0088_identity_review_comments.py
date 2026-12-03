"""D166 §8.4: describe explicit decisions and the review queue without identity.

Comment-only: the stored label ``human`` now means an explicit decision,
cannot-links and merge events describe what D166 writes, resolver versions
carry no identity review-routing keys, and the review queue holds no identity
items. ``COMMENT ON`` takes ``SHARE UPDATE EXCLUSIVE``, which blocks no reader
or row writer, so one revision over five tables closes no lock cycle. The
downgrade restores the previous texts.
"""

from collections.abc import Sequence

from rememberstack.spine.migrations._helpers import set_comment

revision: str = "p9_67_0088"
down_revision: str | None = "p9_66_0087"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# target -> (this revision's text, the previous text restored on downgrade)
_COMMENTS: dict[str, tuple[str, str | None]] = {
    "COLUMN resolution_exclusions.reason": (
        "why they are known-distinct: automatic rows record ids, versions and"
        " the probability; explicit rows a fixed content-free string naming the"
        " decision (D166 §8.4); forget clears it",
        "why they are known-distinct (evidence / reviewer note)",
    ),
    "COLUMN resolution_exclusions.created_by": (
        "auto | human (an explicit decision)",
        "auto | human",
    ),
    "COLUMN resolution_exclusions.basis": (
        "D99/D100 historical recognition rows, human (explicit decision), or"
        " pre-D99 binary legacy; D166: pair_different from the"
        " identity_pair_verdicts row of the same pair; D167 recognition writes"
        " none",
        None,
    ),
    "COLUMN resolution_exclusions.is_effective": (
        "D166 consults standing rows only (§2): effective supported_different;"
        " effective pair_different while its verdict stands; effective human"
        " (explicit rows are never retired)",
        None,
    ),
    "COLUMN resolution_exclusions.retired_by_decision_id": (
        "LOGICAL FK: later decision that withdrew this constraint — a"
        " resolution decision, or (D166) the merge_events.merge_id of the"
        " explicit merge that joined the two closures (automatic rows only;"
        " explicit rows are never retired)",
        None,
    ),
    "TABLE resolution_exclusions": (
        "Adjudicated positive-difference constraints (D21/D99/D100/D166/D167)."
        " Identity convergence consults only standing rows (D166 §2): effective"
        " supported_different and human rows, and effective pair_different rows"
        " while their pair verdict stands; explicit (human) rows are never"
        " retired; human means an explicit decision, automatic writers never"
        " rewrite a human row, and the newest explicit decision wins. Migration"
        " classifies pre-D99 auto rows as ineffective legacy_binary until a new"
        " supported-different or explicit decision revalidates the pair. Since"
        " D167 recognition writes no row; historical D99/D100 T4 new rows"
        " constrained only candidates supplied to their decision. Withdrawal"
        " retains the append-only supporting/retiring decision ids.",
        "Supported-difference cannot-links (D21/D99). Clustering reads only"
        " effective human or supported_different rows; legacy binary automatic"
        " rows remain ineffective audit evidence.",
    ),
    "COLUMN merge_events.evidence": (
        "why the merge fired (verdict, guard facts; for an explicit decision its"
        " kind; for a reversal kept_supersessions) — ids and probabilities only",
        "why the merge fired (scores, reviewer note)",
    ),
    "COLUMN merge_events.blast_radius": (
        "combined mention_count+degree at merge time (registries §6), recorded"
        " for audit",
        "combined mention_count+degree at merge time (registries §6) — never"
        " auto-merge above threshold",
    ),
    "COLUMN merge_events.decided_by": (
        "auto (the D166 job) | human (an explicit decision)",
        "hub merges never auto (registries §6/§8)",
    ),
    "COLUMN merge_events.reversed_by": (
        "the un-merge event that undid this one, if any; a row another row's"
        " reversed_by names is a reversal (D166 §8.4); never scrubbed by forget",
        "the un-merge event that undid this one, if any",
    ),
    "COLUMN resolution_decisions.method": (
        "current: T0 | T3 | T4_small | human (an explicit decision);"
        " T4_frontier is historical (NOT T1/T2)",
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
