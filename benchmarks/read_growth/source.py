"""Set-based SQL that writes the fixture's source rows (D180 §8.2).

Each statement is one ``INSERT ... SELECT`` over ``generate_series`` or over
the plan tables built from it. Text is synthetic: fixed-width words and
numbers, so every character offset follows from arithmetic. Derived values
(counts, currency, labels, search projections) are written afterwards by
:mod:`benchmarks.read_growth.derive`.
"""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from benchmarks.read_growth.plan import AUTHOR_CYCLE
from benchmarks.read_growth.plan import AUTHORS
from benchmarks.read_growth.plan import CHAIN_NAMES
from benchmarks.read_growth.plan import CHUNK_SEPARATOR_LENGTH
from benchmarks.read_growth.plan import CLAIM_CYCLE
from benchmarks.read_growth.plan import CLAIM_LENGTH
from benchmarks.read_growth.plan import EARLY_SPAN_SECONDS
from benchmarks.read_growth.plan import EXTENSIONS
from benchmarks.read_growth.plan import FIRST_TAG_NAME
from benchmarks.read_growth.plan import HEAVIEST_CLAIMS
from benchmarks.read_growth.plan import HUB_NAME
from benchmarks.read_growth.plan import LATE_SPAN_SECONDS
from benchmarks.read_growth.plan import LATE_START
from benchmarks.read_growth.plan import MONTHS
from benchmarks.read_growth.plan import PAGE_CITATIONS
from benchmarks.read_growth.plan import PARTITIONED_TABLES
from benchmarks.read_growth.plan import PASSAGE_PREFIX_LENGTH
from benchmarks.read_growth.plan import PlanCounts
from benchmarks.read_growth.plan import PROJECTION_AT
from benchmarks.read_growth.plan import ROLE_DOCUMENTS
from benchmarks.read_growth.plan import ROLE_PREDICATE
from benchmarks.read_growth.plan import SEED
from benchmarks.read_growth.plan import SEGMENT_LENGTH
from benchmarks.read_growth.plan import START
from benchmarks.read_growth.plan import TAG_COUNT
from benchmarks.read_growth.plan import TYPICAL_CLAIMS
from benchmarks.read_growth.plan import WORDS
from rememberstack.core.chunker import chunker_version
from rememberstack.core.chunker import ChunkerParams
from rememberstack.core.document_metadata import family_for_mime
from rememberstack.core.document_metadata import INGEST_METADATA_MAPPING_VERSION
from rememberstack.core.document_metadata import normalize_address
from rememberstack.core.document_metadata import normalize_name
from rememberstack.core.fact_label import deterministic_fact_label
from rememberstack.spine.fact_adjudication import FACT_NORMALIZER_VERSION
from rememberstack.spine.resolver import RESOLVER_VERSION
from rememberstack.workers.e1 import E2_EXTRACTOR_VERSION


def prepare_session(*, connection: Connection) -> None:
    """Pin the session's clock zone and load settings; install the helpers.

    The helpers live in ``pg_temp``: they vanish with the session and leave
    the fixture database exactly as the migrations made it.
    """
    words = ",".join(f"'{word}'" for word in WORDS)
    statements = (
        "SET TIME ZONE 'UTC'",
        "SET work_mem = '256MB'",
        "SET maintenance_work_mem = '1GB'",
        # serial index builds: a parallel build sizes its shared memory to
        # maintenance_work_mem, more than a container's /dev/shm holds
        "SET max_parallel_maintenance_workers = 0",
        # a lost fixture is regenerated, never recovered
        "SET synchronous_commit = off",
        f"""CREATE FUNCTION pg_temp.rg_id(kind text, key text) RETURNS uuid
            LANGUAGE sql IMMUTABLE AS
            $$ SELECT md5('{SEED}:' || kind || ':' || key)::uuid $$""",
        f"""CREATE FUNCTION pg_temp.rg_hash(kind text, key text) RETURNS bytea
            LANGUAGE sql IMMUTABLE AS
            $$ SELECT decode(md5('{SEED}:words:' || kind || ':' || key), 'hex') $$""",
        f"""CREATE FUNCTION pg_temp.rg_w(h bytea, i int) RETURNS text
            LANGUAGE sql IMMUTABLE AS
            $$ SELECT (ARRAY[{words}])[1 + get_byte(h, i) % {len(WORDS)}] $$""",
        """CREATE FUNCTION pg_temp.rg_name(n int, idx int) RETURNS text
            LANGUAGE sql IMMUTABLE AS
            $$ SELECT initcap(pg_temp.rg_w(pg_temp.rg_hash('entity', n || '.' || idx), 0))
                      || ' ' ||
                      initcap(pg_temp.rg_w(pg_temp.rg_hash('entity', n || '.' || idx), 1))
                      || ' ' || lpad(n::text, 7, '0') || '.' || idx $$""",
        """CREATE FUNCTION pg_temp.rg_sha(value text) RETURNS text
            LANGUAGE sql IMMUTABLE AS
            $$ SELECT encode(sha256(convert_to(value, 'UTF8')), 'hex') $$""",
        """CREATE FUNCTION pg_temp.rg_vector(n bigint) RETURNS vector
            LANGUAGE sql IMMUTABLE AS
            $$ SELECT concat('[', n::float8 / (n + 10000), ',1',
                             repeat(',0', 1534), ']')::vector $$""",
    )
    for statement in statements:
        connection.execute(text(statement))


def create_partitions(*, connection: Connection) -> None:
    """Create the fixture calendar's monthly partitions before any row lands.

    pg_partman pre-makes partitions around the real current date only, so the
    fixture's fixed 2026 calendar could otherwise fall into the default
    partitions.
    """
    for table in PARTITIONED_TABLES:
        connection.execute(
            text(
                "SELECT public.create_partition_time("
                "CAST(:table AS text), CAST(:months AS timestamptz[]))"
            ),
            {"table": f"public.{table}", "months": list(MONTHS)},
        )


