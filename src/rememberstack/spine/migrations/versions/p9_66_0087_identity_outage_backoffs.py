"""D166 §4.3: the uncounted outage exponent of an identity check request.

``identity_check_requests.outage_backoffs`` counts consecutive outage
backoffs, which grow a request's wait to the 6 h cap without counting an
attempt or parking it. The constant default makes this a metadata-only
change: no row is rewritten. A previous-release upsert does not reset it, so a
request it re-queues keeps its exponent until it next succeeds or fails.
"""

from collections.abc import Sequence

from alembic import op

from rememberstack.spine.migrations._helpers import set_comment

revision: str = "p9_66_0087"
down_revision: str | None = "p9_65_0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the outage exponent with a constant default."""
    op.execute(
        "ALTER TABLE identity_check_requests"
        " ADD COLUMN outage_backoffs smallint NOT NULL DEFAULT 0"
    )
    set_comment(
        target="COLUMN identity_check_requests.outage_backoffs",
        comment="D166 §4.3: uncounted outage exponent, reset on success, a counted"
        " failure or a re-request",
    )


def downgrade() -> None:
    """Drop the outage exponent."""
    op.execute("ALTER TABLE identity_check_requests DROP COLUMN outage_backoffs")
