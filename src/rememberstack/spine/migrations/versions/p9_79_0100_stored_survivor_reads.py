"""D181: switch the survivor readers to the stored mapping.

revision: p9_79_0100

p9_78_0099 filled ``entity_survivors``. A snapshot taken before that
backfill finished sees a merged entity's redirect but not its stored row, and
PostgreSQL expands a view from the current catalog whatever the snapshot, so
such a ``REPEATABLE READ`` reader would lose merged entities if it first read
a switched view. The revision therefore first drains: it waits until
PostgreSQL's own vacuum horizon for this database has passed the first
transaction ID after the backfill, so no session holds an older snapshot and
none is left to hand one on. The drain honours the runner's lock timeout
(D161): when it runs out it raises ``55P03`` before anything is switched, and
the runner retries from p9_78_0099.

Then ``v_memory_entity_survivor``, ``memory_v1.entities_current`` (its
provenance members) and the graph node view (its survivor map) read the
stored mapping, each replaced in its own committed step: replacing a view and
a view it depends on in one transaction can deadlock with a reader that
holds one and waits for the other (D163 §6.1). Every step is a ``CREATE OR
REPLACE``, so a rerun repeats it. Offline ``--sql`` mode is refused.

Its downgrade only moves the stamp back to p9_78_0099, whose downgrade
restores the walks.
"""

from collections.abc import Sequence
from time import monotonic
from time import sleep

from alembic import op
from sqlalchemy.engine import Connection

from rememberstack.spine.migrations._helpers import apply_view_ddl
from rememberstack.spine.migrations.versions.p9_18_0039_graph_entity_provenance_plan import (
    _MATERIALIZED_ENTITY_VIEW,
)
from rememberstack.spine.migrations.versions.p9_48_0069_shared_eligibility import (
    ENTITIES_CONSTRAINED_PROVENANCE_DDL,
)
from rememberstack.spine.postgres_graph_sql import _replace_exact

revision: str = "p9_79_0100"
down_revision: str | None = "p9_78_0099"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STORED_SURVIVOR_VIEW_DDL = r"""
CREATE OR REPLACE VIEW v_memory_entity_survivor (
  deployment_id,
  entity_id,
  survivor_entity_id
) AS
SELECT stored.deployment_id, stored.member_entity_id, stored.terminal_entity_id
FROM public.entity_survivors AS stored;
COMMENT ON VIEW v_memory_entity_survivor IS
  'Private deployment-scoped survivor of every entity (D181), read from entity_survivors, which every redirect change maintains in its own transaction: an entity without a redirect is its own survivor; a merged entity''s survivor is the terminal of its chain. Cyclic, dangling or foreign redirects yield no row. A bounded internal graph role may receive exact-column read access.';
"""
"""The survivor helper over the stored mapping (D181 §7.1)."""

_DRAIN_HORIZON_TABLE = "public.alembic_version"
_DRAIN_PASS_S = 0.05
_DRAIN_MINIMUM_SERVER = 180007
"""PostgreSQL 18.7 installs an imported xmin under an exclusive ProcArrayLock."""


def drain_older_snapshots(*, connection: Connection) -> None:
    """Wait for every snapshot that could predate the p9_78_0099 backfill (D181 §10.1).

    The cutoff is the next transaction ID, read after the backfill's last
    commit: a snapshot that may lack one of its rows has an xmin before it.
    An aggressive ``VACUUM`` computes the oldest xmin or running transaction
    ID of any session of this database, and of any replication slot, under
    ``ProcArrayLock``. A session importing a snapshot takes that lock
    exclusively while it checks that the exporter still holds the snapshot
    and installs its own xmin (PostgreSQL 18.7 and later), so one pass sees a
    snapshot being handed on in the exporter or in the importer.
    It stores that horizon as the table's ``relfrozenxid``. Once the horizon
    reaches the cutoff, no older snapshot is left. The connection must be in
    autocommit mode, as ``VACUUM`` runs outside a transaction.
    """
    cutoff, budget, allowed, version = connection.exec_driver_sql(
        "SELECT pg_snapshot_xmax(pg_current_snapshot())::xid::text,"
        " extract(epoch FROM current_setting('lock_timeout')::interval),"
        f" has_table_privilege('{_DRAIN_HORIZON_TABLE}', 'MAINTAIN'),"
        " current_setting('server_version_num')::integer"
    ).one()
    if version < _DRAIN_MINIMUM_SERVER:
        raise RuntimeError(
            "D181 p9_79_0100 needs PostgreSQL 18.7 or later, whose snapshot import"
            " the drain relies on; upgrade the server's minor version first"
        )
    if not allowed:
        raise RuntimeError(
            f"D181 p9_79_0100 vacuums {_DRAIN_HORIZON_TABLE} to wait for older"
            " snapshots; the migrating role needs MAINTAIN on it (its owner has it)"
        )
    started = monotonic()
    while True:
        connection.exec_driver_sql(
            "VACUUM (FREEZE, TRUNCATE FALSE, SKIP_DATABASE_STATS)"
            f" {_DRAIN_HORIZON_TABLE}"
        )
        if connection.exec_driver_sql(
            "SELECT age(relfrozenxid) <= age(%s::xid) FROM pg_class"
            f" WHERE oid = '{_DRAIN_HORIZON_TABLE}'::regclass",
            (cutoff,),
        ).scalar_one():
            return
        if budget > 0 and monotonic() - started >= float(budget):
            connection.exec_driver_sql(
                "DO $$BEGIN RAISE EXCEPTION 'D181: a snapshot older than the"
                " survivor backfill is still open' USING ERRCODE ="
                " 'lock_not_available'; END$$"
            )
        sleep(_DRAIN_PASS_S)