def write_plan(*, connection: Connection, counts: PlanCounts) -> None:
    """Build the per-document and per-version plan tables (temporary).

    Per live document the shapes follow §8.2's fan-out: claims cycle around a
    mean of 65; chunks, sections, mentions, entities and facts scale with the
    document's claims by the §8.2 ratios.
    """
    others = [(extension, mime) for extension, mime in EXTENSIONS if extension != ".md"]
    extensions = [extension for extension, _ in others]
    mimes = [mime for _, mime in others]
    connection.execute(
        text(
            """
            CREATE TEMP TABLE rg_doc AS
            WITH base AS (
                SELECT n,
                       CASE n WHEN 1 THEN :heaviest WHEN 2 THEN :typical
                            ELSE (CAST(:cycle AS int[]))[1 + n % 10] END AS k
                FROM generate_series(1, :size) AS n
            ), counts AS (
                SELECT n, k,
                       greatest(2, round(k * 11.75 / 65))::int AS c,
                       round(k * 149 / 65.0)::int AS m,
                       round(k * 42 / 65.0)::int AS es,
                       CASE WHEN n = 1 THEN 0 ELSE round(k * 7.5 / 65)::int END AS ea,
                       round(k * 76 / 65.0)::int AS o,
                       round(k * 13.3 / 65)::int AS r
                FROM base
            )
            SELECT n, pg_temp.rg_id('doc', n::text) AS doc_id, k, c,
                   greatest(1, round(c * 8.8 / 11.75))::int AS s, m, es, ea, o, r,
                   lag(es) OVER (ORDER BY n) AS prev_es,
                   CASE WHEN n <= :size - :late
                        THEN CAST(:start AS timestamptz)
                             + ((n - 1)::bigint * :early_span / (:size - :late))
                               * interval '1 second'
                        ELSE CAST(:late_start AS timestamptz)
                             + ((n - 1 - (:size - :late))::bigint * :late_span / :late)
                               * interval '1 second'
                   END AS t,
                   (CAST(:extensions AS text[]))[1 + n % :types] AS ext,
                   (CAST(:mimes AS text[]))[1 + n % :types] AS mime,
                   'active'::text AS state,
                   -- the typical document is a hub document too: its hub relation
                   -- starts the route from hub_entity to typical_entity
                   false AS superseded, n = 2 AS hub, false AS role_tags,
                   false AS hub_evidence, false AS markdown, NULL::text AS newer
            FROM counts
            """
        ),
        {
            "size": counts.size,
            "heaviest": HEAVIEST_CLAIMS,
            "typical": TYPICAL_CLAIMS,
            "cycle": list(CLAIM_CYCLE),
            "start": START,
            "late": counts.late,
            "late_start": LATE_START,
            "early_span": EARLY_SPAN_SECONDS,
            "late_span": LATE_SPAN_SECONDS,
            "extensions": extensions,
            "mimes": mimes,
            "types": len(others),
        },
    )
    connection.exec_driver_sql("ALTER TABLE rg_doc ADD PRIMARY KEY (n)")
    connection.execute(
        text(
            """
            UPDATE rg_doc d
            SET state = CASE WHEN p.r <= :archived THEN 'archived' ELSE 'forgotten' END
            FROM (
                SELECT n, row_number() OVER (
                    ORDER BY md5(:seed || ':state:' || n) COLLATE "C", n) AS r
                FROM rg_doc WHERE n > :role_documents
            ) p
            WHERE d.n = p.n AND p.r <= :archived + :forgotten
            """
        ),
        {
            "seed": SEED,
            "archived": counts.archived,
            "forgotten": counts.forgotten,
            "role_documents": ROLE_DOCUMENTS,
        },
    )
    for flag, count, value in (
        ("superseded", counts.superseded, "true"),
        ("hub", counts.hub, "true"),
        ("role_tags", counts.role_tags, "true"),
        ("hub_evidence", counts.hub_evidence, "true"),
        ("markdown", counts.markdown, "true"),
        ("newer", counts.failed, "'failed'"),
        ("newer", counts.converting, "'converting'"),
    ):
        unset = "newer IS NULL" if flag == "newer" else f"NOT {flag}"
        connection.execute(
            text(
                f"""
                UPDATE rg_doc SET {flag} = {value}
                WHERE n IN (
                    SELECT n FROM rg_doc
                    WHERE state = 'active' AND n > :role_documents AND {unset}
                    ORDER BY md5(:seed || ':' || :salt || ':' || n) COLLATE "C", n
                    LIMIT :count
                )
                """
            ),
            {
                "seed": SEED,
                "salt": f"{flag}-{value}",
                "count": count,
                "role_documents": ROLE_DOCUMENTS,
            },
        )
    connection.exec_driver_sql(
        "UPDATE rg_doc SET ext = '.md', mime = 'text/markdown' WHERE markdown"
    )
    connection.exec_driver_sql(
        """
        CREATE TEMP TABLE rg_ver AS
        SELECT d.n, d.doc_id, v.vno, v.kind,
               pg_temp.rg_id('version', d.n || '.' || v.vno) AS version_id,
               CASE WHEN v.k > 0
                    THEN pg_temp.rg_id('representation', d.n || '.' || v.vno) END
                 AS representation_id,
               CASE WHEN v.k > 0
                    THEN pg_temp.rg_id('structure', d.n || '.' || v.vno) END
                 AS structure_id,
               d.t + v.delay AS ingested_at, v.k, v.c, v.s,
               pg_temp.rg_sha('content:' || d.n || '.' || v.vno) AS content_hash
        FROM rg_doc d
        CROSS JOIN LATERAL (
            SELECT 1 AS vno, 'superseded' AS kind, interval '0' AS delay,
                   4 AS k, 2 AS c, 1 AS s
            WHERE d.superseded
            UNION ALL
            SELECT CASE WHEN d.superseded THEN 2 ELSE 1 END, 'current',
                   CASE WHEN d.superseded THEN interval '1 day' ELSE interval '0' END,
                   d.k, d.c, d.s
            UNION ALL
            SELECT CASE WHEN d.superseded THEN 3 ELSE 2 END, d.newer,
                   interval '2 days', 0, 0, 0
            WHERE d.newer IS NOT NULL
        ) v
        """
    )
    connection.exec_driver_sql("ALTER TABLE rg_ver ADD PRIMARY KEY (n, vno)")
    connection.exec_driver_sql("ANALYZE rg_doc")
    connection.exec_driver_sql("ANALYZE rg_ver")


