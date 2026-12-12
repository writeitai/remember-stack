"""D118 and D159 live-graph rebuild for the migrations before D182.

At head the D98 catalog repair (``graph_catalog``) replays D182's DDL instead.
"""

from sqlalchemy.engine import Connection

from rememberstack.spine.postgres_graph_sql import _replace_exact


def rebuild_fact_graphs(*, connection: Connection, archive: bool | None = None) -> None:
    """Recreate the live graph's views, helpers and grants with chosen-date predicates.

    The statements name ``deployment_id``, so only revisions before D182
    (p9_30_0051, p9_55_0076) can run it. ``archive`` (D159) is read from the
    schema unless given: the D159 downgrade rebuilds the prior shape before it
    drops the archive columns.
    """
    from rememberstack.spine.migrations.versions import (
        p9_17_0038_postgres19_live_graph as graph,
    )

    sources = graph._GRAPH_SOURCES
    for old, new in (
        (
            "r.ingested_at, r.invalidated_at\nFROM relations AS r",
            "r.ingested_at, r.invalidated_at, r.valid_precision::text AS valid_precision\nFROM relations AS r",
        ),
        (
            "(h.valid_from IS NULL OR h.valid_from <= clock.evaluated_at)",
            "h.valid_from <= clock.evaluated_at",
        ),
        (
            "(h.valid_until IS NULL OR h.valid_until > clock.evaluated_at)",
            "(h.valid_precision='open' OR h.valid_until > clock.evaluated_at)",
        ),
    ):
        sources = _replace_exact(statement=sources, old=old, new=new)
    helpers = chosen_window_helpers()
    grants = _replace_exact(
        statement=graph._GRANTS,
        old="predicate, valid_from, valid_until, ingested_at, invalidated_at) ON public.relations",
        new="predicate, valid_from, valid_until, valid_precision, ingested_at, invalidated_at) ON public.relations",
    )
    d140 = connection.exec_driver_sql(
        "SELECT to_regclass('public.document_reference_generations') IS NOT NULL"
    ).scalar_one()
    if d140:
        # D140 §8.1: traversal applies the evidence gate inside each level.
        from rememberstack.spine.migrations.versions.p9_38_0059_d140_effective_time import (
            gated_graph_helper,
        )

        helpers = tuple(
            gated_graph_helper(sql=sql, function=function)
            for sql, function in zip(
                helpers, ("graph_neighborhood", "graph_path"), strict=True
            )
        )
    if archive is None:
        archive = connection.exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'documents'"
            " AND column_name = 'archived_at')"
        ).scalar_one()
    if archive:
        # D159: belief clocks read close/reopen events once facts can reopen.
        from rememberstack.spine.migrations.versions.p9_55_0076_archive import (
            belief_interval_helper,
        )

        helpers = tuple(belief_interval_helper(sql=sql) for sql in helpers)
    _rebuild(
        connection=connection,
        sources=sources,
        helpers=helpers,
        grants=grants,
        d140=d140,
        archive=bool(archive),
        entity_view=graph_node_view_ddl(connection=connection),
    )


def graph_node_view_ddl(*, connection: Connection) -> str:
    """The graph node view definition that matches the schema.

    D181 §7.2: once ``entity_survivors`` exists the survivor map reads the
    stored mapping, so a repair never restores the recursive closure.
    """
    stored = connection.exec_driver_sql(
        "SELECT to_regclass('public.entity_survivors') IS NOT NULL"
    ).scalar_one()
    if stored:
        from rememberstack.spine.migrations.versions.p9_79_0100_stored_survivor_reads import (
            ENTITIES_LIVE_STORED_SURVIVOR_DDL,
        )

        return ENTITIES_LIVE_STORED_SURVIVOR_DDL
    from rememberstack.spine.migrations.versions.p9_18_0039_graph_entity_provenance_plan import (
        _MATERIALIZED_ENTITY_VIEW,
    )

    return _MATERIALIZED_ENTITY_VIEW


def chosen_window_helpers() -> tuple[str, str]:
    """The D118 chosen-window traversal helpers (neighborhood, path)."""
    from rememberstack.spine.migrations.versions import (
        p9_17_0038_postgres19_live_graph as graph,
    )

    neighborhood, path = (
        _replace_exact(
            statement=_replace_exact(
                statement=sql,
                old="(h.valid_from IS NULL OR h.valid_from <= clock_valid)",
                new="h.valid_from <= clock_valid",
                count=2,
            ),
            old="(h.valid_until IS NULL OR h.valid_until > clock_valid)",
            new="(h.valid_precision='open' OR h.valid_until > clock_valid)",
            count=2,
        )
        for sql in (graph._NEIGHBORHOOD_HELPER, graph._PATH_HELPER)
    )
    return neighborhood, path


