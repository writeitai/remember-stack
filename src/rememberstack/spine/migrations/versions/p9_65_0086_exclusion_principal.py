"""D166 §8.4: record the principal of an explicit cannot-link.

``resolution_exclusions`` gains a nullable ``principal_id`` with a real
foreign key to ``ingest_principals`` (``ON DELETE SET NULL (principal_id)``,
as ingest attribution's key, ``p9_21_0042``) and a check that only an
explicit (``human``) row carries one. Both constraints are ``NOT VALID`` and
never validated: every existing row holds NULL in the new column by
construction, and every later insert and update is checked. An operator who
wants the planner's ``convalidated`` flag can run ``VALIDATE CONSTRAINT``
online at any time.

Adding the foreign key also takes ``SHARE ROW EXCLUSIVE`` on
``ingest_principals``. This revision takes that lock first, then alters its
one hot table, the order a principal delete's ``SET NULL`` cascade takes
them, so it never waits for one hot table while holding another (D161).

The downgrade takes ``ingest_principals`` and then this table exclusively,
reads a fresh snapshot and refuses while any row records a principal:
dropping the column would lose that attribution.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from rememberstack.spine.migrations._helpers import set_comment

revision: str = "p9_65_0086"
down_revision: str | None = "p9_64_0085"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# target -> (this revision's text, the previous text restored on downgrade)
_COMMENTS: dict[str, tuple[str, str | None]] = {
    "COLUMN resolution_exclusions.principal_id": (
        "D166: the trusted principal of an explicit decision; NULL when"
        " attribution was untrusted or absent, before principals were recorded,"
        " or after the principal was deleted",
        None,
    ),
    "COLUMN resolution_exclusions.reason": (
        "why they are known-distinct: automatic rows record ids, versions and"
        " the probability; explicit rows a fixed content-free string naming the"
        " decision (D166 §8.4); forget clears it",
        "why they are known-distinct (evidence / reviewer note)",
    ),
    "COLUMN resolution_exclusions.created_by": (
        "auto | human (an explicit decision recorded by a principal)",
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
        " retired; human means an explicit decision recorded by a principal,"
        " automatic writers never rewrite a human row, and the newest explicit"
        " decision wins. Migration classifies pre-D99 auto rows as ineffective"
        " legacy_binary until a new supported-different or explicit decision"
        " revalidates the pair. Since D167 recognition writes no row; historical"
        " D99/D100 T4 new rows constrained only candidates supplied to their"
        " decision. Withdrawal retains the append-only supporting/retiring"
        " decision ids.",
        "Supported-difference cannot-links (D21/D99). Clustering reads only"
        " effective human or supported_different rows; legacy binary automatic"
        " rows remain ineffective audit evidence.",
    ),
}


def upgrade() -> None:
    """Add the principal column and its unvalidated key and check."""
    op.execute("LOCK TABLE public.ingest_principals IN SHARE ROW EXCLUSIVE MODE")
    op.execute("ALTER TABLE resolution_exclusions ADD COLUMN principal_id uuid")
    op.execute(
        "ALTER TABLE resolution_exclusions"
        " ADD CONSTRAINT fk_resolution_exclusions_principal"
        " FOREIGN KEY (deployment_id, principal_id)"
        " REFERENCES ingest_principals (deployment_id, principal_id)"
        " ON DELETE SET NULL (principal_id) NOT VALID"
    )
    op.execute(
        "ALTER TABLE resolution_exclusions"
        " ADD CONSTRAINT ck_resolution_exclusions_principal"
        " CHECK (created_by = 'human' OR principal_id IS NULL) NOT VALID"
    )
    for target, (comment, _) in _COMMENTS.items():
        set_comment(target=target, comment=comment)


def downgrade() -> None:
    """Drop the principal column; refused while any row records a principal."""
    op.execute("LOCK TABLE public.ingest_principals IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE public.resolution_exclusions IN ACCESS EXCLUSIVE MODE")
    recorded = (
        op.get_bind()
        .execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM resolution_exclusions"
                " WHERE principal_id IS NOT NULL)"
            )
        )
        .scalar_one()
    )
    if recorded:
        raise RuntimeError(
            "D166 downgrade refuses: resolution_exclusions rows record the"
            " principal of an explicit decision, and dropping principal_id would"
            " lose that attribution. Either clear it deliberately with"
            " `UPDATE resolution_exclusions SET principal_id = NULL` (accepting"
            " the loss) and rerun the downgrade, or do not downgrade. The store"
            " is left at p9_65_0086"
        )
    op.execute(
        "ALTER TABLE resolution_exclusions"
        " DROP CONSTRAINT ck_resolution_exclusions_principal,"
        " DROP CONSTRAINT fk_resolution_exclusions_principal,"
        " DROP COLUMN principal_id"
    )
    for target, (_, previous) in _COMMENTS.items():
        if target != "COLUMN resolution_exclusions.principal_id":
            set_comment(target=target, comment=previous)
