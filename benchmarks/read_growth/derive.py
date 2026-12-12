"""Derive what the write paths maintain, with their own SQL applied set-wise.

Each statement mirrors one engine statement (named in its comment) over every
affected row at once. Where the engine stamps ``now()`` or
``clock_timestamp()``, the fixture uses the synthetic instant of the event
that caused the write, so repeated runs write identical rows.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from benchmarks.read_growth.plan import PROJECTION_AT
from benchmarks.read_growth.plan import synthetic_id
from rememberstack.core.embedding_input_policy import EMBEDDING_INPUT_POLICY_VERSION
from rememberstack.core.embedding_input_policy import embedding_text_hash
from rememberstack.core.entity_profile_input import entity_profile_embedding_input
from rememberstack.core.forget import source_identity_hash
from rememberstack.ports.p1_index import CLAIM_INPUT_POLICY
from rememberstack.ports.p1_index import ENTITY_INPUT_POLICY
from rememberstack.ports.p1_index import FACT_INPUT_POLICY
from rememberstack.spine.lifecycle import archive_reconciliation_id
from rememberstack.spine.profile_refresher import load_salient_fact_rows_many
from rememberstack.spine.profile_refresher import profile_summary
from rememberstack.workers.p1 import FACT_LABEL_VERSION
from rememberstack.workers.reconcile import _derived_run_id

_PROFILE_BATCH = 500


def derive_counts_and_labels(*, connection: Connection, deployment_id: UUID) -> None:
    """D54 evidence counts, registry and mention counters, P1 fact labels."""
    for statement in _COUNT_AND_LABEL_STATEMENTS:
        connection.execute(
            text(statement), {"d": deployment_id, "label_version": FACT_LABEL_VERSION}
        )


def derive_lifecycle(*, connection: Connection, deployment_id: UUID) -> None:
    """Run the supersession, forget and archive cascades the reconciler runs.

    Currency transitions, the claims' cached flags, the D54 recount of the
    facts they touch, and the zero-support closures with their retraction
    adjudications, under each episode's own reconciliation id.
    """
    events = connection.execute(
        text(
            """
            SELECT d.n, d.doc_id, d.state, doc.source_ref,
                   CASE d.state WHEN 'archived' THEN doc.archived_at
                        WHEN 'forgotten' THEN doc.deleted_at
                        ELSE v.ingested_at END AS at,
                   v.version_id
            FROM rg_doc d
            JOIN documents doc ON doc.doc_id = d.doc_id
            JOIN rg_ver v ON v.n = d.n AND v.kind = 'current'
            WHERE d.state <> 'active' OR d.superseded
            ORDER BY d.n
            """
        )
    ).all()
    rows: list[dict[str, object]] = []
    for n, doc_id, state, source_ref, at, version_id in events:
        rows.append(
            {
                "doc_id": doc_id,
                "kind": _event_kind(state=str(state)),
                "at": at,
                "reconciliation_id": _reconciliation_id(
                    n=int(n), doc_id=doc_id, state=str(state), at=at
                ),
                "current_version_id": version_id,
                "identity_hash": source_identity_hash(
                    deployment_id=deployment_id,
                    source_kind="upload",
                    source_ref=str(source_ref),
                ),
            }
        )
    connection.exec_driver_sql(
        """
        CREATE TEMP TABLE rg_event (
            doc_id uuid PRIMARY KEY, kind text, at timestamptz,
            reconciliation_id uuid, current_version_id uuid, identity_hash text)
        """
    )
    if rows:
        connection.execute(
            text(
                """
                INSERT INTO rg_event
                SELECT * FROM unnest(
                    CAST(:doc_ids AS uuid[]), CAST(:kinds AS text[]),
                    CAST(:ats AS timestamptz[]), CAST(:reconciliations AS uuid[]),
                    CAST(:versions AS uuid[]), CAST(:identities AS text[]))
                """
            ),
            {
                "doc_ids": [row["doc_id"] for row in rows],
                "kinds": [row["kind"] for row in rows],
                "ats": [row["at"] for row in rows],
                "reconciliations": [row["reconciliation_id"] for row in rows],
                "versions": [row["current_version_id"] for row in rows],
                "identities": [row["identity_hash"] for row in rows],
            },
        )
    for statement in _LIFECYCLE_STATEMENTS:
        connection.execute(text(statement), {"d": deployment_id})


def derive_search_projections(
    *, connection: Connection, deployment_id: UUID, embedding_model: str
) -> None:
    """The E1 D80 stamp on every chunk and its P1 lexical row.

    Every synthetic chunk renders in body-only mode (a titled document, an
    untitled section, at least two chunks), so the embedded text is the body
    and no location header is written; ``checks`` proves this against the
    engine's own renderer on a sample.
    """
    connection.execute(
        text(
            """
            -- workers.e1._embedding_update / chunk_catalog.record_embeddings
            UPDATE chunks c
            SET embedding_ref = c.chunk_id::text,
                embedding_version = :model,
                location_header = NULL,
                context_prefix = NULL,
                prefixer_version = :policy,
                embedding_text_hash = pg_temp.rg_sha(r.body),
                embedding_input_policy_version = :policy,
                policy_generation = :policy,
                location_facts_json = jsonb_build_object(
                    'schema', 'location_facts.v1',
                    'facts', jsonb_build_object(
                        'chunk_id', c.chunk_id, 'doc_id', c.doc_id,
                        'version_id', c.version_id, 'title', doc.title,
                        'source_kind', doc.source_kind, 'source_shape', 'document',
                        'section_title', s.title, 'section_path', s.node_path,
                        'section_role', s.role, 'chunk_count', v.c,
                        'channel_ref', NULL, 'thread_ref', NULL,
                        'author_ref', NULL, 'message_ts', NULL),
                    'elements', jsonb_build_array(
                        jsonb_build_object(
                            'element_id', left(pg_temp.rg_sha(
                                'document_title|document.title|' || doc.title), 24),
                            'kind', 'document_title', 'text', doc.title,
                            'provenance', 'source', 'locator', 'document.title'),
                        jsonb_build_object(
                            'element_id', left(pg_temp.rg_sha(
                                'source_kind|document.source_kind|'
                                || doc.source_kind), 24),
                            'kind', 'source_kind', 'text', doc.source_kind,
                            'provenance', 'source',
                            'locator', 'document.source_kind')))
            FROM rg_chunk r
            JOIN rg_ver v ON v.n = r.n AND v.vno = r.vno
            JOIN documents doc ON doc.doc_id = r.doc_id
            JOIN document_sections s ON s.section_id = r.section_id
            WHERE c.chunk_id = r.chunk_id AND c.created_at = r.created_at
            """
        ),
        {"model": embedding_model, "policy": EMBEDDING_INPUT_POLICY_VERSION},
    )
    connection.execute(
        text(
            """
            -- adapters.postgres_p1.upsert_chunks: the lexical row (no vector yet)
            INSERT INTO chunk_search (deployment_id, chunk_id, search_text)
            SELECT :d, chunk_id, body FROM rg_chunk ORDER BY chunk_id
            """
        ),
        {"d": deployment_id},
    )


def derive_embeddings(
    *,
    connection: Connection,
    deployment_id: UUID,
    embedding_model: str,
    vectors_per_target: int,
) -> dict[str, int]:
    """Give a uniform sample of each embedded target its fixture vector.

    The same P1 writes stamp the model, input policy and text hash. Returns
    the sampled row count per target.
    """
    params = {
        "d": deployment_id,
        "v": vectors_per_target,
        "model": embedding_model,
        "claim_policy": CLAIM_INPUT_POLICY,
        "fact_policy": FACT_INPUT_POLICY,
    }
    counts: dict[str, int] = {}
    for target, statement in _EMBEDDING_STATEMENTS:
        result = connection.execute(text(statement), params)
        counts[target] = result.scalar_one() if result.returns_rows else result.rowcount
    counts["entities"] = _embed_profiles(
        connection=connection,
        deployment_id=deployment_id,
        embedding_model=embedding_model,
        vectors_per_target=vectors_per_target,
    )
    return counts


def _embed_profiles(
    *,
    connection: Connection,
    deployment_id: UUID,
    embedding_model: str,
    vectors_per_target: int,
) -> int:
    """Publish profiles for a uniform sample of the entities that can have one.

    The engine profiles an active entity with supported current facts, from
    its salient facts (``load_salient_fact_rows_many``, the refresher's own
    query); the profile text, input and hash come from the refresher's
    functions, and the row write is its ``_UPDATE_PROFILE_MANY``.
    """
    picked = connection.execute(
        text(
            """
            WITH RECURSIVE members(root_id, member_id) AS (
                SELECT entity_id, entity_id FROM entities
                WHERE deployment_id = :d AND status = 'active'
                UNION ALL
                SELECT m.root_id, child.entity_id
                FROM members m
                JOIN entities child
                  ON child.deployment_id = :d AND child.merged_into = m.member_id
                 AND child.status = 'merged'
            ), supported AS (
                -- entities holding a fact the salient-fact query can return
                SELECT subject_entity_id AS entity_id FROM observations
                WHERE deployment_id = :d
                  AND invalidated_at IS NULL AND evidence_count > 0
                UNION
                SELECT subject_entity_id FROM relations
                WHERE deployment_id = :d
                  AND invalidated_at IS NULL AND evidence_count > 0
                UNION
                SELECT object_entity_id FROM relations
                WHERE deployment_id = :d
                  AND invalidated_at IS NULL AND evidence_count > 0
            ), eligible AS (
                SELECT DISTINCT m.root_id
                FROM members m JOIN supported s ON s.entity_id = m.member_id
            ), ordered AS (
                SELECT e.entity_id,
                       row_number() OVER (ORDER BY e.created_at, e.entity_id) - 1 AS r,
                       count(*) OVER () AS total
                FROM eligible JOIN entities e ON e.entity_id = eligible.root_id
            )
            SELECT entity_id, (r * :v) / total + 1 AS vector_n
            FROM ordered WHERE (r * :v) % total < :v
            ORDER BY r
            """
        ),
        {"d": deployment_id, "v": vectors_per_target},
    ).all()
    for start in range(0, len(picked), _PROFILE_BATCH):
        batch = picked[start : start + _PROFILE_BATCH]
        names = {
            row.entity_id: str(row.canonical_name)
            for row in connection.execute(
                text(
                    "SELECT entity_id, canonical_name FROM entities "
                    "WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": [row.entity_id for row in batch]},
            )
        }
        facts = load_salient_fact_rows_many(
            connection=connection,
            deployment_id=deployment_id,
            entity_ids=tuple(row.entity_id for row in batch),
        )
        summaries: list[str] = []
        hashes: list[str] = []
        for row in batch:
            statements = tuple(fact.statement for fact in facts.get(row.entity_id, ()))
            if not statements:
                raise RuntimeError(f"entity {row.entity_id} has no salient facts")
            summary = profile_summary(salient_facts=statements)
            summaries.append(summary)
            hashes.append(
                embedding_text_hash(
                    entity_profile_embedding_input(
                        canonical_name=names[row.entity_id],
                        profile_summary=summary,
                        salient_facts=statements,
                    )
                )
            )
        connection.execute(
            text(
                """
                -- spine.profile_refresher._UPDATE_PROFILE_MANY
                UPDATE entities SET
                  profile_summary = payload.profile_summary,
                  embedding = pg_temp.rg_vector(payload.vector_n),
                  embedding_model = :model,
                  embedding_input_policy_version = :policy,
                  embedding_text_hash = payload.text_hash,
                  updated_at = :at
                FROM unnest(CAST(:ids AS uuid[]), CAST(:summaries AS text[]),
                            CAST(:vectors AS bigint[]), CAST(:hashes AS text[]))
                  AS payload(entity_id, profile_summary, vector_n, text_hash)
                WHERE entities.deployment_id = :d
                  AND entities.entity_id = payload.entity_id
                  AND entities.status = 'active'
                """
            ),
            {
                "d": deployment_id,
                "model": embedding_model,
                "policy": ENTITY_INPUT_POLICY,
                "at": PROJECTION_AT,
                "ids": [row.entity_id for row in batch],
                "summaries": summaries,
                "vectors": [row.vector_n for row in batch],
                "hashes": hashes,
            },
        )
    return len(picked)


def _event_kind(*, state: str) -> str:
    """The lineage event a planned document state stands for."""
    return {"archived": "archive", "forgotten": "forget"}.get(state, "supersede")


def _reconciliation_id(*, n: int, doc_id: UUID, state: str, at: datetime) -> UUID:
    """The reconciliation id the engine derives for this episode.

    An archive uses ``archive_reconciliation_id``; an operator forget,
    ``remove_lineage_on``'s ``delete-lineage`` run id. A supersession runs
    under its queued work item's id, which is random in the engine; the
    fixture derives one from the document instead.
    """
    if state == "archived":
        return archive_reconciliation_id(doc_id=doc_id, archived_at=at)
    if state == "forgotten":
        return _derived_run_id(kind="delete-lineage", id_=doc_id, at=at.isoformat())
    return synthetic_id(kind="reconcile", key=str(n))


_COUNT_AND_LABEL_STATEMENTS = (
    # One pass per fact table, so each row is rewritten once: the D54 recount
    # (spine.apply_fact_decision._recount_fact over every fact at once) and
    # the P1 label stamp. Relations: workers.p1 Phase L,
    # fact_catalog._STAMP_FACT_LABEL with core.fact_label.deterministic_fact_label
    # (rg_predicate holds its surfaces); the label is stamped last, five
    # minutes after ingest, so its time is the row's updated_at.
    """
    UPDATE relations f
    SET evidence_count = x.supports, contradict_count = x.contradicts,
        fact_label = s.canonical_name || ' ' || p.surface || ' ' || o.canonical_name,
        fact_label_version = :label_version,
        updated_at = f.ingested_at + interval '5 minutes'
    FROM (SELECT e.relation_id,
                 count(DISTINCT e.doc_id) FILTER (
                     WHERE e.stance = 'supports' AND c.is_current_testimony) AS supports,
                 count(DISTINCT e.doc_id) FILTER (
                     WHERE e.stance = 'contradicts' AND c.is_current_testimony)
                   AS contradicts
          FROM relation_evidence e JOIN claims c USING (deployment_id, claim_id)
          WHERE e.deployment_id = :d
          GROUP BY e.relation_id) x, entities s, entities o, rg_predicate p
    WHERE f.deployment_id = :d AND f.relation_id = x.relation_id
      AND s.entity_id = f.subject_entity_id AND o.entity_id = f.object_entity_id
      AND p.predicate = f.predicate
    """,
    # Observations: the recount stamps the time the last evidence row arrived;
    # workers.p1 Phase E's record_observation_label sets label = statement.strip()
    """
    UPDATE observations f
    SET evidence_count = x.supports, contradict_count = x.contradicts,
        updated_at = x.at, obs_label = btrim(f.statement)
    FROM (SELECT e.observation_id,
                 count(DISTINCT e.doc_id) FILTER (
                     WHERE e.stance = 'supports' AND c.is_current_testimony) AS supports,
                 count(DISTINCT e.doc_id) FILTER (
                     WHERE e.stance = 'contradicts' AND c.is_current_testimony)
                   AS contradicts,
                 max(e.created_at) AS at
          FROM observation_evidence e JOIN claims c USING (deployment_id, claim_id)
          WHERE e.deployment_id = :d
          GROUP BY e.observation_id) x
    WHERE f.deployment_id = :d AND f.observation_id = x.observation_id
    """,
    # apply_fact_decision: usage_count counts relation identities per predicate
    """
    UPDATE predicates p SET usage_count = p.usage_count + x.relations
    FROM (SELECT predicate, count(*) AS relations FROM relations
          WHERE deployment_id = :d GROUP BY predicate) x
    WHERE p.deployment_id = :d AND p.predicate = x.predicate
    """,
    # resolver._BUMP_MENTION_COUNT, once per resolution decision
    """
    UPDATE entities e
    SET mention_count = e.mention_count + x.decisions, updated_at = x.last_decided_at
    FROM (SELECT entity_id, count(*) AS decisions, max(decided_at) AS last_decided_at
          FROM resolution_decisions WHERE deployment_id = :d GROUP BY entity_id) x
    WHERE e.deployment_id = :d AND e.entity_id = x.entity_id
    """,
    # identity_merges._REDIRECT_ABSORBED stamps the absorbed row at the merge
    """
    UPDATE entities e SET updated_at = m.decided_at
    FROM merge_events m
    WHERE m.deployment_id = :d AND e.entity_id = m.absorbed_id
    """,
)

_LIFECYCLE_STATEMENTS = (
    """
    CREATE TEMP TABLE rg_transition AS
    -- lifecycle._SELECT_STALE_UNCARRIED: claims no live version carries. The
    -- live-carriage predicate's two arms (the claim's own chunk, or a chunk
    -- that reuses it) are separate anti-joins here, so the set-wise form
    -- stays index-driven; checks.validate_parity runs the engine's own
    -- statement afterwards and finds nothing left to retire.
    SELECT cl.claim_id, cl.doc_id, c.version_id AS from_version_id,
           'version_archived'::text AS reason, ev.reconciliation_id, ev.at,
           ev.kind = 'archive' AS archive
    FROM rg_event ev
    JOIN claims cl ON cl.deployment_id = :d AND cl.doc_id = ev.doc_id
    JOIN chunks c ON c.chunk_id = cl.chunk_id
    WHERE ev.kind IN ('archive', 'forget') AND cl.is_current_testimony
      AND NOT EXISTS (
          SELECT 1 FROM chunks lc
          JOIN document_versions lv
            ON lv.version_id = lc.version_id AND lv.deleted_at IS NULL
          JOIN documents ld
            ON ld.doc_id = lv.doc_id AND ld.deleted_at IS NULL
           AND ld.archived_at IS NULL
          WHERE lc.chunk_id = cl.chunk_id)
      AND NOT EXISTS (
          SELECT 1 FROM chunk_claims lcc
          JOIN chunks lc ON lc.chunk_id = lcc.chunk_id
          JOIN document_versions lv
            ON lv.version_id = lc.version_id AND lv.deleted_at IS NULL
          JOIN documents ld
            ON ld.doc_id = lv.doc_id AND ld.deleted_at IS NULL
           AND ld.archived_at IS NULL
          WHERE lcc.claim_id = cl.claim_id)
    UNION ALL
    -- lifecycle._SELECT_STALE_SUPERSEDED: claims the current version left behind
    SELECT cl.claim_id, cl.doc_id, c.version_id, 'version_superseded',
           ev.reconciliation_id, ev.at, false
    FROM rg_event ev
    JOIN claims cl ON cl.deployment_id = :d AND cl.doc_id = ev.doc_id
    JOIN chunks c ON c.chunk_id = cl.chunk_id
    WHERE ev.kind = 'supersede' AND cl.is_current_testimony
      AND c.version_id <> ev.current_version_id
      AND NOT EXISTS (SELECT 1 FROM chunk_claims cc
                      JOIN chunks cur ON cur.chunk_id = cc.chunk_id
                      WHERE cc.claim_id = cl.claim_id
                        AND cur.version_id = ev.current_version_id)
    """,
    # lifecycle._INSERT_CURRENCY_EVENTS and _UPDATE_CURRENCY_CACHES
    """
    INSERT INTO testimony_currency_events (
        event_id, deployment_id, claim_id, doc_id, reconciliation_id, became_current,
        reason, from_extractor_version, from_version_id, occurred_at)
    SELECT pg_temp.rg_id('currency', claim_id::text), :d, claim_id, doc_id,
           reconciliation_id, false, CAST(reason AS currency_reason), NULL,
           from_version_id, at + interval '1 second'
    FROM rg_transition
    """,
    """
    UPDATE claims SET is_current_testimony = false
    FROM rg_transition t
    WHERE claims.claim_id = t.claim_id AND claims.is_current_testimony
    """,
    # lifecycle._RECOUNT_RELATIONS over the relations the transitions touched
    """
    UPDATE relations r
    SET evidence_count = fresh.supports, contradict_count = fresh.contradicts,
        updated_at = fresh.at + interval '2 seconds'
    FROM (
        SELECT touched.relation_id, touched.at,
               count(DISTINCT evidence.doc_id) FILTER (
                   WHERE evidence.stance = 'supports' AND claims.is_current_testimony
               ) AS supports,
               count(DISTINCT evidence.doc_id) FILTER (
                   WHERE evidence.stance = 'contradicts'
                     AND claims.is_current_testimony
               ) AS contradicts
        FROM (SELECT e.relation_id, max(t.at) AS at
              FROM relation_evidence e JOIN rg_transition t ON t.claim_id = e.claim_id
              GROUP BY e.relation_id) touched
        LEFT JOIN relation_evidence evidence ON evidence.relation_id = touched.relation_id
        LEFT JOIN claims ON claims.claim_id = evidence.claim_id
        GROUP BY touched.relation_id, touched.at
    ) fresh
    WHERE r.relation_id = fresh.relation_id
      AND (r.evidence_count IS DISTINCT FROM fresh.supports
           OR r.contradict_count IS DISTINCT FROM fresh.contradicts)
    """,
    # lifecycle._RECOUNT_OBSERVATIONS likewise
    """
    UPDATE observations o
    SET evidence_count = fresh.supports, contradict_count = fresh.contradicts,
        updated_at = fresh.at + interval '2 seconds'
    FROM (
        SELECT touched.observation_id, touched.at,
               count(DISTINCT evidence.doc_id) FILTER (
                   WHERE evidence.stance = 'supports' AND claims.is_current_testimony
               ) AS supports,
               count(DISTINCT evidence.doc_id) FILTER (
                   WHERE evidence.stance = 'contradicts'
                     AND claims.is_current_testimony
               ) AS contradicts
        FROM (SELECT e.observation_id, max(t.at) AS at
              FROM observation_evidence e
              JOIN rg_transition t ON t.claim_id = e.claim_id
              GROUP BY e.observation_id) touched
        LEFT JOIN observation_evidence evidence
          ON evidence.observation_id = touched.observation_id
        LEFT JOIN claims ON claims.claim_id = evidence.claim_id
        GROUP BY touched.observation_id, touched.at
    ) fresh
    WHERE o.observation_id = fresh.observation_id
      AND (o.evidence_count IS DISTINCT FROM fresh.supports
           OR o.contradict_count IS DISTINCT FROM fresh.contradicts)
    """,
    # lifecycle._SELECT_ZERO_RELATIONS, _INVALIDATE_RELATION and
    # _INSERT_RELATION_RETRACTION (no support_withdrawn reviews exist)
    """
    WITH touched AS (
        SELECT DISTINCT ON (e.relation_id) e.relation_id, t.at, t.reconciliation_id,
               t.archive
        FROM relation_evidence e JOIN rg_transition t ON t.claim_id = e.claim_id
        ORDER BY e.relation_id, t.at DESC
    ), closed AS (
        UPDATE relations r
        SET invalidated_at = touched.at + interval '3 seconds',
            updated_at = touched.at + interval '3 seconds'
        FROM touched
        WHERE r.deployment_id = :d AND r.relation_id = touched.relation_id
          AND r.evidence_count = 0 AND r.invalidated_at IS NULL
        RETURNING r.relation_id, r.invalidated_at, touched.reconciliation_id,
                  touched.archive
    )
    INSERT INTO relation_adjudications (adjudication_id, deployment_id, relation_id,
                                        outcome, method, features,
                                        adjudicator_version, decided_at)
    SELECT pg_temp.rg_id('adjudication', relation_id::text), :d, relation_id,
           'retracted_source_removal', 'exact',
           CASE WHEN archive
                THEN jsonb_build_object('reconciliation_id', reconciliation_id::text,
                                        'archive', true)
                ELSE jsonb_build_object('reconciliation_id', reconciliation_id::text)
           END,
           'reconcile-2026.07', invalidated_at
    FROM closed
    """,
    # lifecycle._SELECT_ZERO_OBSERVATIONS, _INVALIDATE_OBSERVATION and
    # _INSERT_OBSERVATION_RETRACTION
    """
    WITH touched AS (
        SELECT DISTINCT ON (e.observation_id) e.observation_id, t.at,
               t.reconciliation_id, t.archive
        FROM observation_evidence e JOIN rg_transition t ON t.claim_id = e.claim_id
        ORDER BY e.observation_id, t.at DESC
    ), closed AS (
        UPDATE observations o
        SET invalidated_at = touched.at + interval '3 seconds'
        FROM touched
        WHERE o.deployment_id = :d AND o.observation_id = touched.observation_id
          AND o.evidence_count = 0 AND o.invalidated_at IS NULL
        RETURNING o.observation_id, o.invalidated_at, touched.reconciliation_id,
                  touched.archive
    )
    INSERT INTO observation_adjudications (adjudication_id, deployment_id,
                                           observation_id, outcome, method, features,
                                           adjudicator_version, decided_at)
    SELECT pg_temp.rg_id('adjudication', observation_id::text), :d, observation_id,
           'retracted_source_removal', 'exact',
           CASE WHEN archive
                THEN jsonb_build_object('reconciliation_id', reconciliation_id::text,
                                        'archive', true)
                ELSE jsonb_build_object('reconciliation_id', reconciliation_id::text)
           END,
           'reconcile-2026.07', invalidated_at
    FROM closed
    """,
    # spine.forget._INSERT_RECORD for each forgotten lineage
    """
    INSERT INTO forgets (forget_id, deployment_id, doc_id, version_ids, content_hashes,
                         source_identity_hash, requested_at)
    SELECT pg_temp.rg_id('forget', ev.doc_id::text), :d, ev.doc_id,
           ARRAY(SELECT version_id FROM document_versions
                 WHERE deployment_id = :d AND doc_id = ev.doc_id ORDER BY version_id),
           ARRAY(SELECT DISTINCT content_hash FROM document_versions
                 WHERE deployment_id = :d AND doc_id = ev.doc_id ORDER BY content_hash),
           ev.identity_hash, ev.at
    FROM rg_event ev WHERE ev.kind = 'forget'
    """,
)

_SAMPLE = """
    WITH ordered AS (
        SELECT {key} AS id,
               row_number() OVER (ORDER BY {order}) - 1 AS r,
               count(*) OVER () AS total
        FROM {source}
    ), picked AS (
        SELECT id, (r * :v) / total + 1 AS vector_n
        FROM ordered WHERE (r * :v) % total < :v
    )