def write_lineages(*, connection: Connection, deployment_id: UUID) -> None:
    """Write documents, versions with their metadata and authors, representations,
    keyed sections, chunks and claims.

    Chunk ``i`` of a version with ``k`` claims in ``c`` chunks holds the claims
    with ``floor(j * c / k) = i``; its section is ``floor(i * s / c)``. The
    chunk body is a passage prefix followed by each claim and a filler
    sentence, so a claim's offsets follow from its position.
    """
    mimes = [mime for _, mime in EXTENSIONS]
    params = {
        "d": deployment_id,
        "mimes": mimes,
        "families": [family_for_mime(mime=mime) for mime in mimes],
        "mapping_version": INGEST_METADATA_MAPPING_VERSION,
        "authors": json.dumps(
            [
                {
                    "slot": slot,
                    "display_name": name,
                    "address": address,
                    "normalized_name": normalize_name(value=name),
                    "normalized_address": normalize_address(value=address),
                }
                for slot, (name, address) in enumerate(AUTHORS)
            ]
        ),
        "author_cycle": AUTHOR_CYCLE,
        "start": START,
        "prefix": PASSAGE_PREFIX_LENGTH,
        "segment": SEGMENT_LENGTH,
        "separator": PASSAGE_PREFIX_LENGTH + CHUNK_SEPARATOR_LENGTH,
        "claim_length": CLAIM_LENGTH,
    }
    connection.execute(
        text(
            """
            CREATE TEMP TABLE rg_claim AS
            SELECT v.n, v.vno, v.doc_id, v.version_id, j, x.i,
                   (x.i * v.s) / v.c AS q,
                   pg_temp.rg_id('claim', v.n || '.' || v.vno || '.' || j) AS claim_id,
                   pg_temp.rg_id('chunk', v.n || '.' || v.vno || '.' || x.i) AS chunk_id,
                   pg_temp.rg_id('section', v.n || '.' || v.vno || '.' || ((x.i * v.s) / v.c))
                     AS section_id,
                   :separator * x.i + :segment * x.f + :prefix + 1
                     + :segment * (j - x.f) AS char_start,
                   format('%s %s-%s %s %s %s %s %s %s %s %s.',
                          CASE v.kind WHEN 'superseded' THEN 'Prior' ELSE 'Claim' END,
                          lpad(v.n::text, 7, '0'), lpad(j::text, 3, '0'),
                          pg_temp.rg_w(x.h, 0), pg_temp.rg_w(x.h, 1),
                          pg_temp.rg_w(x.h, 2), pg_temp.rg_w(x.h, 3),
                          pg_temp.rg_w(x.h, 4), pg_temp.rg_w(x.h, 5),
                          pg_temp.rg_w(x.h, 6), pg_temp.rg_w(x.h, 7)) AS claim_text,
                   format('%s %s %s %s %s %s %s %s.',
                          pg_temp.rg_w(x.h, 8), pg_temp.rg_w(x.h, 9),
                          pg_temp.rg_w(x.h, 10), pg_temp.rg_w(x.h, 11),
                          pg_temp.rg_w(x.h, 12), pg_temp.rg_w(x.h, 13),
                          pg_temp.rg_w(x.h, 14), pg_temp.rg_w(x.h, 15)) AS filler,
                   v.ingested_at AS asserted_at,
                   v.ingested_at + interval '1 hour' AS ingested_at,
                   v.ingested_at + interval '30 minutes' AS chunk_created_at,
                   -- a hub document's first claim (its hub relation's evidence)
                   -- holds open from the calendar start (code 10), so every hub
                   -- relation is valid at every instant a time-scoped lookup names
                   CASE WHEN d.hub AND j = 0 THEN 10 ELSE j % 10 END AS validity
            FROM rg_ver v
            JOIN rg_doc d ON d.n = v.n
            CROSS JOIN LATERAL generate_series(0, v.k - 1) AS j
            CROSS JOIN LATERAL (
                SELECT (j * v.c) / v.k AS i,
                       (((j * v.c) / v.k) * v.k + v.c - 1) / v.c AS f,
                       pg_temp.rg_hash('claim', v.n || '.' || v.vno || '.' || j) AS h
            ) x
            WHERE v.k > 0
            """
        ),
        params,
    )
    connection.execute(
        text(
            """
        CREATE TEMP TABLE rg_chunk AS
        SELECT n, vno, doc_id, version_id, i, q, chunk_id, section_id,
               min(char_start) - :prefix - 1 AS char_start,
               format('Passage %s-%s:', lpad(n::text, 7, '0'), lpad(i::text, 3, '0'))
                 || string_agg(' ' || claim_text || ' ' || filler, '' ORDER BY j)
                 AS body,
               min(chunk_created_at) AS created_at
        FROM rg_claim
        GROUP BY n, vno, doc_id, version_id, i, q, chunk_id, section_id
        """
        ),
        params,
    )
    connection.exec_driver_sql("ALTER TABLE rg_chunk ADD PRIMARY KEY (chunk_id)")
    connection.exec_driver_sql("ANALYZE rg_claim")
    connection.exec_driver_sql("ANALYZE rg_chunk")
    for statement in _LINEAGE_STATEMENTS:
        connection.execute(text(statement), params)
    connection.execute(
        text(_INSERT_CHUNKS),
        {**params, "chunker_version": chunker_version(params=ChunkerParams())},
    )
    connection.execute(
        text(_INSERT_CLAIMS), {**params, "extractor_version": E2_EXTRACTOR_VERSION}
    )
    connection.execute(text(_INSERT_CHUNK_CLAIMS), params)


