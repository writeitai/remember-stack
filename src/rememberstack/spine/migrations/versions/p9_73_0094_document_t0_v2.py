"""D167 §3.1.2: the ``document-t0-v2`` binding contract.

revision: p9_73_0094

Adds ``document_entity_bindings.recorded_contract`` with the constant default
``document-t0-v1`` (metadata-only), one upsert function that every writer
shares (the contract only rises ``document-t0-v1 < document-t0-v2 <
explicit``; anchors follow it), the trigger derivation for decisions with a
coordinate, and the partial index ``ix_resdec_explicit`` over explicit
decisions. The index is built per monthly partition with ``CREATE INDEX
CONCURRENTLY`` and attached to a parent created ``ON ONLY`` (the D153
pattern), so an interrupted run resumes; offline ``--sql`` mode is refused.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import Connection
from sqlalchemy import text
from sqlalchemy.engine import RowMapping

revision: str = "p9_73_0094"
down_revision: str | None = "p9_72_0093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PARENT = "ix_resdec_explicit"
_KEYS = "(deployment_id, decided_at, decision_id)"
_PREDICATE = "WHERE (decided_by = 'human'::decision_actor)"

_ADD_CONTRACT = """
ALTER TABLE document_entity_bindings
  ADD COLUMN recorded_contract text NOT NULL DEFAULT 'document-t0-v1';
COMMENT ON COLUMN document_entity_bindings.recorded_contract IS
  'D167: the binding contract that last wrote this membership (document-t0-v1 <
   document-t0-v2 < explicit; it only rises). Only document-t0-v2 and explicit
   rows authorize replay or count as a conflict. Every writer goes through
   upsert_document_entity_binding(), which accepts only these three values.';
COMMENT ON TABLE document_entity_bindings IS
  'D102/D167 bounded derived membership for exact T0 replay inside one document.
   The trigger, the live-lineage rebuild and the setup rebuild share one
   derivation through upsert_document_entity_binding(). Exactly one active
   document-t0-v2 or explicit row whose anchor is a current, live-carried
   document-t0-v2 decision may authorize replay; two such rows fail closed.
   document-t0-v1 rows are membership history: they never authorize replay.';
"""
_D102_TABLE_COMMENT = """
COMMENT ON TABLE document_entity_bindings IS
  'D102 bounded derived membership for exact T0 replay inside one document.
   Every document-t0-v1 decision upserts membership; only T4 match stores its
   source decision and partition coordinate. Extra active rows fail closed.';
"""

_UPSERT_FUNCTION = """
CREATE FUNCTION upsert_document_entity_binding(
  p_deployment_id uuid, p_doc_id uuid, p_canonical_lemma text, p_entity_id uuid,
  p_contract text, p_anchor_decision_id uuid, p_anchor_decided_at timestamptz
) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  incoming_rank integer;
BEGIN
  incoming_rank := CASE p_contract
    WHEN 'document-t0-v1' THEN 1
    WHEN 'document-t0-v2' THEN 2
    WHEN 'explicit' THEN 3
  END;
  IF incoming_rank IS NULL THEN
    RAISE EXCEPTION 'unknown document binding contract %', p_contract;
  END IF;
  INSERT INTO document_entity_bindings AS stored (
    deployment_id, doc_id, canonical_lemma, entity_id, recorded_contract,
    anchor_decision_id, anchor_decided_at
  ) VALUES (
    p_deployment_id, p_doc_id, p_canonical_lemma, p_entity_id, p_contract,
    p_anchor_decision_id, p_anchor_decided_at
  )
  ON CONFLICT (deployment_id, doc_id, canonical_lemma, entity_id)
  DO UPDATE SET
    recorded_contract = CASE
      WHEN incoming_rank > CASE stored.recorded_contract
                             WHEN 'document-t0-v1' THEN 1
                             WHEN 'document-t0-v2' THEN 2
                             ELSE 3
                           END
      THEN p_contract
      ELSE stored.recorded_contract
    END,
    anchor_decision_id = CASE
      WHEN p_anchor_decision_id IS NOT NULL
       AND ((p_contract = 'document-t0-v2'
             AND (stored.recorded_contract = 'document-t0-v1'
                  OR stored.anchor_decision_id IS NULL
                  OR (p_anchor_decided_at, p_anchor_decision_id)
                     > (stored.anchor_decided_at, stored.anchor_decision_id)))
            OR (p_contract = 'document-t0-v1'
                AND stored.recorded_contract = 'document-t0-v1'))
      THEN p_anchor_decision_id
      WHEN stored.recorded_contract = 'document-t0-v1'
       AND p_contract <> 'document-t0-v1'
      THEN NULL
      ELSE stored.anchor_decision_id
    END,
    anchor_decided_at = CASE
      WHEN p_anchor_decision_id IS NOT NULL
       AND ((p_contract = 'document-t0-v2'
             AND (stored.recorded_contract = 'document-t0-v1'
                  OR stored.anchor_decision_id IS NULL
                  OR (p_anchor_decided_at, p_anchor_decision_id)
                     > (stored.anchor_decided_at, stored.anchor_decision_id)))
            OR (p_contract = 'document-t0-v1'
                AND stored.recorded_contract = 'document-t0-v1'))
      THEN p_anchor_decided_at
      WHEN stored.recorded_contract = 'document-t0-v1'
       AND p_contract <> 'document-t0-v1'
      THEN NULL
      ELSE stored.anchor_decided_at
    END;