def _rebuild(
    *,
    connection: Connection,
    sources: str,
    helpers: tuple[str, ...],
    grants: str,
    d140: bool,
    archive: bool,
    entity_view: str,
) -> None:
    """Execute the drop-and-recreate sequence."""
    from rememberstack.spine.migrations._helpers import _split_sql
    from rememberstack.spine.migrations.versions import (
        p9_17_0038_postgres19_live_graph as graph,
    )
    from rememberstack.spine.migrations.versions.p9_19_0040_graph_tenant_planner_settings import (
        _GRAPH_HELPER_INDEX_SETTINGS,
    )

    statements = (
        "DROP FUNCTION IF EXISTS memory_v1.graph_citation_path(uuid,uuid,uuid,integer,integer,integer,integer,integer)",
        "DROP FUNCTION IF EXISTS memory_v1.graph_path(uuid,uuid,uuid,integer,text[],timestamptz,timestamptz,integer,integer,integer,integer)",
        "DROP FUNCTION IF EXISTS memory_v1.graph_neighborhood(uuid,uuid,integer,text[],timestamptz,timestamptz,integer,integer,integer,integer)",
        "DROP SCHEMA IF EXISTS rememberstack_graph_internal CASCADE",
        sources,
        entity_view,
        *helpers,
        graph._CITATION_PATH_HELPER,
        "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA memory_v1 FROM PUBLIC",
        graph._HELPER_COMMENTS,
        graph._GRAPH_ROLE,
        graph._ROLE_LIMITS,
        grants,
        _GRAPH_HELPER_INDEX_SETTINGS,
    )
    if d140:
        # D140 replaced the crossref graph source (version grain, active
        # generations, versions in force now) and added grants; a repair must
        # restore that shape, not the p9_17 one. p9_40_0061 adds the merged
        # reference qualifiers to it and makes the citation helper traverse
        # it, so the repair restores those too.
        from rememberstack.spine.migrations.versions.p9_38_0059_d140_effective_time import (
            GRAPH_GATE_DDL,
        )
        from rememberstack.spine.migrations.versions.p9_38_0059_d140_effective_time import (
            GRAPH_GATE_GRANTS,
        )
        from rememberstack.spine.migrations.versions.p9_38_0059_d140_effective_time import (
            QUERY_ROLE_GRANTS,
        )
        from rememberstack.spine.migrations.versions.p9_40_0061_citation_path_projection import (
            citation_path_helper,
        )
        from rememberstack.spine.migrations.versions.p9_40_0061_citation_path_projection import (
            GRAPH_CROSSREFS_PROJECTION_DDL,
        )

        # the schema drop above removed the gate function: it must exist
        # before the gated helpers that call it
        statements = tuple(
            citation_path_helper() if ddl == graph._CITATION_PATH_HELPER else ddl
            for ddl in statements
        )
        position = statements.index(sources) + 1
        projection = GRAPH_CROSSREFS_PROJECTION_DDL
        if archive:
            from rememberstack.spine.migrations.versions.p9_55_0076_archive import (
                archived_target_projection,
            )

            projection = archived_target_projection(sql=projection)
        statements = (
            *statements[:position],
            "DROP VIEW rememberstack_graph_internal.crossrefs_live",
            projection,
            GRAPH_GATE_DDL,
            *statements[position:],
            QUERY_ROLE_GRANTS,
            GRAPH_GATE_GRANTS,
        )
    if archive:
        # D159: the belief predicate lives in the schema dropped above; the
        # traversal helpers call it, so it precedes them, and its grants
        # follow the graph role's creation.
        from rememberstack.spine.migrations.versions.p9_55_0076_archive import (
            FACT_BELIEVED_AT_DDL,
        )
        from rememberstack.spine.migrations.versions.p9_55_0076_archive import (
            FACT_BELIEVED_AT_GRANTS,
        )

        position = statements.index(sources) + 1
        statements = (
            *statements[:position],
            FACT_BELIEVED_AT_DDL,
            *statements[position:],
            FACT_BELIEVED_AT_GRANTS,
        )
    for ddl in statements:
        for statement in _split_sql(sql=ddl):
            connection.exec_driver_sql(statement.replace("%", "%%"))
