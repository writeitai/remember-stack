"""D166 §6, §8.3, §9: the pair-verdict outcome log and the seed target.

``identity_pair_verdicts`` gains the outcome log: ``outcome``, ``guard_kind``,
``guard_bar`` and ``outcome_at`` (nullable, no default, so no row is
rewritten), their checks and the outcome/guard consistency check, all
``NOT VALID`` and never validated: every existing row holds NULL in the new
columns, which every check accepts.

``identity_convergence_generations.seeded_at`` becomes nullable: setup records
the target generation before its seed and sets ``seeded_at`` when the seed
completes. No generation row is deleted: the release that adds these columns
bumps the convergence version, so its setup reseeds anyway. Both directions
take the generations table before the verdicts table, the order every identity
transaction reads the two in (inspect, the merge transaction, the dry run and
the apply statement), so the second table closes no lock cycle.

The downgrade locks the generations table, then the verdicts table, deletes
the generation rows (a target with ``seeded_at`` NULL means nothing to the
previous release), restores ``seeded_at NOT NULL`` and drops the outcome log.
"""

from collections.abc import Sequence

from alembic import op

from rememberstack.spine.migrations._helpers import set_comment

revision: str = "p9_69_0090"
down_revision: str | None = "p9_68_0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_COLUMNS = ("outcome", "guard_kind", "guard_bar", "outcome_at")

# target -> (this revision's text, the previous text restored on downgrade)
_COMMENTS: dict[str, tuple[str, str | None]] = {
    "COLUMN identity_pair_verdicts.model": (
        "pinned Jev release, e.g. jev-1.14 (D166 §6)",
        "Configured Jev model id the question was sent to.",
    ),
    "COLUMN identity_pair_verdicts.outcome": (
        "D166 §8.3 outcome log: what applying this verdict last did; NULL while"
        " a fresh merge-worthy verdict waits for the merge phase",
        None,
    ),
    "COLUMN identity_pair_verdicts.guard_kind": (
        "the guard that fired (hub or closure), if any",
        None,
    ),
    "COLUMN identity_pair_verdicts.guard_bar": (
        "guarded_merge_accept applied when a guard fired; NULL while it is unset"
        " (D166 §8.2 rule 5)",
        None,
    ),
    "COLUMN identity_pair_verdicts.outcome_at": (
        "when the outcome was recorded; NULL exactly when outcome is NULL",
        None,
    ),
    "TABLE identity_pair_verdicts": (
        "D166 pair decision log: the latest Jev identity verdict per entity pair"
        " and the outcome of applying it. Reused while both profile hashes,"
        " model, question version, state fingerprint and decision state are"
        " unchanged. Holds ids, hashes, probabilities and outcomes only, never"
        " source text.",
        "D166 pair decision log: the latest Jev identity verdict per entity"
        " pair. Reused while both profile hashes, model, question version and"
        " state fingerprint are unchanged. Holds ids, hashes and probabilities"
        " only, never source text.",
    ),
    "COLUMN identity_convergence_generations.seeded_at": (
        "NULL while the seed of the recorded target generation is in progress"
        " (D166 §9)",
        "When the seed of this generation completed.",
    ),
}

_ADD_OUTCOME_LOG = """
ALTER TABLE identity_pair_verdicts
  ADD COLUMN outcome text,
  ADD COLUMN guard_kind text,
  ADD COLUMN guard_bar double precision,
  ADD COLUMN outcome_at timestamptz,
  ADD CONSTRAINT identity_pair_verdicts_outcome_check CHECK (
    outcome IN ('merged','guard_merged','guard_refused',
                'would_merge','pair_different','no_action')) NOT VALID,
  ADD CONSTRAINT identity_pair_verdicts_guard_kind_check CHECK (
    guard_kind IN ('hub','closure')) NOT VALID,
  ADD CONSTRAINT ck_identity_pair_verdicts_outcome_guard CHECK (
    (outcome NOT IN ('guard_merged','guard_refused') OR guard_kind IS NOT NULL)
    AND (guard_kind IS NULL
         OR COALESCE(outcome IN ('guard_merged','guard_refused','would_merge'), false))
    AND (guard_kind IS NOT NULL OR guard_bar IS NULL)
    AND (outcome IS DISTINCT FROM 'guard_merged' OR guard_bar IS NOT NULL)
    AND (outcome IS DISTINCT FROM 'would_merge' OR guard_kind IS NULL
         OR guard_bar IS NOT NULL)
    AND (guard_bar IS NULL OR (guard_bar > 0 AND guard_bar <= 1))
    AND (outcome IS NULL) = (outcome_at IS NULL)) NOT VALID
"""


def upgrade() -> None:
    """Make the seed completion time nullable, then add the outcome log."""
    op.execute(
        "ALTER TABLE identity_convergence_generations"
        " ALTER COLUMN seeded_at DROP NOT NULL"
    )
    op.execute(_ADD_OUTCOME_LOG)
    for target, (comment, _) in _COMMENTS.items():
        set_comment(target=target, comment=comment)


def downgrade() -> None:
    """Forget the seed targets, restore ``NOT NULL`` and drop the outcome log."""
    # the generations table first, as the upgrade (see the module docstring)
    op.execute(
        "LOCK TABLE public.identity_convergence_generations IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("LOCK TABLE public.identity_pair_verdicts IN ACCESS EXCLUSIVE MODE")
    op.execute("DELETE FROM identity_convergence_generations")
    op.execute(
        "ALTER TABLE identity_convergence_generations"
        " ALTER COLUMN seeded_at SET NOT NULL"
    )
    op.execute(
        "ALTER TABLE identity_pair_verdicts"
        " DROP CONSTRAINT ck_identity_pair_verdicts_outcome_guard,"
        " DROP CONSTRAINT identity_pair_verdicts_guard_kind_check,"
        " DROP CONSTRAINT identity_pair_verdicts_outcome_check,"
        " DROP COLUMN outcome_at,"
        " DROP COLUMN guard_bar,"
        " DROP COLUMN guard_kind,"
        " DROP COLUMN outcome"
    )
    for target, (_, previous) in _COMMENTS.items():
        if target.rpartition(".")[2] not in _NEW_COLUMNS:
            set_comment(target=target, comment=previous)