END;
$$;
COMMENT ON FUNCTION upsert_document_entity_binding(
  uuid, uuid, text, uuid, text, uuid, timestamptz
) IS
  'D167 §3.1.2 shared upsert: the contract only rises; a v2 anchor replaces a
   v1 anchor, no anchor, or an older v2 anchor by (decided_at, decision_id), so
   commit order never matters; a v1 anchor is written only onto a v1 row; a
   rise from v1 clears a v1 anchor; an explicit write keeps a v2 anchor.';
"""

_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION maintain_document_entity_binding() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  coordinate jsonb;
  coordinate_contract text;
  coordinate_doc_id uuid;
  mention_doc_id uuid;
  coordinate_lemma text;
  derived_contract text;
  is_anchor boolean;
BEGIN
  coordinate := NEW.features -> 'document_t0';
  coordinate_contract := coordinate ->> 'contract';
  IF coordinate_contract IS NULL
     OR coordinate_contract NOT IN ('document-t0-v1', 'document-t0-v2') THEN
    RETURN NEW;
  END IF;

  coordinate_doc_id := CAST(coordinate ->> 'doc_id' AS uuid);
  SELECT mention.doc_id INTO mention_doc_id
  FROM mentions mention
  WHERE mention.deployment_id = NEW.deployment_id
    AND mention.mention_id = NEW.mention_id
  ORDER BY mention.created_at DESC
  LIMIT 1;
  IF mention_doc_id IS NULL OR mention_doc_id IS DISTINCT FROM coordinate_doc_id THEN
    RAISE EXCEPTION '% decision doc_id disagrees with its mention',
      coordinate_contract;
  END IF;
  coordinate_lemma := coordinate ->> 'canonical_lemma';
  IF coordinate_lemma IS NULL OR coordinate_lemma = '' THEN
    RAISE EXCEPTION '% decision has no canonical lemma', coordinate_contract;
  END IF;

  IF NEW.decided_by = 'human' THEN
    derived_contract := 'explicit';
    is_anchor := false;
  ELSIF coordinate_contract = 'document-t0-v2' THEN
    derived_contract := 'document-t0-v2';
    is_anchor := coalesce(NEW.features ->> 'recognition_basis' IN (
      't3_match', 't4_match', 'mint_no_candidates', 'mint_names_only',
      't4_new', 't4_unsure'
    ), false);
  ELSE
    derived_contract := 'document-t0-v1';
    is_anchor := NEW.method = 'T4_small' AND NOT NEW.is_new_entity;
  END IF;

  PERFORM upsert_document_entity_binding(
    NEW.deployment_id, coordinate_doc_id, coordinate_lemma, NEW.entity_id,
    derived_contract,
    CASE WHEN is_anchor THEN NEW.decision_id ELSE NULL END,
    CASE WHEN is_anchor THEN NEW.decided_at ELSE NULL END
  );
  RETURN NEW;
END;
$$;
"""

_V1_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION maintain_document_entity_binding() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  coordinate jsonb;
  coordinate_doc_id uuid;
  mention_doc_id uuid;
  coordinate_lemma text;
  is_anchor boolean;
