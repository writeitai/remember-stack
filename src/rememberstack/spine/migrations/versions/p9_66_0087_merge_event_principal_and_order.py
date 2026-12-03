"""D166 §8.4, §8.5.1: merge-event principals and the merge order.

``merge_events`` gains a nullable ``principal_id`` with the same unvalidated
foreign key and explicit-only check as ``p9_65_0086``, taken in the same lock
order (``ingest_principals`` first, then this one hot table).

It also gains ``merge_seq``, the merge order: a sequence value every new merge
event draws under the identity epoch held exclusive. The column is added with
no default, so no row is rewritten and every existing row stays NULL (legacy:
ordered by ``(decided_at, merge_id)`` before every numbered row); the default
is then set in a separate statement and only new rows use it. A
previous-release insert names no ``merge_seq``, so the default numbers it.

The downgrade refuses, under its fence, while any row records a principal.
A completed downgrade drops ``merge_seq``: after a re-upgrade the rows it had
numbered are legacy rows.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from rememberstack.spine.migrations._helpers import set_comment

revision: str = "p9_66_0087"
down_revision: str | None = "p9_65_0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_COLUMNS = ("principal_id", "merge_seq")

# column -> (this revision's text, the previous text restored on downgrade)
_COMMENTS: dict[str, tuple[str, str | None]] = {
    "principal_id": (
        "D166: the trusted principal of an explicit merge or unmerge; NULL when"
        " untrusted or absent",
        None,
    ),
    "evidence": (
        "why the merge fired (verdict, guard facts; for an explicit decision its"
        " kind; for a reversal kept_supersessions) — ids and probabilities only",
        "why the merge fired (scores, reviewer note)",
    ),
    "blast_radius": (
        "combined mention_count+degree at merge time (registries §6), recorded"
        " for audit",
        "combined mention_count+degree at merge time (registries §6) — never"
        " auto-merge above threshold",
    ),
    "decided_by": (
        "auto (the D166 job) | human (an explicit decision recorded by a principal)",
        "hub merges never auto (registries §6/§8)",
    ),
    "decided_at": (
        "display, and the order of legacy rows (merge_seq NULL); merge order is"
        " merge_seq (D166 §8.5.1)",
        None,
    ),
    "merge_seq": (
        "D166 merge order: drawn under the identity epoch held exclusive, so it"
        " follows the order merges took effect; NULL on rows that predate it"
        " (legacy: ordered by (decided_at, merge_id), before every numbered row)",
        None,
    ),
    "reversed_by": (
        "the un-merge event that undid this one, if any; a row another row's"
        " reversed_by names is a reversal (D166 §8.4); never scrubbed by forget",
        "the un-merge event that undid this one, if any",
    ),
}


def upgrade() -> None:
    """Add the principal column, its key and check, and the merge order."""
    op.execute("LOCK TABLE public.ingest_principals IN SHARE ROW EXCLUSIVE MODE")
    op.execute("ALTER TABLE merge_events ADD COLUMN principal_id uuid")
    op.execute(
        "ALTER TABLE merge_events ADD CONSTRAINT fk_merge_events_principal"
        " FOREIGN KEY (deployment_id, principal_id)"
        " REFERENCES ingest_principals (deployment_id, principal_id)"
        " ON DELETE SET NULL (principal_id) NOT VALID"
    )
    op.execute(
        "ALTER TABLE merge_events ADD CONSTRAINT ck_merge_events_principal"
        " CHECK (decided_by = 'human' OR principal_id IS NULL) NOT VALID"
    )
    op.execute("CREATE SEQUENCE merge_events_merge_seq")
    # No default here: existing rows stay NULL and nothing is rewritten.
    op.execute("ALTER TABLE merge_events ADD COLUMN merge_seq bigint")
    op.execute(
        "ALTER TABLE merge_events ALTER COLUMN merge_seq"
        " SET DEFAULT nextval('merge_events_merge_seq')"
    )
    op.execute("ALTER SEQUENCE merge_events_merge_seq OWNED BY merge_events.merge_seq")
    for column, (comment, _) in _COMMENTS.items():
        set_comment(target=f"COLUMN merge_events.{column}", comment=comment)


def downgrade() -> None:
    """Drop both columns; refused while any row records a principal."""
    op.execute("LOCK TABLE public.ingest_principals IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE public.merge_events IN ACCESS EXCLUSIVE MODE")
    recorded = (
        op.get_bind()
        .execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM merge_events"
                " WHERE principal_id IS NOT NULL)"
            )
        )
        .scalar_one()
    )
    if recorded:
        raise RuntimeError(
            "D166 downgrade refuses: merge_events rows record the principal of an"
            " explicit merge or unmerge, and dropping principal_id would lose"
            " that attribution. Either clear it deliberately with"
            " `UPDATE merge_events SET principal_id = NULL` (accepting the loss)"
            " and rerun the downgrade, or do not downgrade. The store is left at"
            " p9_66_0087"
        )
    # Dropping merge_seq drops the sequence it owns.
    op.execute(
        "ALTER TABLE merge_events"
        " DROP CONSTRAINT ck_merge_events_principal,"
        " DROP CONSTRAINT fk_merge_events_principal,"
        " DROP COLUMN merge_seq,"
        " DROP COLUMN principal_id"
    )
    for column, (_, previous) in _COMMENTS.items():
        if column not in _NEW_COLUMNS:
            set_comment(target=f"COLUMN merge_events.{column}", comment=previous)