def write_tags(*, connection: Connection, deployment_id: UUID) -> None:
    """Sixty tags; two assignments per document (the role set gets tags 1 and 2).

    The first role tag carries the documentation examples' tag name.
    """
    connection.execute(
        text(
            """
            INSERT INTO tags (deployment_id, tag_id, name, description,
                              created_at, updated_at)
            SELECT :d, pg_temp.rg_id('tag', i::text),
                   CASE WHEN i = 1 THEN :first_tag
                        ELSE 'Synthetic tag ' || lpad(i::text, 2, '0') || ' '
                             || pg_temp.rg_w(pg_temp.rg_hash('tag', i::text), 0)
                   END,
                   'A synthetic read-growth fixture tag.', :start, :start
            FROM generate_series(1, :tags) AS i
            """
        ),
        {
            "d": deployment_id,
            "tags": TAG_COUNT,
            "start": START,
            "first_tag": FIRST_TAG_NAME,
        },
    )
    connection.execute(
        text(
            """
            INSERT INTO document_tags (deployment_id, doc_id, tag_id, assigned_at)
            SELECT :d, d.doc_id, pg_temp.rg_id('tag', tag::text),
                   d.t + interval '30 minutes'
            FROM rg_doc d
            CROSS JOIN LATERAL unnest(
                CASE WHEN d.role_tags THEN ARRAY[1, 2]
                     ELSE ARRAY[3 + d.n % (:tags - 2), 3 + (d.n + :half) % (:tags - 2)]
                END
            ) AS tag
            """
        ),
        {"d": deployment_id, "tags": TAG_COUNT, "half": (TAG_COUNT - 2) // 2},
    )


def write_entities(*, connection: Connection, deployment_id: UUID) -> None:
    """Mentions, resolution decisions, entities, aliases and merge events.

    Each current version mentions its own entities: survivors, then the
    entities it absorbs into the previous document's survivors (about 18
    merges per 100 survivors). A hub document's first mention is the hub.
    The ``merged_entity`` chain merges into the hub before any document.
    """
    params = {
        "d": deployment_id,
        "start": START,
        "hub_name": HUB_NAME,
        "chain_names": list(CHAIN_NAMES),
        "resolver_version": RESOLVER_VERSION,
    }
    for statement in _ENTITY_STATEMENTS:
        connection.execute(text(statement), params)


def write_facts(
    *, connection: Connection, deployment_id: UUID, predicates: tuple[str, ...]
) -> None:
    """Register the predicates, then write relations, observations and evidence.

    Fact ``t`` of a document rests on claim ``t mod k`` of its current version
    and takes that claim's validity window. A hub document's first relation
    is ``hub_entity`` under the role predicate; ``hub_observation`` rests on
    claim 0 of the hub-evidence documents.
    """
    connection.execute(
        text(_INSERT_OTHER_PREDICATES),
        {"d": deployment_id, "predicates": list(predicates), "start": START},
    )
    connection.exec_driver_sql(
        "CREATE TEMP TABLE rg_predicate (rank int PRIMARY KEY, predicate text, surface text)"
    )
    connection.execute(
        text(
            "INSERT INTO rg_predicate SELECT rank - 1, predicate, surface "
            "FROM unnest(CAST(:predicates AS text[]), CAST(:surfaces AS text[])) "
            "WITH ORDINALITY AS p(predicate, surface, rank)"
        ),
        {
            "predicates": list(predicates),
            "surfaces": [
                deterministic_fact_label(
                    subject="", predicate=predicate, object_name=""
                )[1:-1]
                for predicate in predicates
            ],
        },
    )
    params = {
        "d": deployment_id,
        "normalizer_version": FACT_NORMALIZER_VERSION,
        "role_predicate": ROLE_PREDICATE,
        "hub_statement": f"{HUB_NAME} is referenced across the synthetic corpus.",
    }
    for statement in _FACT_STATEMENTS:
        connection.execute(text(statement), params)


def write_citations(*, connection: Connection, deployment_id: UUID) -> None:
    """One supplied reference, heaviest to typical document, and one compiled page.

    The reference sits in an active supplied generation of the heaviest
    document's current version and leaves the section that holds the role
    chunk; the page cites the first hub documents.
    """
    params = {
        "d": deployment_id,
        "page_summary": f"What the synthetic corpus says about {HUB_NAME}.",
        "compiled_at": PROJECTION_AT,
        "page_citations": PAGE_CITATIONS,
    }
    for statement in _CITATION_STATEMENTS:
        connection.execute(text(statement), params)


_CITATION_STATEMENTS = (
    """
    INSERT INTO document_reference_generations (
        generation_id, deployment_id, doc_id, version_id, origin, input_hash,
        request_seq, artifact_uri, item_count, status, created_at, activated_at)
    SELECT pg_temp.rg_id('reference-generation', '1'), :d, v.doc_id, v.version_id,
           'supplied', pg_temp.rg_sha('references:' || v.version_id), 1,
           's3://read-growth-artifacts/' || v.version_id || '/references.ndjson', 1,
           'active', v.ingested_at + interval '20 minutes',
           v.ingested_at + interval '20 minutes'
    FROM rg_ver v WHERE v.n = 1 AND v.kind = 'current'
    """,
    """
    INSERT INTO document_crossrefs (
        crossref_id, deployment_id, from_doc_id, from_version_id, generation_id,
        from_section_key, kind, origin, to_source_kind, to_source_ref, binding,
        to_doc_id, resolved, raw_citation, context, created_at)
    SELECT pg_temp.rg_id('crossref', '1'), :d, v.doc_id, v.version_id,
           pg_temp.rg_id('reference-generation', '1'), s.section_key, 'refers_to',
           'supplied', t.source_kind, t.source_ref, 'floating', t.doc_id, true,
           t.title, 'See ' || t.title || '.', v.ingested_at + interval '20 minutes'
    FROM rg_ver v
    JOIN document_sections s
      ON s.section_id = pg_temp.rg_id('section', v.n || '.' || v.vno || '.0')
    JOIN documents t ON t.deployment_id = :d AND t.doc_id = pg_temp.rg_id('doc', '2')
    WHERE v.n = 1 AND v.kind = 'current'
    """,
    """
    INSERT INTO knowledge_artifacts (artifact_id, deployment_id, layer, page_kind,
                                     git_path, kind, page_summary, content_hash,
                                     inputs_hash, writer_version, last_compiled_at,
                                     status)
    VALUES (pg_temp.rg_id('artifact', 'hub'), :d, 'K2', 'compiled',
            'entities/invoice-exporter.md', 'entity', :page_summary,
            pg_temp.rg_sha('page:hub'), pg_temp.rg_sha('inputs:hub'), 'synthetic-1',
            :compiled_at, 'active')
    """,
    """
    INSERT INTO knowledge_artifact_evidence (evidence_link_id, deployment_id,
                                             artifact_id, doc_id, role)
    SELECT pg_temp.rg_id('page-evidence', n::text), :d,
           pg_temp.rg_id('artifact', 'hub'), doc_id, 'cites'
    FROM rg_doc WHERE hub
    ORDER BY n
    LIMIT :page_citations
    """,
)

_LINEAGE_STATEMENTS = (
    """
    INSERT INTO content_objects (deployment_id, content_hash, mime, byte_size,
                                 raw_uri, first_seen_at)
    SELECT :d, v.content_hash, d.mime, 4096 + v.n,
           's3://read-growth-raw/' || v.content_hash, v.ingested_at
    FROM rg_ver v JOIN rg_doc d USING (n)
    """,
    """
    INSERT INTO documents (doc_id, deployment_id, source_kind, source_ref,
                           source_uri, title, first_seen_at)
    SELECT d.doc_id, :d, 'upload', v.content_hash,
           'upload://read-growth/' || lpad(d.n::text, 7, '0') || d.ext,
           'Synthetic document ' || lpad(d.n::text, 7, '0') || ' '
             || initcap(pg_temp.rg_w(pg_temp.rg_hash('doc', d.n::text), 0)) || d.ext,
           d.t
    FROM rg_doc d JOIN rg_ver v ON v.n = d.n AND v.vno = 1
    """,
    """
    INSERT INTO document_versions (version_id, deployment_id, doc_id, content_hash,
                                   version_no, published_at, source_modified_at,
                                   language, status, error, ingested_at, superseded_at)
    SELECT v.version_id, :d, v.doc_id, v.content_hash, v.vno,
           date_trunc('day', v.ingested_at), v.ingested_at, 'en',
           CASE v.kind WHEN 'failed' THEN 'failed' WHEN 'converting' THEN 'converting'
                ELSE 'ready' END::document_status,
           CASE v.kind WHEN 'failed' THEN 'synthetic conversion failure' END,
           v.ingested_at,
           CASE v.kind WHEN 'superseded' THEN v.ingested_at + interval '1 day' END
    FROM rg_ver v
    """,
    """
    INSERT INTO document_metadata (deployment_id, version_id, doc_id, family, file_name,
                                   created_at, modified_at, metadata_mapping_version)
    SELECT :d, v.version_id, v.doc_id, f.family, lpad(d.n::text, 7, '0') || d.ext,
           date_trunc('day', d.t), v.ingested_at, :mapping_version
    FROM rg_ver v
    JOIN rg_doc d ON d.n = v.n
    JOIN unnest(CAST(:mimes AS text[]), CAST(:families AS text[])) AS f(mime, family)
      ON f.mime = d.mime
    WHERE v.k > 0
    ORDER BY v.version_id
    """,
    """
    INSERT INTO document_people (deployment_id, version_id, role, ordinal, display_name,
                                 address, normalized_name, normalized_address,
                                 provenance)
    SELECT :d, v.version_id, 'author', 0, a.display_name, a.address,
           a.normalized_name, a.normalized_address, 'source'
    FROM rg_ver v
    JOIN jsonb_to_recordset(CAST(:authors AS jsonb)) AS a(
        slot int, display_name text, address text, normalized_name text,
        normalized_address text) ON a.slot = v.n % :author_cycle
    WHERE v.k > 0
    ORDER BY v.version_id
    """,
    """
    INSERT INTO document_representations (representation_id, deployment_id, version_id,
                                          route, converter_name, converter_version,
                                          blockizer_version, structurer_name,
                                          structurer_version, markdown_uri, blocks_uri,
                                          status, created_at)
    SELECT v.representation_id, :d, v.version_id, 'digital', 'read-growth', 'synthetic-1',
           'synthetic-1', 'read-growth', 'synthetic-1',
           's3://read-growth-artifacts/' || v.version_id || '/document.md',
           's3://read-growth-artifacts/' || v.version_id || '/blocks.json',
           'ready', v.ingested_at + interval '10 minutes'
    FROM rg_ver v WHERE v.representation_id IS NOT NULL
    """,
    """
    INSERT INTO document_structure_generations (
        structure_generation_id, deployment_id, doc_id, version_id, representation_id,
        skeleton_version, skeleton_hash, skeleton_producer_family, roles_version,
        route_tag, candidate_skeleton_hash, stats_version, stats, created_at)
    SELECT v.structure_id, :d, v.doc_id, v.version_id, v.representation_id,
           'synthetic-1', md5(v.structure_id::text), 'deterministic', 'synthetic-1',
           'parser', md5(v.structure_id::text), 'synthetic-1', '{}'::jsonb,
           v.ingested_at + interval '15 minutes'
    FROM rg_ver v WHERE v.structure_id IS NOT NULL
    """,
    """
    INSERT INTO document_sections (section_id, deployment_id, doc_id, version_id,
                                   representation_id, node_path, block_start, block_end,
                                   role, char_start, char_end, ordinal,
                                   structure_generation_id, section_key,
                                   own_content_hash, subtree_content_hash)
    SELECT c.section_id, :d, c.doc_id, c.version_id, v.representation_id, c.q::text,
           min(c.i), max(c.i), 'body', min(c.char_start),
           max(c.char_start + length(c.body)), c.q, v.structure_id,
           'part-' || c.q, pg_temp.rg_sha('section:' || c.section_id),
           pg_temp.rg_sha('section:' || c.section_id)
    FROM rg_chunk c JOIN rg_ver v ON v.n = c.n AND v.vno = c.vno
    GROUP BY c.section_id, c.doc_id, c.version_id, v.representation_id, c.q,
             v.structure_id
    """,
    """
    UPDATE document_representations r
    SET current_structure_generation_id = v.structure_id
    FROM rg_ver v WHERE r.representation_id = v.representation_id
    """,
    """
    UPDATE document_versions dv SET current_representation_id = v.representation_id
    FROM rg_ver v
    WHERE dv.version_id = v.version_id AND v.representation_id IS NOT NULL
    """,
    """
    UPDATE documents doc
    SET current_version_id = v.version_id,
        archived_at = CASE d.state WHEN 'archived' THEN d.t + interval '3 days' END,
        archived_by = CASE d.state WHEN 'archived' THEN 'caller' END,
        deleted_at = CASE d.state WHEN 'forgotten' THEN d.t + interval '2 days' END
    FROM rg_doc d JOIN rg_ver v ON v.n = d.n AND v.kind = 'current'
    WHERE doc.doc_id = d.doc_id
    """,
    """
    UPDATE document_versions dv SET deleted_at = d.t + interval '2 days'
    FROM rg_doc d WHERE dv.doc_id = d.doc_id AND d.state = 'forgotten'
    """,
)

_INSERT_CHUNKS = """
    INSERT INTO chunks (chunk_id, deployment_id, doc_id, version_id, representation_id,
                        section_id, ordinal, block_start, block_end, chunk_content_hash,
                        extraction_input_hash, char_start, char_end, token_count,
                        chunker_version, created_at)
    SELECT c.chunk_id, :d, c.doc_id, c.version_id, v.representation_id, c.section_id,
           c.i, c.i, c.i, pg_temp.rg_sha(c.body), pg_temp.rg_sha('extract:' || c.body),
           c.char_start, c.char_start + length(c.body), (length(c.body) + 3) / 4,
           :chunker_version, c.created_at
    FROM rg_chunk c JOIN rg_ver v ON v.n = c.n AND v.vno = c.vno
    ORDER BY c.chunk_id
"""

_INSERT_CLAIMS = """
    INSERT INTO claims (claim_id, deployment_id, doc_id, chunk_id, section_id,
                        claim_text, source_span, char_start, char_end, anchor_ok,
                        window_membership_ok, asserted_at, claim_valid_from,
                        claim_valid_until, claim_valid_precision, extractor_version,
                        ingested_at)
    SELECT claim_id, :d, doc_id, chunk_id, section_id, claim_text, claim_text,
           char_start, char_start + :claim_length, true, true, asserted_at,
           CASE validity WHEN 6 THEN NULL WHEN 10 THEN CAST(:start AS timestamptz)
                ELSE date_trunc('day', asserted_at) END,
           CASE WHEN validity = 3 THEN date_trunc('day', asserted_at) + interval '1 day'
           END,
           CASE validity WHEN 3 THEN 'day' WHEN 6 THEN 'unknown' ELSE 'open'
           END::claim_valid_precision,
           :extractor_version, ingested_at
    FROM rg_claim
    ORDER BY claim_id
"""

_INSERT_CHUNK_CLAIMS = """
    INSERT INTO chunk_claims (deployment_id, chunk_id, claim_id, created_at,
                              evidence_spans)
    SELECT :d, chunk_id, claim_id, ingested_at,
           jsonb_build_array(jsonb_build_object(
               'char_start', char_start, 'char_end', char_start + :claim_length))
    FROM rg_claim
    ORDER BY chunk_id, claim_id
"""

_ENTITY_STATEMENTS = (
    """
    CREATE TEMP TABLE rg_mention AS
    SELECT d.n, q, d.doc_id,
           pg_temp.rg_id('mention', d.n || '.' || q) AS mention_id,
           CASE WHEN d.hub AND q = 0 THEN pg_temp.rg_id('entity', 'hub')
                ELSE pg_temp.rg_id('entity', d.n || '.' || x.idx) END AS entity_id,
           CASE WHEN d.hub AND q = 0 THEN CAST(:hub_name AS text)
                ELSE pg_temp.rg_name(d.n, x.idx) END AS name,
           pg_temp.rg_id('claim', d.n || '.' || v.vno || '.' || x.j) AS claim_id,
           pg_temp.rg_id('chunk', d.n || '.' || v.vno || '.' || (x.j * d.c / d.k))
             AS chunk_id,
           v.ingested_at + interval '90 minutes' + q * interval '1 millisecond' AS at
    FROM rg_doc d
    JOIN rg_ver v ON v.n = d.n AND v.kind = 'current'
    CROSS JOIN LATERAL generate_series(0, d.m - 1) AS q
    CROSS JOIN LATERAL (SELECT (q * d.k) / d.m AS j, q % (d.es + d.ea) AS idx) x
    """,
    """
    INSERT INTO mentions (mention_id, deployment_id, surface_form, normalized_lemma,
                          canonical_name_form, claim_id, chunk_id, doc_id, language,
                          created_at)
    SELECT mention_id, :d, name, lower(name), name, claim_id, chunk_id, doc_id, 'en', at
    FROM rg_mention
    ORDER BY mention_id
    """,
    """
    INSERT INTO resolution_decisions (decision_id, deployment_id, mention_id, entity_id,
                                      method, confidence, resolver_version, decided_at)
    SELECT pg_temp.rg_id('decision', n || '.' || q), :d, mention_id, entity_id, 'T0',
           1.0, :resolver_version, at
    FROM rg_mention
    ORDER BY 1
    """,
    """
    CREATE TEMP TABLE rg_entity AS
    SELECT pg_temp.rg_id('entity', d.n || '.' || idx) AS entity_id,
           pg_temp.rg_name(d.n, idx) AS name,
           idx < d.es AND idx % 10 = 0 AS short_alias,
           CASE WHEN idx >= d.es
                -- the previous document's last survivors absorb, so its first
                -- ones (the hub route's entities) stay in one document
                THEN pg_temp.rg_id('entity', (d.n - 1) || '.'
                                   || (d.prev_es - 1 - (idx - d.es) % d.prev_es))
           END AS survivor_id,
           CASE WHEN idx >= d.es
                THEN pg_temp.rg_id('merge', d.n || '.' || (idx - d.es)) END AS merge_id,
           v.ingested_at + interval '3 hours'
             + (idx - d.es) * interval '1 millisecond' AS merged_at,
           pg_temp.rg_w(pg_temp.rg_hash('entity', d.n || '.' || idx), 0) || ' '
             || lpad(d.n::text, 7, '0') || '.' || idx AS short_name
    FROM rg_doc d
    JOIN rg_ver v ON v.n = d.n AND v.kind = 'current'
    CROSS JOIN LATERAL generate_series(0, d.es + d.ea - 1) AS idx
    UNION ALL
    SELECT pg_temp.rg_id('entity', 'hub'), CAST(:hub_name AS text), false, NULL, NULL,
           NULL, NULL
    UNION ALL
    SELECT pg_temp.rg_id('entity', 'chain.' || position), name, false,
           CASE WHEN position < 3
                THEN pg_temp.rg_id('entity', 'chain.' || (position + 1))
                ELSE pg_temp.rg_id('entity', 'hub') END,
           pg_temp.rg_id('merge', 'chain.' || position),
           CAST(:start AS timestamptz) + position * interval '1 second', NULL
    FROM unnest(CAST(:chain_names AS text[])) WITH ORDINALITY AS chain(name, position)
    """,
    "ALTER TABLE rg_entity ADD PRIMARY KEY (entity_id)",
    """
    INSERT INTO entities (entity_id, deployment_id, canonical_name, normalized_name,
                          status, merged_into, created_at, updated_at)
    SELECT e.entity_id, :d, e.name, lower(e.name),
           CASE WHEN e.survivor_id IS NULL THEN 'active' ELSE 'merged'
           END::entity_status,
           e.survivor_id, coalesce(first.at, :start), coalesce(first.at, :start)
    FROM rg_entity e
    LEFT JOIN (SELECT entity_id, min(at) AS at FROM rg_mention GROUP BY entity_id) first
      USING (entity_id)
    ORDER BY e.entity_id
    """,
    """
    INSERT INTO aliases (alias_id, deployment_id, entity_id, alias_text,
                         normalized_lemma, provenance, first_seen, last_seen)
    SELECT pg_temp.rg_id('alias', e.entity_id || ':' || a.provenance || ':' || a.alias),
           :d, e.entity_id, a.alias, lower(a.alias), a.provenance::alias_provenance,
           x.created_at, x.created_at
    FROM rg_entity e
    JOIN entities x ON x.entity_id = e.entity_id
    CROSS JOIN LATERAL (
        SELECT 'llm_canonical' AS provenance, e.name AS alias
        UNION ALL SELECT 'source', e.name
        UNION ALL SELECT 'source', e.short_name WHERE e.short_alias
    ) a
    ORDER BY 1
    """,
    """
    INSERT INTO merge_events (merge_id, deployment_id, survivor_id, absorbed_id,
                              trigger_lemmas, evidence, blast_radius,
                              pre_merge_membership_snapshot, decided_by, decided_at)
    WITH pairs AS (
        SELECT merge_id, merged_at, survivor_id AS entity_id FROM rg_entity
        WHERE merge_id IS NOT NULL
        UNION ALL
        SELECT merge_id, merged_at, entity_id FROM rg_entity WHERE merge_id IS NOT NULL
    ), members AS (
        -- the merge's membership snapshot: live decisions of both entities
        -- at the merge instant, as identity_merges._SNAPSHOT_MEMBERSHIP reads
        SELECT p.merge_id, p.entity_id,
               coalesce(jsonb_agg(rd.mention_id::text ORDER BY rd.decided_at,
                                  rd.mention_id)
                        FILTER (WHERE rd.mention_id IS NOT NULL), '[]'::jsonb)
                 AS mentions
        FROM pairs p
        LEFT JOIN resolution_decisions rd
          ON rd.deployment_id = :d AND rd.entity_id = p.entity_id
         AND rd.superseded_by IS NULL AND rd.decided_at < p.merged_at
        GROUP BY p.merge_id, p.entity_id
    )
    SELECT e.merge_id, :d, e.survivor_id, e.entity_id, ARRAY[lower(e.name)],
           jsonb_build_object('source', 'read-growth'), 1,
           jsonb_build_object('mentions_by_entity', jsonb_build_object(
               e.survivor_id::text, survivor.mentions,
               e.entity_id::text, absorbed.mentions)),
           'auto', e.merged_at
    FROM rg_entity e
    JOIN members survivor ON survivor.merge_id = e.merge_id
     AND survivor.entity_id = e.survivor_id
    JOIN members absorbed ON absorbed.merge_id = e.merge_id
     AND absorbed.entity_id = e.entity_id
    WHERE e.merge_id IS NOT NULL
    ORDER BY e.merge_id
    """,
)

_INSERT_OTHER_PREDICATES = """
    -- fact_catalog._INSERT_OTHER_PREDICATE's row, for every planned predicate
    -- the deployment's core manifest does not already hold
    INSERT INTO predicates (deployment_id, predicate, parent_predicate, description,
                            tier, created_at)
    SELECT :d, p.predicate, 'related_to',
           'normalizer-emitted other: escape value (D5 funnel; promote on demand)',
           'other', :start
    FROM unnest(CAST(:predicates AS text[])) AS p(predicate)
    WHERE NOT EXISTS (SELECT 1 FROM predicates x
                      WHERE x.deployment_id = :d AND x.predicate = p.predicate)
"""

_FACT_STATEMENTS = (
    """
    CREATE TEMP TABLE rg_fact AS
    SELECT 'relation'::text AS kind, d.n, ft AS t,
           pg_temp.rg_id('relation', d.n || '.' || ft) AS fact_id,
           CASE WHEN x.hub THEN pg_temp.rg_id('entity', 'hub')
                ELSE pg_temp.rg_id('entity', d.n || '.' || (ft % d.es)) END AS subject_id,
           CASE WHEN x.hub THEN :role_predicate ELSE p.predicate END AS predicate,
           pg_temp.rg_id('entity', d.n || '.' || CASE WHEN x.hub THEN 1
                                                      ELSE (ft + 1) % d.es END)
             AS object_id,
           NULL::text AS statement, d.doc_id, v.vno, x.j, v.ingested_at
    FROM rg_doc d
    JOIN rg_ver v ON v.n = d.n AND v.kind = 'current'
    CROSS JOIN LATERAL generate_series(0, d.r - 1) AS ft
    CROSS JOIN LATERAL (
        SELECT d.hub AND ft = 0 AS hub,
               CASE WHEN d.hub AND ft = 0 THEN 0 ELSE ft % d.k END AS j,
               get_byte(pg_temp.rg_hash('rank', d.n || '.' || ft), 0) * 256
                 + get_byte(pg_temp.rg_hash('rank', d.n || '.' || ft), 1) AS u
    ) x
    -- a skewed predicate draw: rank floor(100 u^3) of 100, so the role
    -- predicate (rank 0) is the commonest
    JOIN rg_predicate p
      ON p.rank = ((x.u::bigint * x.u * x.u * 100) >> 48)::int
    UNION ALL
    SELECT 'observation', d.n, ft,
           pg_temp.rg_id('observation', d.n || '.' || ft),
           pg_temp.rg_id('entity', d.n || '.' || (ft % d.es)), NULL, NULL,
           format('%s %s %s %s %s.', pg_temp.rg_name(d.n, ft % d.es),
                  pg_temp.rg_w(h, 0), pg_temp.rg_w(h, 1), pg_temp.rg_w(h, 2),
                  pg_temp.rg_w(h, 3)),
           d.doc_id, v.vno, ft % d.k, v.ingested_at
    FROM rg_doc d
    JOIN rg_ver v ON v.n = d.n AND v.kind = 'current'
    CROSS JOIN LATERAL generate_series(0, d.o - 1) AS ft
    CROSS JOIN LATERAL (
        SELECT pg_temp.rg_hash('observation', d.n || '.' || ft) AS h
    ) x
    """,
    """
    INSERT INTO relations (relation_id, deployment_id, subject_entity_id, predicate,
                           object_entity_id, valid_from, valid_until, valid_precision,
                           window_claim_ids, ingested_at, normalizer_version,
                           created_at, updated_at)
    SELECT f.fact_id, :d, f.subject_id, f.predicate, f.object_id,
           c.claim_valid_from, c.claim_valid_until, c.claim_valid_precision,
           CASE WHEN c.claim_valid_precision = 'unknown' THEN '{}'::uuid[]
                ELSE ARRAY[c.claim_id] END,
           f.ingested_at + interval '2 hours', :normalizer_version,
           f.ingested_at + interval '2 hours', f.ingested_at + interval '2 hours'
    FROM rg_fact f
    JOIN claims c
      ON c.claim_id = pg_temp.rg_id('claim', f.n || '.' || f.vno || '.' || f.j)
    WHERE f.kind = 'relation'
    ORDER BY f.fact_id
    """,
    """
    INSERT INTO observations (observation_id, deployment_id, subject_entity_id,
                              statement, valid_from, valid_until, valid_precision,
                              window_claim_ids, ingested_at, normalizer_version,
                              created_at, updated_at)
    SELECT f.fact_id, :d, f.subject_id, f.statement,
           c.claim_valid_from, c.claim_valid_until, c.claim_valid_precision,
           CASE WHEN c.claim_valid_precision = 'unknown' THEN '{}'::uuid[]
                ELSE ARRAY[c.claim_id] END,
           f.ingested_at + interval '2 hours', :normalizer_version,
           f.ingested_at + interval '2 hours', f.ingested_at + interval '2 hours'
    FROM rg_fact f
    JOIN claims c
      ON c.claim_id = pg_temp.rg_id('claim', f.n || '.' || f.vno || '.' || f.j)
    WHERE f.kind = 'observation'
    ORDER BY f.fact_id
    """,
    """
    INSERT INTO relation_evidence (deployment_id, relation_id, claim_id, doc_id,
                                   stance, normalizer_version, created_at)
    SELECT :d, f.fact_id, pg_temp.rg_id('claim', f.n || '.' || f.vno || '.' || f.j),
           f.doc_id, 'supports', :normalizer_version, f.ingested_at + interval '2 hours'
    FROM rg_fact f WHERE f.kind = 'relation'
    ORDER BY 2, 3
    """,
    """
    -- one current relation of the typical document is contradicted by the
    -- newest live document's first claim, its newest testimony
    INSERT INTO relation_evidence (deployment_id, relation_id, claim_id, doc_id,
                                   stance, normalizer_version, created_at)
    SELECT :d, pg_temp.rg_id('relation', '2.4'),
           pg_temp.rg_id('claim', v.n || '.' || v.vno || '.0'), v.doc_id,
           'contradicts', :normalizer_version, v.ingested_at + interval '2 hours'
    FROM rg_ver v JOIN rg_doc d ON d.n = v.n
    WHERE v.kind = 'current' AND d.state = 'active'
    ORDER BY v.ingested_at DESC, v.n DESC
    LIMIT 1
    """,
    """
    INSERT INTO observation_evidence (deployment_id, observation_id, claim_id, doc_id,
                                      stance, normalizer_version, created_at)
    SELECT :d, f.fact_id, pg_temp.rg_id('claim', f.n || '.' || f.vno || '.' || f.j),
           f.doc_id, 'supports', :normalizer_version, f.ingested_at + interval '2 hours'
    FROM rg_fact f WHERE f.kind = 'observation'
    ORDER BY 2, 3
    """,
    """
    CREATE TEMP TABLE rg_hub_evidence AS
    SELECT d.doc_id, v.ingested_at,
           pg_temp.rg_id('claim', d.n || '.' || v.vno || '.0') AS claim_id
    FROM rg_doc d JOIN rg_ver v ON v.n = d.n AND v.kind = 'current'
    WHERE d.hub_evidence
    """,
    """
    INSERT INTO observations (observation_id, deployment_id, subject_entity_id,
                              statement, valid_from, valid_until, valid_precision,
                              window_claim_ids, ingested_at, normalizer_version,
                              created_at, updated_at)
    SELECT pg_temp.rg_id('observation', 'hub'), :d, pg_temp.rg_id('entity', 'hub'),
           :hub_statement, c.claim_valid_from, c.claim_valid_until,
           c.claim_valid_precision, ARRAY[c.claim_id],
           e.ingested_at + interval '2 hours', :normalizer_version,
           e.ingested_at + interval '2 hours', e.ingested_at + interval '2 hours'
    FROM (SELECT * FROM rg_hub_evidence ORDER BY ingested_at, doc_id LIMIT 1) e
    JOIN claims c ON c.claim_id = e.claim_id
    """,
    """
    INSERT INTO observation_evidence (deployment_id, observation_id, claim_id, doc_id,
                                      stance, normalizer_version, created_at)
    SELECT :d, pg_temp.rg_id('observation', 'hub'), e.claim_id, e.doc_id, 'supports',
           :normalizer_version, e.ingested_at + interval '2 hours'
    FROM rg_hub_evidence e
    """,
)