BEGIN
  coordinate := NEW.features -> 'document_t0';
  IF coordinate IS NULL
     OR coordinate ->> 'contract' <> 'document-t0-v1' THEN
    RETURN NEW;
  END IF;

  coordinate_doc_id := CAST(coordinate ->> 'doc_id' AS uuid);
  SELECT mention.doc_id INTO mention_doc_id
  FROM mentions mention
  WHERE mention.deployment_id = NEW.deployment_id
    AND mention.mention_id = NEW.mention_id
  ORDER BY mention.created_at DESC
  LIMIT 1;
  IF mention_doc_id IS NULL OR mention_doc_id <> coordinate_doc_id THEN
    RAISE EXCEPTION
      'document-t0-v1 decision doc_id disagrees with its mention';
  END IF;
  coordinate_lemma := coordinate ->> 'canonical_lemma';
  IF coordinate_lemma IS NULL OR coordinate_lemma = '' THEN
    RAISE EXCEPTION 'document-t0-v1 decision has no canonical lemma';
  END IF;
  is_anchor := NEW.method = 'T4_small' AND NOT NEW.is_new_entity;

  INSERT INTO document_entity_bindings (
    deployment_id, doc_id, canonical_lemma, entity_id,
    anchor_decision_id, anchor_decided_at
  ) VALUES (
    NEW.deployment_id, coordinate_doc_id, coordinate_lemma, NEW.entity_id,
    CASE WHEN is_anchor THEN NEW.decision_id ELSE NULL END,
    CASE WHEN is_anchor THEN NEW.decided_at ELSE NULL END
  )
  ON CONFLICT (deployment_id, doc_id, canonical_lemma, entity_id)
  DO UPDATE SET
    anchor_decision_id = CASE
      WHEN EXCLUDED.anchor_decision_id IS NOT NULL
      THEN EXCLUDED.anchor_decision_id
      ELSE document_entity_bindings.anchor_decision_id
    END,
    anchor_decided_at = CASE
      WHEN EXCLUDED.anchor_decision_id IS NOT NULL
      THEN EXCLUDED.anchor_decided_at
      ELSE document_entity_bindings.anchor_decided_at
    END;
  RETURN NEW;
END;
$$;
"""
"""p9_22_0043's v1 derivation, restored by the downgrade."""


def _index(*, connection: Connection, name: str) -> RowMapping | None:
    """Read one public catalog object with its index readiness and DDL."""
    return (
        connection.execute(
            text(
                "SELECT c.relkind, i.indrelid, i.indisvalid, i.indisready,"
                " i.indislive, pg_get_indexdef(c.oid) AS definition"
                " FROM pg_class AS c"
                " JOIN pg_namespace AS n ON n.oid = c.relnamespace"
                " LEFT JOIN pg_index AS i ON i.indexrelid = c.oid"
                " WHERE n.nspname = 'public' AND c.relname = :name"
            ),
            {"name": name},
        )
        .mappings()
        .one_or_none()
    )


def _check(
    *, row: RowMapping, name: str, table: str, table_oid: int, partitioned: bool
) -> None:
    """Refuse any foreign or misshapen object sharing an index name."""
    only = "ONLY " if partitioned else ""
    expected = (
        f"CREATE INDEX {name} ON {only}public.{table} USING btree {_KEYS} {_PREDICATE}"
    )
    if (
        row["relkind"] != ("I" if partitioned else "i")
        or row["indrelid"] != table_oid
        or row["definition"] != expected
    ):
        raise RuntimeError(f"D167 index name {name} belongs to a different object")


def _leaves(*, connection: Connection) -> Sequence[RowMapping]:
    """Enumerate the direct monthly decision partitions, including default."""
    rows = (
        connection.execute(
            text("""
        SELECT leaf.oid, ns.nspname, leaf.relname, leaf.relkind
        FROM pg_inherits AS inheritance
        JOIN pg_class AS leaf ON leaf.oid = inheritance.inhrelid
        JOIN pg_namespace AS ns ON ns.oid = leaf.relnamespace
        WHERE inheritance.inhparent = 'public.resolution_decisions'::regclass
        ORDER BY leaf.oid
    """)
        )
        .mappings()
        .all()
    )
    if any(row["relkind"] != "r" or row["nspname"] != "public" for row in rows):
        raise RuntimeError("D167 requires native decision partitions in public")
    return rows


def _attached(*, connection: Connection, table_oid: int) -> str | None:
    """Find the leaf index already attached to the parent for one partition."""
    return connection.execute(
        text("""
        SELECT leaf.relname
        FROM pg_inherits AS inheritance
        JOIN pg_class AS parent ON parent.oid = inheritance.inhparent
        JOIN pg_namespace AS ns ON ns.oid = parent.relnamespace
        JOIN pg_class AS leaf ON leaf.oid = inheritance.inhrelid
        JOIN pg_index AS idx ON idx.indexrelid = leaf.oid
        WHERE ns.nspname = 'public' AND parent.relname = :parent
          AND idx.indrelid = :table_oid
        """),
        {"parent": _PARENT, "table_oid": table_oid},
    ).scalar_one_or_none()