ENTITIES_STORED_MEMBERS_DDL = _replace_exact(
    statement=ENTITIES_CONSTRAINED_PROVENANCE_DDL,
    old="""    WITH RECURSIVE members(entity_id) AS (
      SELECT e.entity_id
      UNION
      SELECT redirect.entity_id
      FROM entities AS redirect
      JOIN members ON redirect.merged_into = members.entity_id
      WHERE redirect.deployment_id = e.deployment_id
    )
""",
    new="""    WITH members(entity_id) AS (
      SELECT e.entity_id
      UNION ALL
      SELECT survivor.entity_id
      FROM public.v_memory_entity_survivor AS survivor
      WHERE survivor.deployment_id = e.deployment_id
        AND survivor.survivor_entity_id = e.entity_id
        AND survivor.entity_id <> e.entity_id
    )
""",
)
"""``entities_current`` with its provenance members read by survivor (D181 §7.2).

The survivor itself comes first, as in the walk this replaces: the membership
check stops at the first member with provenance, so a survivor with its own
provenance is never slowed by its group.
"""

ENTITIES_LIVE_STORED_SURVIVOR_DDL = _replace_exact(
    statement=_MATERIALIZED_ENTITY_VIEW,
    old="""  WITH RECURSIVE survivor_chain(entity_id, current_entity_id) AS (
    SELECT source.entity_id, source.entity_id
    FROM entities AS source
    WHERE source.deployment_id = deployment.deployment_id
    UNION
    SELECT chain.entity_id, merged.merged_into
    FROM survivor_chain AS chain
    JOIN entities AS merged
      ON merged.deployment_id = deployment.deployment_id
     AND merged.entity_id = chain.current_entity_id
    WHERE merged.merged_into IS NOT NULL
  ),
  survivor_map AS MATERIALIZED (
    SELECT chain.entity_id, chain.current_entity_id AS survivor_entity_id
    FROM survivor_chain AS chain
    JOIN entities AS terminal
      ON terminal.deployment_id = deployment.deployment_id
     AND terminal.entity_id = chain.current_entity_id
     AND terminal.merged_into IS NULL
  ),
""",
    new="""  WITH survivor_map AS MATERIALIZED (
    SELECT survivor.entity_id, survivor.survivor_entity_id
    FROM public.v_memory_entity_survivor AS survivor
    WHERE survivor.deployment_id = deployment.deployment_id
  ),
""",
)
"""The graph node view with its survivor map read from the stored mapping.

The graph catalog repair replays this definition while ``entity_survivors``
exists (``fact_graph_contract``).
"""


def upgrade() -> None:
    """Drain older snapshots, then switch each view in its own committed step."""
    if op.get_context().as_sql:
        raise RuntimeError(
            "D181 p9_79_0100 waits for open transactions and cannot run in"
            " offline --sql mode; run `upgrade` against the database"
        )
    with op.get_context().autocommit_block():
        drain_older_snapshots(connection=op.get_bind())
        apply_view_ddl(sql=STORED_SURVIVOR_VIEW_DDL)
        apply_view_ddl(sql=ENTITIES_STORED_MEMBERS_DDL)
        apply_view_ddl(sql=ENTITIES_LIVE_STORED_SURVIVOR_DDL)


def downgrade() -> None:
    """Move the stamp back only; p9_78_0099's downgrade restores the walks.

    The backfill's stamp already allows any mix of switched views, each
    correct, while the head's stamp means all three are switched. Restoring
    them here, each in its own transaction, could stop between commits with
    the head's stamp still in place, and ``upgrade head`` would then skip the
    partly restored schema (D181 §10.2).
    """
