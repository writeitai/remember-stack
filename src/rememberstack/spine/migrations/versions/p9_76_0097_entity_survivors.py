"""D181: store each merged entity's survivor at write time.

revision: p9_76_0097

``entity_survivors`` holds one row per entity whose redirect chain ends in a
terminal entity, naming that terminal; a terminal names itself. Two row
triggers on ``entities`` write a new entity's row and recompute the subtree of
a changed redirect in the writer's own transaction, so every release that writes
redirects, including the previous one during an online upgrade, keeps the
table exact. Three private SQL functions are the only derivation: the
triggers, this backfill and the scheduled reconciliation use them.

Everything here commits in one transaction with this revision's stamp, or
not at all, so a downgrade from any later point finds this revision to
reverse. From that commit on, every redirect change maintains its own
subtree, even though p9_77_0098 has not yet filled the other rows. No reader
uses the table until p9_78_0099 switches the views. Offline ``--sql`` mode
is refused.
"""

from collections.abc import Sequence

from alembic import op

from rememberstack.spine.migrations._helpers import _split_sql
from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations.versions.p9_18_0039_graph_entity_provenance_plan import (
    _MATERIALIZED_ENTITY_VIEW,
)
from rememberstack.spine.migrations.versions.p9_48_0069_shared_eligibility import (
    ENTITIES_CONSTRAINED_PROVENANCE_DDL,
)
from rememberstack.spine.migrations.versions.p9_56_0077_keyed_memory_survivor import (
    MEMORY_SURVIVOR_DDL,
)

revision: str = "p9_76_0097"
down_revision: str | None = "p9_75_0096"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VIEW_OWNER = "rememberstack_view_owner"

ENTITY_SURVIVORS_TABLE_DDL = r"""
CREATE TABLE IF NOT EXISTS entity_survivors (
  deployment_id      uuid NOT NULL,
  member_entity_id   uuid NOT NULL,
  terminal_entity_id uuid NOT NULL,
  PRIMARY KEY (deployment_id, member_entity_id),
  FOREIGN KEY (deployment_id, member_entity_id)
    REFERENCES entities (deployment_id, entity_id) ON DELETE CASCADE,
  FOREIGN KEY (deployment_id, terminal_entity_id)
    REFERENCES entities (deployment_id, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_entity_survivors_terminal
  ON entity_survivors (deployment_id, terminal_entity_id, member_entity_id);
COMMENT ON TABLE entity_survivors IS
  'D181 stored survivors: one row per entity whose merged_into chain ends in a terminal entity (merged_into IS NULL), naming that terminal; a terminal names itself. An entity whose chain enters a redirect cycle has no row. A deleted entity takes its own row with it (the engine retires entities and never deletes them). Maintained only by refresh_entity_survivors() from the entities triggers, and by reconcile_entity_survivors(); entities.merged_into stays the authority (D21).';
"""

