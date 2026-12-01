"""D166: the needs-identity-check set, the pair decision log and the job's vocabulary.

Expand-only (D160): new enum labels, a sequence and three new tables. The
previous release neither reads nor writes any of them, so it keeps working
while this revision is applied. The enum labels are added in an autocommit
block (PostgreSQL cannot use a new label in the transaction that adds it).
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from rememberstack.spine.migrations._helpers import apply_ddl

revision: str = "p9_62_0083"
down_revision: str | None = "p9_61_0082"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENUM_VALUES = (
    ("resolution_exclusion_basis", "pair_different"),
    ("pipeline_stage", "converge_identities"),
    ("processing_target", "identity_convergence"),
)

_DDL = """
CREATE SEQUENCE identity_check_request_seq;

CREATE TABLE identity_check_requests (
  deployment_id    uuid NOT NULL REFERENCES deployments,
  entity_id        uuid NOT NULL,                      -- Logical reference to the entity whose published profile changed; no foreign key, so a request write takes no lock on entities.
  request_seq      bigint NOT NULL DEFAULT nextval('identity_check_request_seq'), -- Bumped by every newer profile change; a finished check deletes the row only at the sequence it read.
  requested_at     timestamptz NOT NULL DEFAULT now(), -- First request time, kept when later changes coalesce into the row.
  failed_attempts  integer NOT NULL DEFAULT 0,         -- Consecutive failed checks since the last profile change or release.
  last_error_code  text,                               -- Stable error code of the last failure, never content.
  retry_after      timestamptz NOT NULL DEFAULT now(), -- The request is not taken before this time (capped backoff after a failure).
  parked_at        timestamptz,                        -- Set after the maximum number of failures; a parked request is never taken until released.
  PRIMARY KEY (deployment_id, entity_id)
);
CREATE INDEX ix_identity_check_requests_due
  ON identity_check_requests (deployment_id, retry_after, requested_at, entity_id)
  WHERE parked_at IS NULL;
COMMENT ON TABLE identity_check_requests IS
  'D166 needs-identity-check set: one row per active entity whose published profile changed since its last completed identity check. Coalescing; request_seq guards deletion against a newer change.';

CREATE TABLE identity_pair_verdicts (
  deployment_id      uuid NOT NULL REFERENCES deployments,
  entity_id_low      uuid NOT NULL,                    -- The lower entity id of the pair (PostgreSQL uuid order); shown to Jev as entity_a.
  entity_id_high     uuid NOT NULL,                    -- The higher entity id of the pair; shown to Jev as entity_b.
  low_profile_hash   text NOT NULL,                    -- entities.embedding_text_hash of the low entity when the verdict was asked.
  high_profile_hash  text NOT NULL,                    -- entities.embedding_text_hash of the high entity when the verdict was asked.
  model              text NOT NULL,                    -- Configured Jev model id the question was sent to.
  served_model       text NOT NULL,                    -- Model the provider reported as serving the answer, recorded verbatim.
  question_version   text NOT NULL,                    -- Version of the exact question wording and state renderer.
  state_fingerprint  text NOT NULL,                    -- Hash of the state-building limits, the order rule and the renderer version.
  state_hash         text NOT NULL,                    -- SHA-256 of the decision state: roots, profile hashes, alias digests, settings and question (D166 §6).
  choice             text NOT NULL CHECK (choice IN ('same','different','insufficient')), -- The option Jev chose (both orders combined when both were asked).
  p_same             double precision NOT NULL,        -- Probability Jev gave to same, at the precision thresholds compare.
  p_different        double precision NOT NULL,        -- Probability Jev gave to different.
  p_insufficient     double precision NOT NULL,        -- Probability Jev gave to insufficient.
  confidence         double precision NOT NULL,        -- Confidence Jev reported for its choice.
  orders_asked       smallint NOT NULL DEFAULT 1 CHECK (orders_asked IN (1, 2)), -- 2 when both entity orders were asked and combined conservatively.
  nominated_by       text[] NOT NULL,                  -- Which nominators proposed the pair: spelling, vector or both.
  decided_at         timestamptz NOT NULL DEFAULT now(), -- When this verdict was written.
  PRIMARY KEY (deployment_id, entity_id_low, entity_id_high),
  CHECK (entity_id_low < entity_id_high),
  FOREIGN KEY (deployment_id, entity_id_low)  REFERENCES entities (deployment_id, entity_id),
  FOREIGN KEY (deployment_id, entity_id_high) REFERENCES entities (deployment_id, entity_id)
);
COMMENT ON TABLE identity_pair_verdicts IS
  'D166 pair decision log: the latest Jev identity verdict per entity pair. Reused while both profile hashes, model, question version and state fingerprint are unchanged. Holds ids, hashes and probabilities only, never source text.';

CREATE TABLE identity_convergence_generations (
  deployment_id  uuid PRIMARY KEY REFERENCES deployments,
  generation     text NOT NULL,                        -- Hash of everything that changes how verdicts are asked or applied.
  seeded_at      timestamptz NOT NULL                  -- When the seed of this generation completed.
);
COMMENT ON TABLE identity_convergence_generations IS
  'D166 convergence generation whose setup seed completed, one row per deployment. A new generation re-checks every profiled root once.';
"""


def upgrade() -> None:
    """Add the enum labels outside a transaction, then the tables."""
    with op.get_context().autocommit_block():
        for type_name, label in _ENUM_VALUES:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{label}'")
    apply_ddl(sql=_DDL)


_PERSISTED_IDENTITY_DATA = """
SELECT EXISTS (
         SELECT 1 FROM processing_state
         WHERE stage::text = 'converge_identities'
            OR target_kind::text = 'identity_convergence'
       )
    OR EXISTS (SELECT 1 FROM identity_check_requests)
    OR EXISTS (SELECT 1 FROM identity_pair_verdicts)
    OR EXISTS (SELECT 1 FROM identity_convergence_generations)
"""


def downgrade() -> None:
    """Drop the tables and sequence; refused once identity work was recorded.

    The previous release reads every ``processing_state`` stage into its
    closed ``PipelineStage`` enum, so a ``converge_identities`` slot row,
    even a succeeded one, would break its operations report; requests and
    verdicts cannot be re-derived without paid calls. An empty deployment
    downgrades cleanly. Enum labels cannot be removed in place.

    The guard first fences every writer: the identity tables are locked
    exclusively (waiting for a refresher or merge that holds an uncommitted
    request), then ``processing_state`` in share mode (no slot can be
    inserted), in the order writers take them, requests before slots. The
    guard then reads a fresh snapshot, so a writer that committed during the
    lock wait is seen (the D162 downgrade pattern).
    """
    op.execute(
        "LOCK TABLE public.identity_check_requests, public.identity_pair_verdicts,"
        " public.identity_convergence_generations IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("LOCK TABLE public.processing_state IN SHARE MODE")
    if op.get_bind().execute(text(_PERSISTED_IDENTITY_DATA)).scalar_one():
        raise RuntimeError(
            "D166 downgrade refuses a store with identity convergence work:"
            " converge_identities processing rows, identity check requests,"
            " pair verdicts or a seeded generation exist, and the previous"
            " release cannot read them. The store is left at p9_62_0083, below"
            " the head (p9_63_0084 was already downgraded): run `upgrade head`"
            " again to restore it"
        )
    op.execute("DROP TABLE IF EXISTS identity_convergence_generations")
    op.execute("DROP TABLE IF EXISTS identity_pair_verdicts")
    op.execute("DROP TABLE IF EXISTS identity_check_requests")
    op.execute("DROP SEQUENCE IF EXISTS identity_check_request_seq")