def _build_explicit_index(*, connection: Connection) -> None:
    """Build every leaf concurrently, then attach them under a metadata lock."""
    quote = connection.dialect.identifier_preparer.quote
    parent_oid = int(
        connection.execute(
            text("SELECT 'public.resolution_decisions'::regclass::oid")
        ).scalar_one()
    )
    with op.get_context().autocommit_block():
        parent = _index(connection=connection, name=_PARENT)
        if parent is None:
            connection.exec_driver_sql(
                f"CREATE INDEX {_PARENT} ON ONLY public.resolution_decisions"
                f" {_KEYS} WHERE decided_by = 'human'"
            )
        else:
            _check(
                row=parent,
                name=_PARENT,
                table="resolution_decisions",
                table_oid=parent_oid,
                partitioned=True,
            )
        for leaf in _leaves(connection=connection):
            leaf_oid = int(leaf["oid"])
            attached = _attached(connection=connection, table_oid=leaf_oid)
            name = attached or f"ix_resdec_explicit_{leaf_oid}"
            existing = _index(connection=connection, name=name)
            if existing is not None:
                _check(
                    row=existing,
                    name=name,
                    table=str(leaf["relname"]),
                    table_oid=leaf_oid,
                    partitioned=False,
                )
                if existing["indisvalid"]:
                    continue
                if attached is not None:
                    raise RuntimeError(
                        "D167 attached leaf index is invalid; inspect the catalog"
                    )
                connection.exec_driver_sql(
                    f"DROP INDEX CONCURRENTLY public.{quote(name)}"
                )
            connection.exec_driver_sql(
                f"CREATE INDEX CONCURRENTLY {quote(name)}"
                f" ON public.{quote(leaf['relname'])}"
                f" {_KEYS} WHERE decided_by = 'human'"
            )
    # No partition may be created or attached during the final enumeration;
    # SHARE UPDATE EXCLUSIVE blocks only metadata changes, never row writers.
    connection.exec_driver_sql(
        "LOCK TABLE ONLY public.resolution_decisions IN SHARE UPDATE EXCLUSIVE MODE"
    )
    for leaf in _leaves(connection=connection):
        leaf_oid = int(leaf["oid"])
        attached = _attached(connection=connection, table_oid=leaf_oid)
        name = attached or f"ix_resdec_explicit_{leaf_oid}"
        existing = _index(connection=connection, name=name)
        if existing is None:
            raise RuntimeError("D167 partition appeared during build; rerun migration")
        _check(
            row=existing,
            name=name,
            table=str(leaf["relname"]),
            table_oid=leaf_oid,
            partitioned=False,
        )
        if not existing["indisvalid"]:
            raise RuntimeError("D167 leaf index is not valid")
        if attached is None:
            connection.exec_driver_sql(
                f"ALTER INDEX public.{_PARENT} ATTACH PARTITION public.{quote(name)}"
            )
    parent = _index(connection=connection, name=_PARENT)
    if parent is None or not parent["indisvalid"]:
        raise RuntimeError("D167 parent index is not valid after leaf attachment")


def upgrade() -> None:
    """Build the explicit index, then add the contract column and derivation.

    The concurrent index build commits as it goes, so it runs first: an
    interrupted build leaves the revision unrecorded and nothing else applied,
    and a rerun resumes it. The column, function and trigger then commit with
    the revision stamp.
    """
    if op.get_context().as_sql:
        raise RuntimeError(
            "D167 p9_73_0094 builds ix_resdec_explicit concurrently per partition"
            " and cannot run in offline --sql mode; run `upgrade` against the"
            " database instead"
        )
    _build_explicit_index(connection=op.get_bind())
    op.execute(_ADD_CONTRACT)
    op.execute(_UPSERT_FUNCTION)
    op.execute(_TRIGGER_FUNCTION)


def downgrade() -> None:
    """Restore the v1 derivation and drop the column, function and index."""
    if op.get_context().as_sql:
        raise RuntimeError("D167 p9_73_0094 requires an online downgrade")
    op.execute(f"DROP INDEX IF EXISTS public.{_PARENT}")
    op.execute(_V1_TRIGGER_FUNCTION)
    op.execute(
        "DROP FUNCTION IF EXISTS upsert_document_entity_binding("
        "uuid, uuid, text, uuid, text, uuid, timestamptz)"
    )
    op.execute("ALTER TABLE document_entity_bindings DROP COLUMN recorded_contract")
    op.execute(_D102_TABLE_COMMENT)