ENTITY_SURVIVORS_FUNCTIONS_DDL = r"""
CREATE OR REPLACE FUNCTION entity_survivor_terminal(
  p_deployment_id uuid, p_entity_id uuid
) RETURNS uuid
LANGUAGE plpgsql STABLE AS $$
DECLARE
  current_id uuid := p_entity_id;
  next_id uuid;
  visited uuid[] := ARRAY[]::uuid[];
BEGIN
  LOOP
    SELECT entity.merged_into INTO next_id
    FROM entities AS entity
    WHERE entity.deployment_id = p_deployment_id
      AND entity.entity_id = current_id;
    IF NOT FOUND THEN
      RETURN NULL;
    END IF;
    IF next_id IS NULL THEN
      RETURN current_id;
    END IF;
    visited := visited || current_id;
    IF next_id = ANY(visited) THEN
      RETURN NULL;
    END IF;
    current_id := next_id;
  END LOOP;
END;
$$;
COMMENT ON FUNCTION entity_survivor_terminal(uuid, uuid) IS
  'D181: follow merged_into from one entity by primary key and return its terminal, or NULL for a missing entity or a cycle. Reads only the authority, never entity_survivors.';

CREATE OR REPLACE FUNCTION refresh_entity_survivors(
  p_deployment_id uuid, p_entity_id uuid
) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
  terminal uuid := entity_survivor_terminal(p_deployment_id, p_entity_id);
  members uuid[];
  removed integer;
  written integer;
BEGIN
  WITH RECURSIVE subtree(entity_id) AS (
    SELECT p_entity_id
    UNION
    SELECT child.entity_id
    FROM subtree
    JOIN entities AS child
      ON child.merged_into = subtree.entity_id
     AND child.deployment_id = p_deployment_id
  )
  SELECT array_agg(entity_id ORDER BY entity_id) INTO members FROM subtree;

  IF terminal IS NULL THEN  -- a cycle: no survivor, no rows
    DELETE FROM entity_survivors AS stored
    WHERE stored.deployment_id = p_deployment_id
      AND stored.member_entity_id = ANY(members);
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
  END IF;
  INSERT INTO entity_survivors AS stored (
    deployment_id, member_entity_id, terminal_entity_id
  )
  SELECT p_deployment_id, member.entity_id, terminal
  FROM unnest(members) AS member(entity_id)
  ORDER BY member.entity_id
  ON CONFLICT (deployment_id, member_entity_id) DO UPDATE
    SET terminal_entity_id = EXCLUDED.terminal_entity_id
    WHERE stored.terminal_entity_id IS DISTINCT FROM EXCLUDED.terminal_entity_id;
  GET DIAGNOSTICS written = ROW_COUNT;
  RETURN written;
END;
$$;
COMMENT ON FUNCTION refresh_entity_survivors(uuid, uuid) IS
  'D181: recompute the stored survivors of one entity and everything redirecting into it from the authority; write only the rows that change. Returns the number of rows written or deleted.';

CREATE OR REPLACE FUNCTION entity_survivors_expected(
  p_deployment_id uuid, p_first uuid, p_last uuid
) RETURNS TABLE (member_entity_id uuid, terminal_entity_id uuid)
LANGUAGE sql STABLE AS $$
  SELECT expected.member_entity_id, expected.terminal_entity_id
  FROM (
    SELECT entity.entity_id AS member_entity_id,
           entity_survivor_terminal(p_deployment_id, entity.entity_id)
             AS terminal_entity_id
    FROM entities AS entity
    WHERE entity.deployment_id = p_deployment_id
      AND entity.entity_id BETWEEN p_first AND p_last
  ) AS expected
  WHERE expected.terminal_entity_id IS NOT NULL
$$;
COMMENT ON FUNCTION entity_survivors_expected(uuid, uuid, uuid) IS
  'D181: the rows entity_survivors must hold for the entity IDs from p_first to p_last, computed from the authority.';

CREATE OR REPLACE FUNCTION reconcile_entity_survivors(
  p_deployment_id uuid, p_after uuid, p_limit integer
) RETURNS TABLE (last_entity_id uuid, repaired integer)
LANGUAGE plpgsql AS $$
DECLARE
  batch_first uuid;
  batch_last uuid;
  differing boolean;
  removed integer;
  written integer;
BEGIN
  -- Two statements rather than one with "p_after IS NULL OR ...", so each
  -- reads one range of the entities key.
  IF p_after IS NULL THEN
    -- uuid has no min() or max(); the ordered arrays give both ends.
    SELECT (array_agg(batch.entity_id ORDER BY batch.entity_id))[1],
           (array_agg(batch.entity_id ORDER BY batch.entity_id DESC))[1]
    INTO batch_first, batch_last
    FROM (
      SELECT entity.entity_id
      FROM entities AS entity
      WHERE entity.deployment_id = p_deployment_id
      ORDER BY entity.entity_id
      LIMIT p_limit
    ) AS batch;
  ELSE
    -- uuid has no min() or max(); the ordered arrays give both ends.
    SELECT (array_agg(batch.entity_id ORDER BY batch.entity_id))[1],
           (array_agg(batch.entity_id ORDER BY batch.entity_id DESC))[1]
    INTO batch_first, batch_last
    FROM (
      SELECT entity.entity_id
      FROM entities AS entity
      WHERE entity.deployment_id = p_deployment_id
        AND entity.entity_id > p_after
      ORDER BY entity.entity_id
      LIMIT p_limit
    ) AS batch;
  END IF;
  IF batch_last IS NULL THEN
    RETURN QUERY SELECT NULL::uuid, 0;
    RETURN;
  END IF;

  -- One statement, one snapshot, which the STABLE helpers share: redirects
  -- and stored rows commit together, so any difference seen here is real
  -- drift or a backfill gap.
  SELECT EXISTS (
    (SELECT expected.member_entity_id, expected.terminal_entity_id
     FROM entity_survivors_expected(p_deployment_id, batch_first, batch_last)
       AS expected
     EXCEPT
     SELECT stored.member_entity_id, stored.terminal_entity_id
     FROM entity_survivors AS stored
     WHERE stored.deployment_id = p_deployment_id
       AND stored.member_entity_id BETWEEN batch_first AND batch_last)
    UNION ALL
    (SELECT stored.member_entity_id, stored.terminal_entity_id
     FROM entity_survivors AS stored
     WHERE stored.deployment_id = p_deployment_id
       AND stored.member_entity_id BETWEEN batch_first AND batch_last
     EXCEPT
     SELECT expected.member_entity_id, expected.terminal_entity_id
     FROM entity_survivors_expected(p_deployment_id, batch_first, batch_last)
       AS expected)
  ) INTO differing;
  IF NOT differing THEN
    RETURN QUERY SELECT batch_last, 0;
    RETURN;
  END IF;

  -- Repair with no merge, un-merge or forget sweep running (D166 §12 epoch).
  -- The statements below each take a new snapshot after the lock is granted.
  PERFORM pg_advisory_xact_lock(
    hashtextextended(p_deployment_id::text || ':identity-epoch', 0)
  );
  DELETE FROM entity_survivors AS stored
  WHERE stored.deployment_id = p_deployment_id
    AND stored.member_entity_id BETWEEN batch_first AND batch_last
    AND NOT EXISTS (
      SELECT 1
      FROM entity_survivors_expected(p_deployment_id, batch_first, batch_last)
        AS expected
      WHERE expected.member_entity_id = stored.member_entity_id
    );
  GET DIAGNOSTICS removed = ROW_COUNT;
  INSERT INTO entity_survivors AS stored (
    deployment_id, member_entity_id, terminal_entity_id
  )
  SELECT p_deployment_id, expected.member_entity_id, expected.terminal_entity_id
  FROM entity_survivors_expected(p_deployment_id, batch_first, batch_last)
    AS expected
  ORDER BY expected.member_entity_id
  ON CONFLICT (deployment_id, member_entity_id) DO UPDATE
    SET terminal_entity_id = EXCLUDED.terminal_entity_id
    WHERE stored.terminal_entity_id IS DISTINCT FROM EXCLUDED.terminal_entity_id;
  GET DIAGNOSTICS written = ROW_COUNT;
  RETURN QUERY SELECT batch_last, removed + written;
END;
$$;
COMMENT ON FUNCTION reconcile_entity_survivors(uuid, uuid, integer) IS
  'D181 backfill and D180 reconciliation: check the next p_limit entity IDs after p_after (from the first when NULL) against the authority in one statement; only when they differ, take the identity epoch exclusive and repair. Returns the batch''s last entity ID (NULL when none remain) and the rows repaired.';

CREATE OR REPLACE FUNCTION maintain_entity_survivors() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.merged_into IS NULL THEN
    -- A new entity is its own survivor, and no other transaction can see it
    -- yet to redirect into it, so this holds at any isolation level.
    INSERT INTO entity_survivors (deployment_id, member_entity_id, terminal_entity_id)
    VALUES (NEW.deployment_id, NEW.entity_id, NEW.entity_id);
    RETURN NULL;
  END IF;
  -- Only at READ COMMITTED does each statement below see what other redirect
  -- writers and backfill batches committed before it (D181 §5.1).
  IF current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION 'entity redirects must be written at READ COMMITTED (D181), not %',
      current_setting('transaction_isolation')
      USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;
  PERFORM refresh_entity_survivors(NEW.deployment_id, NEW.entity_id);
  RETURN NULL;
END;
$$;
COMMENT ON FUNCTION maintain_entity_survivors() IS
  'D181: entities trigger body; write a new entity''s own row, or recompute the subtree of a changed or newly merged entity in the writer''s transaction, which must then run at READ COMMITTED.';

REVOKE ALL ON FUNCTION entity_survivor_terminal(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION refresh_entity_survivors(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION entity_survivors_expected(uuid, uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION reconcile_entity_survivors(uuid, uuid, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION maintain_entity_survivors() FROM PUBLIC;

CREATE OR REPLACE TRIGGER trg_entity_survivors_redirect
  AFTER UPDATE OF merged_into ON entities
  FOR EACH ROW WHEN (OLD.merged_into IS DISTINCT FROM NEW.merged_into)
  EXECUTE FUNCTION maintain_entity_survivors();
CREATE OR REPLACE TRIGGER trg_entity_survivors_insert
  AFTER INSERT ON entities
  FOR EACH ROW
  EXECUTE FUNCTION maintain_entity_survivors();
"""