"""

_EMBEDDING_STATEMENTS = (
    (
        "claims",
        _SAMPLE.format(
            key="claim_id",
            order="ingested_at, claim_id",
            source="claims WHERE deployment_id = :d",
        )
        + """
        -- adapters.postgres_p1.upsert_claims
        UPDATE claims c SET
          embedding = pg_temp.rg_vector(picked.vector_n),
          embedding_model = :model,
          embedding_input_policy_version = :claim_policy,
          embedding_text_hash = pg_temp.rg_sha(c.claim_text)
        FROM picked WHERE c.claim_id = picked.id
        """,
    ),
    (
        "chunks",
        _SAMPLE.format(
            key="chunk_id",
            order="created_at, chunk_id",
            source="chunks WHERE deployment_id = :d",
        )
        + """
        -- adapters.postgres_p1.upsert_chunks with the E1 stamp's attestation
        UPDATE chunk_search s SET
          embedding = pg_temp.rg_vector(picked.vector_n),
          embedding_model = c.embedding_version,
          embedding_input_policy_version = c.policy_generation,
          embedding_text_hash = c.embedding_text_hash
        FROM picked JOIN chunks c ON c.chunk_id = picked.id
        WHERE s.deployment_id = :d AND s.chunk_id = picked.id
        """,
    ),
    (
        "facts",
        _SAMPLE.format(
            key="fact_id",
            order="ingested_at, fact_id",
            source="""(SELECT relation_id AS fact_id, ingested_at FROM relations
                       WHERE deployment_id = :d
                       UNION ALL
                       SELECT observation_id, ingested_at FROM observations
                       WHERE deployment_id = :d) facts""",
        )
        + """
        , relation_rows AS (
            -- adapters.postgres_p1.upsert_facts (relation)
            UPDATE relations r SET
              embedding = pg_temp.rg_vector(picked.vector_n),
              embedding_model = :model,
              embedding_input_policy_version = :fact_policy,
              embedding_text_hash = pg_temp.rg_sha(r.fact_label),
              updated_at = greatest(r.updated_at, r.ingested_at + interval '10 minutes')
            FROM picked WHERE r.relation_id = picked.id
            RETURNING r.relation_id
        ), observation_rows AS (
            -- adapters.postgres_p1.upsert_facts (observation)
            UPDATE observations o SET
              embedding = pg_temp.rg_vector(picked.vector_n),
              embedding_model = :model,
              embedding_input_policy_version = :fact_policy,
              embedding_text_hash = pg_temp.rg_sha(coalesce(o.obs_label, o.statement)),
              updated_at = greatest(o.updated_at, o.ingested_at + interval '10 minutes')
            FROM picked WHERE o.observation_id = picked.id
            RETURNING o.observation_id
        )
        SELECT (SELECT count(*) FROM relation_rows)
               + (SELECT count(*) FROM observation_rows)
        """,
    ),
)