_DROP_DDL = r"""
DROP TRIGGER IF EXISTS trg_entity_survivors_insert ON entities;
DROP TRIGGER IF EXISTS trg_entity_survivors_redirect ON entities;
DROP FUNCTION IF EXISTS maintain_entity_survivors();
DROP FUNCTION IF EXISTS reconcile_entity_survivors(uuid, uuid, integer);
DROP FUNCTION IF EXISTS entity_survivors_expected(uuid, uuid, uuid);
DROP FUNCTION IF EXISTS refresh_entity_survivors(uuid, uuid);
DROP FUNCTION IF EXISTS entity_survivor_terminal(uuid, uuid);
DROP TABLE IF EXISTS entity_survivors;
"""


def upgrade() -> None:
    """Install the labels, the table, its functions and triggers in one transaction."""
    if op.get_context().as_sql:
        raise RuntimeError("D181 p9_76_0097 requires an online migration")
    connection = op.get_bind()
    for statement in (
        # The reconciliation stage's labels (D181 §8). Expand-only: the
        # previous release never claims the new stage. Nothing in this
        # transaction uses them, which PostgreSQL requires before they commit.
        "ALTER TYPE pipeline_stage ADD VALUE IF NOT EXISTS 'reconcile_stored_values'",
        "ALTER TYPE processing_target ADD VALUE IF NOT EXISTS 'stored_values'",
        *_split_sql(sql=ENTITY_SURVIVORS_TABLE_DDL),
        f"GRANT SELECT ON entity_survivors TO {_VIEW_OWNER}",
        *_split_sql(sql=ENTITY_SURVIVORS_FUNCTIONS_DDL),
    ):
        # The driver reads "%" as a placeholder; plpgsql's RAISE uses it.
        connection.exec_driver_sql(statement.replace("%", "%%"))


def restore_walk_views() -> None:
    """Put back the three walks p9_78_0099 replaces, dependents first.

    Each replacement commits on its own (D163 §6.1). Every D181 downgrade runs
    it first: p9_78_0099 may have stopped after switching some views while
    the stamp stayed at p9_77_0098, and no downgrade may leave a view reading
    a table that is about to go. Replacing a view that already walks changes
    nothing.
    """
    with op.get_context().autocommit_block():
        apply_view_ddl(sql=_MATERIALIZED_ENTITY_VIEW)
        apply_view_ddl(sql=ENTITIES_CONSTRAINED_PROVENANCE_DDL)
        apply_view_ddl(sql=MEMORY_SURVIVOR_DDL)


def downgrade() -> None:
    """Restore any switched view, delete the stage's runs, remove the mapping.

    The stage and target labels stay, because PostgreSQL cannot drop an enum
    label without rebuilding the type.
    """
    if op.get_context().as_sql:
        raise RuntimeError("D181 p9_76_0097 requires an online downgrade")
    restore_walk_views()
    op.execute("DELETE FROM processing_state WHERE stage = 'reconcile_stored_values'")
    for statement in _split_sql(sql=_DROP_DDL):
        op.execute(statement)
