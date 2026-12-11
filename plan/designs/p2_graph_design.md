# Live PostgreSQL Graph — Binding Design

**Status:** binding under D98 and D157

**Date:** 2026-08-27

**Supersedes:** the LadybugDB P2 design under D13/D44/D82

**Amended:** 2026-11-06 (D98 PostgreSQL 19 RC 1 amendment): PostgreSQL 19
Beta 4 removed SQL/PGQ, so the one-hop read is a plain relational join and
the property graphs are gone. The graph itself is unchanged.

**Reference-server amendment:** 2026-11-14 (D157): PostgreSQL 18 is the
only supported major; the relational graph contract is unchanged.

**Analysis:**
[`postgres19_sqlpgq_live_graph_analysis.md`](../analysis/postgres19_sqlpgq_live_graph_analysis.md)

## 1. Problem and decision

RememberStack needs entity neighborhoods, relationship paths, temporal graph
questions, and document citation navigation. PostgreSQL already owns every
entity, fact, clock, merge redirect, and document identity that those answers
depend on. The former LadybugDB P2 copied that state into immutable graph
generations and added an export/build/publish/download/open lifecycle.

There are no compatibility consumers. The graph is therefore served directly
from PostgreSQL 18 (D157):

- Private live PostgreSQL views over the authority tables are the graph's
  nodes and edges. Graph rows are not copied into another store.
- A static relational join over those edge views implements the fixed one-hop
  neighborhood.
- Work-bounded PostgreSQL frontier functions implement variable-depth
  neighborhoods and shortest paths, including temporal filtering during
  expansion.
- LadybugDB, public Cypher, P2 data snapshots, generations, manifests, graph
  files, reader swaps, and graph-specific backup/restore state are removed.

This is one storage model with two query shapes, not two graph engines:

```text
PostgreSQL authority tables
        |
        +-- private live/history node and edge views -- fixed one-hop join
        |
        +-- private live/history node and edge views -- bounded frontier traversal
```

The earlier SQL/PGQ one-hop implementation was replaced by ordinary joins
when upstream removed that feature (D98 RC 1 amendment). PostgreSQL 18
provides those joins and all bounded traversal helpers, so retaining a
prerelease server has no capability benefit. D157 removes that dependency.
The historical experiment remains in the linked analysis.

The supported capability is the **live graph**. The legacy filename is retained
only to keep established corpus links stable; it is not a current plane name.
P1 remains a private,
rebuildable PostgreSQL search projection; P3 remains the artifact projection.

## 2. Product contract

The live graph provides:

| Operation | Default | Engine | Hard database clamp |
| --- | ---: | --- | ---: |
| Current/as-of entity neighborhood | 2 hops | fixed relational join at 1 hop; work-bounded frontier BFS at 2–4 hops | 4 hops, 500 returned edges and a 2,000-edge expansion budget |
| Entity-to-entity path | 4 hops | work-bounded frontier BFS | 6 hops, 10 complete paths, 500 returned edges and a 2,000-edge expansion budget |
| Citation/document path | 6 hops | directed work-bounded frontier BFS | 6 hops and the same complete-path/result/expansion budgets |

These are product bounds, not suggested client values. Server code and the SQL
functions clamp them even if a caller asks for more. Any tier limit may be
lower. The response discloses truncation and the effective bounds.

The graph query path is read-only and makes zero LLM calls. A graph hop always
starts from a resolved id. Name resolution and semantic/BM25 entry-point search
remain retrieval responsibilities, not graph behavior.

## 3. Authority and graph model

### 3.1 Sources

The graph's nodes and edges are private live relational views. They are
narrower than the evidence-rich public authority views so that graph reads
plan as small, endpoint-anchored joins instead of expanding the full public
authority graph. They contain no stored rows. Public result hydration and audit authority remain the normalized
`memory_v1` views:

| Node or edge | Source view | Key |
| --- | --- | --- |
| `entity` vertex | `rememberstack_graph_internal.entities_live` | `(deployment_id, entity_id)` |
| `document` vertex | `rememberstack_graph_internal.documents_live` | `(deployment_id, doc_id)` |
| `relates` current edge | `rememberstack_graph_internal.relations_current` | `(deployment_id, relation_id)` |
| `relates` historical edge | `rememberstack_graph_internal.relations_history` | `(deployment_id, relation_id)` |
| `mentioned_in` edge | `entity_document_mentions` | `(deployment_id, entity_id, doc_id)` |
| `document_crossref` edge | `rememberstack_graph_internal.crossrefs_live` | `(deployment_id, crossref_id)` |

The private views contain active survivor entities only and require surviving
relation provenance. They resolve original endpoints through survivor
membership, so a merge is a redirect rather than an edge rewrite or
disappearance. Retired or forgotten endpoints do not appear. Every relation
row in the edge views already has two live entity endpoints (the views join
`entities_live` for both), so a one-hop read needs no separate node join. The
server uses the graph views only to select bounded relation/node identifiers,
then hydrates them
from `memory_v1.graph_edges_current` or
`memory_v1.graph_edges_visible_history` in the same repeatable-read,
read-only transaction. Facts, evidence, claims, and observations remain
ordinary PostgreSQL records; only normalized binary relations become semantic
edges.

All keys contain `deployment_id`, and every one-hop or frontier-BFS operation
takes it as an explicit first argument and joins on it. A source or destination
reference therefore cannot cross a deployment even if UUID generation or a
fixture is faulty. A view has no unique constraint, so acceptance tests
independently assert key uniqueness on every source view.

### 3.2 The current and history graphs

Two edge views carry the semantic `relates` edges:

- `relations_current`: edges current at the statement's clock (both clocks
  open now);
- `relations_history`: every historically visible edge with its four clock
  columns (`valid_from`, `valid_until`, `ingested_at`, `invalidated_at`) plus
  `valid_precision`, so an as-of read filters both time windows itself.

Entity nodes (`entities_live`) are shared by both. Document nodes, mentions,
and document cross-references are current only. A source-view shape migration
replaces the views and their grants in the same transaction. The public
authority views remain the contract for returned labels, confidence,
evidence/support counts, contradiction state, and provenance; the private
views carry only identities and traversal filters, not a second public truth
surface.

D98 drops the six legacy `v_graph_entities`, `v_graph_documents`,
`v_graph_relates`, `v_graph_mentioned_in`, `v_graph_crossref`, and
`v_graph_is_document` snapshot-export views. D163 puts the shared forward
merge resolution in `v_memory_entity_survivor`, which reads the stored
survivor mapping of [D181](entity_survivor_mapping_design.md).
`v_graph_survivor` is its two-column private projection.
[D163 fact-path design](shared_retrieval_eligibility_design.md#43-facts-one-source-qualified-projection-one-endpoint-rule)

The graph views, the traversal helpers, and their grants are schema objects.
They contain no copied rows and have no data generation id. Migrations create
them after restore. If any of them is missing or wrong at schema head,
readiness fails closed; the operator-only `remember ops graph-catalog ensure`
command checks that every node and edge view exists, that the three helpers
have the expected signatures, attributes, version comments, planner settings,
and grants, that the citation helper traverses the current reference
projection, and that the query and graph roles have their exact limits and
privileges. It transactionally recreates only those objects and their explicit
grants. It never repairs or writes authority rows.

### 3.3 No entity types

D96 removed entity classes. The `entity` label means only “registry entity”; it
does not reinstate Person/Organization/etc. `entities.type`, typed labels, and
domain/range gates must not reappear through graph DDL. Classification-like
facts live in observations and profile prose.

## 4. Query execution

### 4.1 Fixed one-hop read

The one-hop neighborhood is one static, parameterized SQL statement over an
edge view: `relations_current` for a current read and `relations_history` for
an as-of read. It has one branch per stored edge direction, joined with
`UNION ALL`: edges whose subject is the anchor (the neighbor is the object)
and edges whose object is the anchor (the neighbor is the subject). Each
branch filters `deployment_id` and the anchor on an indexed endpoint, drops
self-loops, applies the optional predicate filter and, for history, both
half-open clock windows, and every candidate edge passes the D140 §8.1
evidence gate (`rememberstack_graph_internal.relation_evidence_in_scope`) in
the same statement. Its core shape:

```sql
SELECT r.relation_id, r.object_entity_id AS neighbor_id
FROM rememberstack_graph_internal.relations_current AS r
WHERE r.deployment_id = :deployment_id
  AND r.subject_entity_id = :anchor_id
  AND r.object_entity_id <> :anchor_id
UNION ALL
SELECT r.relation_id, r.subject_entity_id
FROM rememberstack_graph_internal.relations_current AS r
WHERE r.deployment_id = :deployment_id
  AND r.object_entity_id = :anchor_id
  AND r.subject_entity_id <> :anchor_id
```

For example, if Acme has edges `Acme -employs-> Alice` and
`Bob -invests_in-> Acme`, the first branch returns Alice and the second Bob,
each with its own relation id and with the stored direction kept on the edge.

These are exactly the joins PostgreSQL 19 Beta 3 generated from the former
SQL/PGQ pattern `(x IS entity)-[r IS relates]-(y IS entity)` with
`y.entity_id <> x.entity_id`, so the result set is unchanged.

The evidence gate sits above an `OFFSET 0` fence around the two branches.
Without the fence, PostgreSQL pushes the gate down into the edge view, where
it can run once for every relation of the deployment before the anchor filter
(applied on the view's survivor-resolved endpoint columns) has removed any of
them. That is a full evaluation of an expensive function per tenant relation
and exceeds the graph role's statement timeout on ordinary corpora. Fenced,
the gate runs only on the anchor's own edges, as it does in the guard.

The one-hop neighborhood is the deliberate dual-implementation seam. The
recursive/frontier result contract is canonical. The one-hop statement and its
bounded server-side result fold together must:

1. match only semantic `relates` edges, exactly like the frontier helper;
   mentions and document cross-references are not neighborhood edges;
2. treat semantic discovery as undirected while retaining stored edge
   direction;
3. exclude the anchor as a returned neighbor;
4. return the admitted one-hop edge set with predicate/time filters;
5. have the server choose the lexicographically smallest relation-id
   representative per endpoint, then order and page those identifiers;
6. disclose the same returned-edge cap, expansion budget, and truncation state
   as the canonical helper.

The private entity node view starts with one indexed `deployments` row and
enters a deployment-correlated lateral subquery. Inside that bound it reads
the `(entity_id, survivor_entity_id)` map from the stored survivor mapping
([D181](entity_survivor_mapping_design.md#72-reverse-member-lookups)), not a
recursive closure, and materializes that map and survivor provenance once per
view expansion, then semi-joins active registry entities to that keyset.
Every entity, resolution-event, mention, chunk, and document branch filters
the outer deployment before either materialization fence; the CTE copies no
durable rows. That shape was chosen over two rejected ones: a correlated
provenance `EXISTS` at each entity row, which repeats the provenance check
for every candidate edge endpoint, and a corpus-wide
`(deployment_id, survivor_entity_id)` materialization, which makes one
customer's query pay for every other deployment before its tenant filter
applies.

That is the shipped execution, not the contract. Both fences, the survivor
map and the survivor provenance built from the deployment's mentions and
documents, are computed over the whole deployment on each read, which is a
growth defect under [D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment). D181 removes only the recursive walk; the
remaining remedy is a stored liveness value under D180's contract, outside
D181. The contract is:

- membership is keyed by the deployment: no read touches another
  deployment's rows;
- the work is bounded by the candidates the read admits, not by the
  deployment: each candidate's survivor comes from a stored survivor mapping
  maintained under D180's contract, and provenance is checked once per
  candidate entity, not once per edge endpoint, with work per candidate
  bounded however large its merge cluster is (shared retrieval eligibility
  §4.1);
- membership is exactly the D48 surviving-provenance rule, unchanged.

The one-hop read cannot stop itself after a work budget, so it begins with a
separate static, indexed, tenant-and-anchor-first relational guard in
the same read-only repeatable-read transaction. The guard expands the anchor's
merge membership (the rows of `v_memory_entity_survivor` whose survivor is the
anchor, one range of the stored mapping's terminal index under
[D181](entity_survivor_mapping_design.md#71-the-survivor-view); under
[D180](../../decisions.md#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment), where a merge cluster grows with the deployment, probing the
members' endpoints must do work proportional to the guard's `budget + 1`
limit, not to the cluster, with the same membership, eligibility and
truncation semantics), probes both raw relation endpoint indexes, counts temporal-
and-predicate-eligible candidate rows, and uses a `budget + 1` limit. Counting
before the graph views remove missing provenance is deliberately conservative:
those rows are still possible rewrite work. The graph role receives only the
columns needed for this guard. Application control flow inspects its one
decision row and does not send the one-hop statement to PostgreSQL unless the
guard admits it. Refusal therefore cannot depend on planner short-circuit
behavior: it returns zero graph data plus the disclosed truncation reason and
effective-budget metadata without planning or evaluating the one-hop read.
`EXPLAIN (ANALYZE, BUFFERS)` acceptance proves the guard uses both endpoint
indexes and does not scan a deployment-wide eligible edge relation. `statement_timeout` remains a final
safety boundary, not the work-budget implementation.

Byte-identical one-hop/frontier parity is required at depth one whenever
the guard proves the request is within `expansion_budget`; fixtures include
skew, parallel edges, and temporal filtering below that budget. The
over-budget contracts are deliberately different and separately tested:
the server-owned one-hop read returns zero data rows plus
`truncation_reason = 'expansion_budget'` without evaluating the read, while a
direct recursive-helper call may return its deterministic partial prefix plus
the same reason. The typed depth-one operation always uses the one-hop rule;
depth two and above always use the frontier helper, so routing is fixed
before execution and there is no runtime fallback that could hide a mismatch.
A fixed two-hop join over the views did not keep endpoint-anchored access in
the Beta 3 measurement, so it is not on the request path. Dense-hub fixtures
assert each disclosed contract; they are not part of the byte-parity set.

No implementation may emulate runtime depth by generating an unbounded number
of joins. When the operation is variable-length or asks for shortest, it uses
the frontier functions.

### 4.2 Work-bounded frontier traversal

A recursive common table expression explains the graph semantics, but the
existing `memory_v1.graph_neighborhood` and `memory_v1.graph_path` functions
are not retained implementations. They materialize the tenant-wide edge set
and enumerate simple paths to the depth cap before limiting results. D98
replaces them with a level-at-a-time, work-bounded frontier implementation.

The public SQL functions have a clean-cut signature with required
`deployment_id` first. Neighborhood, entity path, and citation path each take
explicit returned-result and expanded-edge budgets, internally clamped to the
product maxima. They emit zero or more `row_kind = 'data'` rows and exactly one
terminal `row_kind = 'status'` row carrying truncation, examined-edge/frontier
counters, and every effective budget—even for an empty result. The query
sandbox-visible data rows repeat the same final truncation and work counters,
so even a broad projection cannot report a known partial traversal as complete.
The terminal carrier remains authoritative because it alone survives an empty
caller result. The query
sandbox materializes each invocation once, exposes only data rows to the caller
query, and right-joins the final caller result to aggregated reserved metadata
columns so the executor can suppress the status-only carrier and populate
`QueryResult.graph_invocations` plus aggregate truncation fields. This remains
one PostgreSQL statement and one evaluation clock;
no transaction/session GUC communicates truncation.

On the public SQL surface the first argument is not caller-selectable: the AST
binder requires the reserved authenticated deployment parameter. A literal,
caller-owned parameter, absent binding, or value unequal to that binding fails
with the public `invalid_parameter` code before the function runs and performs no graph
access. This cannot be reported as an honest-but-wrong empty neighborhood.

The reference implementation is a `STABLE`, `SECURITY INVOKER` PL/pgSQL level
loop whose frontier, seen vertices/edges, candidate paths, counters, and result
buffer live only in bounded local variables/arrays. It performs `SELECT`-only
indexed adjacency probes and writes no regular or temporary table. This is the
only named implementation because graph transactions are `READ ONLY` and a
`STABLE` function cannot execute SQL writes. An alternative set-based form may
replace it only after proving identical semantics and bounds. It must expand only the current frontier through direct
indexed joins on `(deployment_id, subject_entity_id)` and
`(deployment_id, object_entity_id)`. It must not materialize an unanchored edge
view. Function-local state ends with the invocation; pool reuse tests still
prove no session or transaction state crosses calls.

Every expansion must:

1. filter `deployment_id` before joining an edge;
2. filter predicate selection before expansion;
3. filter both temporal windows before expansion;
4. apply the operation-specific visited rule below;
5. stop before exceeding the database depth, frontier, expanded-edge, returned
   result, or statement-time clamps;
6. preserve each edge's stored subject/object direction even when semantic
   discovery is undirected;
7. order deterministically before applying a limit;
8. report truncation from returned data rather than connection-local state.

Visited state is not one global rule. Neighborhood keeps a global
`best_depth_by_vertex`, admits all candidates discovered on the same frontier
level, then deterministically chooses the minimum-hop/lexicographically smallest
representative for each neighbor after that level completes; distinct parallel
edge ids remain eligible under the returned-edge contract. Entity and citation
path helpers keep visited vertices and edge ids **per candidate path**, so they
can return bounded equal-length alternatives, while one global
`first_target_depth` prevents any deeper expansion. Every retained candidate and
alternative counts against the frontier/expansion/result budgets.

For shortest path, the implementation completes one deterministically ordered
frontier level at a time and stops after the first target-bearing level (or
after collecting the bounded number of equal-length paths on that level). It
never enumerates deeper paths after a shortest result is known. If a frontier
or expanded-edge budget is reached before proof completes, it returns no false
path and marks the result truncated/inconclusive. An invalid one-hop edge never
enters the frontier and cannot hide a valid two-hop route. Filtering a path
after shortest-path selection is a correctness bug.

Traversal is bounded BFS semantics implemented inside PostgreSQL. A native
graph extension is a non-goal unless measurements later prove that this
implementation misses a contracted SLO while preserving the same correctness
and work budgets.

Citation traversal is directed from `from_doc_id` to `to_doc_id`; it follows
`document_crossref.from_doc_id -> to_doc_id`. It never treats co-citation or a
reverse link as a citation chain.

Reference rows are made by source *versions* and may name sections (D140). The
private `crossrefs_live` source view therefore projects one lineage-to-lineage
edge per `(from_doc_id, to_doc_id, kind)` among resolved, live references made
by the versions `memory_v1.versions_in_scope` selects under `current` (in force
now for lineages with declared effective periods; the current version
otherwise); `crossref_id` is the smallest contributing row id, and the edge's
`context` and `created_at` are that row's. Traversal keeps this current,
structural meaning: `graph_citation_path` expands this projection, never the
public `memory_v1.document_crossrefs_live`. That view has one row per
reference made by any non-tombstoned version, which is version history.
Expanding it would follow a citation that only a superseded or repealed
wording makes, and would return the same document route once per parallel
reference, spending the path budget on copies. Time-scoped and section-level reference
questions are answered by the `document_references` operation
([D140 design §6.2](effective_time_and_section_references_design.md#62-reading-references)),
not by graph traversal; sections are not graph vertices.

A citation edge still says how the citing document refers to the cited one.
The projection carries, and hydration returns on every citation `GraphEdge`,
the qualifiers of all the references the edge merges:

- `bindings`: the distinct `binding` values, sorted. `floating` means the
  reference reads whichever target versions are in force when it is read (the
  dynamic reading); `pinned` means it names one target version, such as a
  statute citation "in the wording of Act No. X".
- `source_labels`: the distinct non-null `source_label` values, sorted by their
  bytes (so the order does not depend on the database collation). A label
  is the caller's own opaque type code, returned verbatim. LegalIt, for
  example, marks a citation whose named wording it could not determine with a
  label containing `wording-unresolved`.

Both are sets, not single values, because the projection merges every
reference between the same two documents of the same kind into one edge. If
act A cites act B ten times and one of those citations is pinned or flagged,
the edge must show that, not only the values of its smallest row. Without
them a path reads as a plain "A cites B", and an agent would assume the
dynamic reading of every citation. Entity edges carry neither field (both are
empty). Which section a reference comes from and which target version a
pinned reference names stay with `document_references`; the graph returns
only what an agent needs to know that it must look.

### 4.3 Temporal semantics

With neither instant supplied, traversal reads `graph_edges_current`. With both
instants supplied, it reads `graph_edges_visible_history` and applies
both half-open windows to every edge:

```sql
(ingested_at IS NULL OR ingested_at <= believed_at)
AND NOT closed_at(edge, believed_at)  -- D159: close/reopen events, as for facts_as_of
AND (valid_from IS NULL OR valid_from <= valid_at)
AND (valid_until IS NULL OR valid_until > valid_at)
```

The API and SQL functions accept both clocks or neither. Supplying exactly one
raises PostgreSQL `invalid_parameter_value`; public surfaces map that to the
exhaustive `invalid_parameter` code. It never invents a second instant. The
answer is the shortest path in the eligible subgraph, not a filtered path from
the unfiltered graph.

Current structural edges are not presented as historical. A future need for
historical mentions or cross-references requires authority history and a new
decision; it must not infer history from current rows.

### 4.4 Transaction snapshot

A statement sees one PostgreSQL MVCC snapshot. A relation committed before a
later statement becomes graph-visible without a rebuild.
`relations_current`, `graph_edges_current`, and a graph helper called with
neither explicit instant
capture one `statement_timestamp()` value and use it for every current predicate
and emitted `evaluated_at` in that statement, preserving D41.

A compound typed operation that searches, traverses, and hydrates across
multiple statements uses a `REPEATABLE READ, READ ONLY` transaction, captures
one `evaluation_at` at operation entry, and passes that value explicitly as
both graph instants. Its one-hop step reads `relations_history` with the same
explicit predicates rather than `relations_current`. Thus all stages see one MVCC snapshot
and one temporal instant without changing the public current-view definition.
Long read transactions remain bounded by statement/transaction timeouts so
they do not pin vacuum indefinitely.

Citation paths take no instants: the citation projection is "the references
of the versions in force at `statement_timestamp()`", and its in-force test
has no explicit-instant form. The typed citation operation therefore runs the
traversal and the hydration of the returned edges as one statement, and its
`evaluated_at` is that statement's instant. A second statement would see the
same rows but a later clock, so an effective-period boundary between the two
could remove an edge or change its merged qualifiers. Each returned edge is
read from the projection by its own grouping columns (the documents on either
side of it in the path), so hydration reads only those lineages' references.

“Live” means no projection publication lag. It does not erase valid-time or
belief-time semantics.

## 5. Retrieval behavior

The default retrieval path remains D97:

1. semantic/BM25 search finds chunks, facts, observations, or candidate entity
   names in PostgreSQL P1;
2. authority confirmation and identity resolution produce survivor entity ids;
3. the live graph expands those ids with no required predicate filter;
4. fact text, observations, claims, and evidence are hydrated from authority;
5. the existing fusion, diversity, token, and evidence rules construct the
   answer context.

The change improves freshness and consistency: P1 search, graph expansion, and
authority hydration can share one database snapshot. Retrieval no longer
reports or reasons about `p2_built_at`, graph generation availability, local
graph hydration, or a pointer swap.

It does not make graph expansion the universal first stage. Unanchored
questions still need semantic/BM25 entry points. Observations still are not
graph neighbors. Predicate is optional narrowing, not the default recall key.

The implementation records channel provenance such as `graph_one_hop` or
`graph_recursive`, effective bounds, truncation, and query duration. That is
execution provenance; it must not change ranking solely because one execution
mode was used.

## 6. Global graph analytics

The system does not compute Ladybug PageRank, k-core, weakly connected
components, Louvain communities, community labels, or K community/topic
routing. The P2 analytics worker, snapshot-keyed metrics, K `community` rule,
and `community_changed` trigger are absent. These were real K-plane consumers,
not retrieval signals; D98 deliberately removes that unproved product surface
rather than preserving a generation lifecycle for it.

The one retained scalar, entity graph degree, is computed from current
PostgreSQL relation adjacency inside the clustering/blast-radius query. The
pre-D98 `entities.graph_degree` and `memory_v1.entities_current.graph_degree`
columns remain only as clean-cut compatibility shape: the migration resets the
base column to zero and no writer refreshes it. Consumers must not interpret
that compatibility value as degree. This avoids rebuilding the broad dependent
public-view graph merely to remove one column while ensuring there is no
background graph snapshot or stale metric to serve.

Reintroducing global analytics requires a separate analysis with a concrete
consumer, freshness contract, scale measurement, and resource/isolation plan.
It may use PostgreSQL batch SQL or an external disposable analytical job, but
its artifacts do not become graph authority.

## 7. Security and admission boundary

- Database roles are least privilege. The migration owner owns the graph
  views; the internal graph role receives explicit `SELECT` on the node and
  edge views, the guard's columns, the hydration views, and `EXECUTE` on the
  traversal functions and the evidence gate. Revoking its `SELECT` on an edge
  view makes the one-hop read fail for that role, even though the view owner
  could read it.
- Every application statement contains a deployment predicate. Composite
  view keys are defense in depth, not a substitute for the predicate.
- Typed graph endpoints call only fixed SQL or the bounded functions. They do
  not interpolate identifiers, labels, properties, predicates, or depth.
- Public Cypher is removed.
- The reference server (PostgreSQL 18) has no SQL/PGQ, so
  public SQL/PGQ is not part of the surface. The exhaustive `pglast` gate also
  rejects that syntax; bypassing the parser or maintaining a second lexical
  allowlist is forbidden.
- The `pglast` PostgreSQL 18 grammar matches the reference server major.
  Accepted syntax still executes only through the existing function/view
  allowlists; graph-pattern syntax and unlisted built-ins remain rejected.

### Surface and transport contract

The three bounded graph operations are first-class typed HTTP and Python SDK
methods in D98. A dedicated `remember graph …` CLI command and dedicated MCP
graph tools are intentionally outside this cut. CLI and MCP retain their
general ingest and assured-recall contracts; where the OSS open-query
capability is enabled, their existing SQL query tools can call only the
allowlisted bounded graph helpers under the same parser, role, timeout, and
result limits. That helper access is not public graph syntax and is not an
excuse to synthesize query text.

Any later dedicated CLI/MCP graph verb must delegate to the typed operation
rather than generate Cypher, graph-pattern SQL, or a divergent traversal. Its adoption
trigger is demonstrated need for graph topology as a first-class agent/shell
result; transport expansion does not block removal of the snapshot system.

## 8. Capacity and isolation

Live graph reads share PostgreSQL CPU, buffer cache, I/O, temp space, and
autovacuum with authority writes, pgvector, and pg_textsearch. The API uses a
separate graph connection pool/role with:

- a short graph-specific `statement_timeout`;
- `transaction_timeout` and `idle_in_transaction_session_timeout`;
- bounded pool concurrency;
- conservative `work_mem` applied transaction-locally before entering the
  graph role;
- read-only transactions;
- API row/byte limits in addition to SQL clamps;
- cancellation when the client request ends.

Indexes remain on authority tables, because graph sources are views. At
minimum, relation access supports `(deployment_id, subject_entity_id)`,
`(deployment_id, object_entity_id)`, current-row predicates, predicate
filtering, and temporal range filtering. Cross-reference and mention sources
support both endpoints under `deployment_id`. `EXPLAIN (ANALYZE, BUFFERS)` on
representative fixtures is an implementation gate.

The scale contract is bounded work at every supported cardinality: no operation
may examine more than its expansion budget or retain more than its frontier,
returned-result, temp-space, and time budgets. At representative target-scale
fixtures, the fixed one-hop read, default two-hop neighborhood, and four-hop path
queries must complete inside the configured statement timeout without spills
or an unanchored scan of the tenant relation set. The one-hop fixture includes
enough entity provenance, resolution partitions, evidence, and documents to
expose repeated view expansion even when the anchor has only a few incident
edges. A separate plan fixture adds at least 1,000 entities and provenance
documents to an unrelated deployment and proves every materialized
survivor/provenance authority scan remains at the requested deployment's
cardinality. The fixed graph executor and recursive graph helper functions
disable sequential scans locally for their bounded transaction/function call
so the planner cannot trade that invariant for a cheaper global scan under
skewed tenant statistics. When D97 supplies its common caller-owned snapshot,
the executor applies all graph planner and resource settings inside a nested
savepoint and rolls that savepoint back after hydrating the answer. Subsequent
authority reads therefore retain the same outer MVCC cut but recover their
prior settings; other query-space statements retain PostgreSQL's default. The
two function-local directives are part of the helpers' semantic catalog
contract: readiness verifies them and graph-metadata repair reapplies them
after recreating the helpers. The citation-path helper keeps the default planner
because it is not one of the recursive entity-expansion helpers.
Measurements record hardware, cardinality, skew, and p50/p95/p99 rather than
weakening correctness to a small-fixture promise.

## 9. PostgreSQL 18 and extension posture

The reference and self-host image runs only PostgreSQL 18 (D157). It pins
an official `18.x-trixie` multi-platform digest, choosing the newest minor
and image at least two weeks old. The initial 18.6 image is recorded in
`docker/README.md`, including dated source evidence and child digests.

Every image change rebuilds both `linux/amd64` and `linux/arm64`, records
per-architecture image/artifact digests, and runs migrations from empty,
pgvector/HNSW, pg_textsearch/BM25, pg_partman, one-hop, traversal, backup,
restore and the complete engine suite. There is one server target; no
PG19 compatibility or Beta 3 cleanup mechanism is maintained.

The reference image pins pgvector and pg_partman packages. `pg_textsearch` is
pinned to upstream 1.5.1 (D142/D157), which supports PostgreSQL 18. No
local patch or forced-header compiler workaround is carried (the P1 search design §8.3 bounds the extension's
memtable-versus-segment scoring difference instead of patching it).
The image build runs the extension's upstream SQL tests on the exact pinned
PostgreSQL 18 server as a local gate. Its PostgreSQL License permits use, modification, and
distribution when the required notices accompany copies. OSS release
engineering records source, notice, compiler/toolchain, and per-architecture
binary checksums. No floating `main` branches enter the image.

## 10. Failure, recovery, forget, and upgrade

### Failure

A graph-query timeout or cancellation fails that operation and does not affect
authority state. There is no stale local graph fallback and no previous graph
generation to serve. Retrieval may continue with its non-graph channels only
when the operation's assurance contract permits degradation and the response
discloses it.

### Recovery

Database recovery restores authority, P1, graph source views, functions, and
their grants together; all of them are replayable schema. At schema head,
missing/mismatched graph objects fail readiness
and is repaired only by the reviewed operator `graph-catalog ensure` command or
fresh restore/replay—not silently by a no-op Alembic invocation. There is no
graph object-store inventory, download, validation, pointer reconciliation, or
local cache recovery.

### Forget

Forget's hide transaction (D159) and the live source views remove forgotten
material from later graph statements immediately. Backups follow the
single PostgreSQL retention/erasure contract. There are no Ladybug files or P2
generations to enumerate or purge. In-flight statements may retain their MVCC
snapshot only until the bounded transaction ends.

### Schema and version upgrades

Migrations replace the graph views and their grants transactionally around
incompatible view changes. Rollback means deploying the preceding application and replaying
its schema on a compatible PostgreSQL image; it never means reviving Ladybug.
A server-major change requires fresh storage and a separately verified
transfer or replay. A PG19 directory cannot be opened by PostgreSQL 18, and
`pg_upgrade` cannot downgrade it. With no user databases, this cutover
recreates development stores and replays migrations and inputs. An operator
who must preserve managed data must qualify logical export/import or source
replay separately; the engine provides no PG19 conversion path.

## 11. Observability and readiness

Graph health is database/query health, not projection-generation health.
Per-deployment readiness is data-independent and therefore also succeeds for a
new empty deployment. It checks:

1. PostgreSQL is reachable at the required schema revision;
2. every graph node and edge view exists;
3. exact grants and helper definitions/versions match;
4. the fixed one-hop guard and read, and each helper, execute under the
   deployment-bound role
   against a UUID proven absent in the same read-only repeatable-read snapshot,
   returning an empty data result (and the helper terminal status) without
   crossing deployment scope; and
5. transaction-local graph limits and statement timeout are effective after
   `SET LOCAL ROLE`. The graph role's `rolconfig` is audited as a defensive
   login baseline, but PostgreSQL does not activate `ALTER ROLE ... SET`
   values merely because a session executes `SET ROLE`.

No synthetic entity, document, edge, or sentinel is written into tenant
authority for readiness. Seeded-edge immediate visibility and the
invalid-short/valid-longer temporal path are CI, release, restore-drill, and
dogfood acceptance fixtures only; they are removed after their isolated test
transaction/deployment and never enter customer retrieval, P3/K, forget, or
storage-meter state.

The absence probe generates a candidate UUID, verifies `NOT EXISTS` across the
entity and document node views for the authenticated deployment, and only
then uses it as the anchor in that same snapshot. A collision causes another
bounded attempt and then a typed readiness failure; it never turns a
probabilistic guess into the contract and never writes a reservation row.

The clean-cut public readiness request is
`{"version_ids":[…],"require":{"pipeline":true,"p1":true,"live_graph":true,"p3":false}}`.
Those four Boolean keys are exhaustive; `require_projections` and compatibility
aliases are absent. The response retains exact stage rows and contains one
`capabilities` member per key with `required`, `ready`, `checked_at`, and a
typed non-secret reason. Overall `ready` is the conjunction of required members.
`live_graph` applies the checks above and never waits for a build; `p3`
separately proves a published version newer than the requested terminal stages.

Metrics include operation, execution mode, depth, examined/returned
edges/paths, truncation, duration, timeout/cancel/error, pool wait, temp bytes,
and PostgreSQL query identity. They contain ids/cardinalities, not fact text or
secret connection material.

There is no `p2_generation`, `built_at`, snapshot age, download state, local
graph path, or rebuild-ready signal.

## 12. Acceptance gates

Implementation is accepted only when all of these pass:

1. fresh PostgreSQL 18 migration creates the graph views and each view's key
   query proves unique;
2. one-hop tests prove tenant isolation, direction,
   current/as-of visibility, anchor exclusion, deduplication, deterministic
   truncation, and byte-identical parity with the canonical traversal at depth
   one for under-budget inputs; separate
   dense-hub tests prove the one-hop read's zero-data refusal and the helper's deterministic
   partial-prefix over-budget contracts;
3. frontier tests prove required `deployment_id`, current/history source
   selection, both half-open clocks, invalid-short/valid-longer shortest path,
   directed citation behavior, cycle safety, early target termination,
   deterministic ordering, whole-path limits, hard frontier/expansion/result
   clamps, and clean scratch/pool reuse;
4. typed graph API parity covers neighborhood/path/citation results without
   Ladybug or Cypher;
5. retrieval tests prove live newly committed edges are available without a
   graph build and that graph provenance/truncation are preserved;
6. forget and restore tests find no graph artifact inventory and prove view
   disappearance after commit;
7. HNSW, BM25, pg_partman, migration, PG18 parser/executor negative tests,
   and query-space tests pass on both linux/amd64 and linux/arm64 images;
8. repository searches and dependency locks contain no active Ladybug runtime,
   P2 generation worker, public Cypher route, or P2 readiness contract;
9. representative query plans prove frontier-anchored deployment-first index
   access; an unrelated-tenant scale fixture proves survivor/provenance
   materialization is deployment-scoped before its fence; and the configured
   concurrency test does not starve authority writes/search;
10. least-privilege tests determine and enforce invoker ACL behavior on every
    graph view (no owner-based privilege escalation);
11. cold-start, backup/restore, missing-catalog fail-closed, and operator
    `graph-catalog ensure` drills pass;
12. K tests and repository searches prove no community scope/rule/event/page
    or snapshot-keyed analytics consumer remains.

## 13. Costs and rejected alternatives

The decision trades Ladybug's optimized embedded adjacency and built-in global
algorithms for a much smaller operational system and live consistency. Deep
traversal can consume more PostgreSQL resources; this is contained with bounds,
indexes, timeouts, and pool isolation and measured before adding machinery.

Rejected by this design:

- retaining Ladybug for public Cypher or analytics;
- Apache AGE, because its label tables duplicate/dual-write current authority
  and its shortest-path helper does not carry the arbitrary two-clock edge
  predicate;
- pgGraph, because its CSR artifacts reintroduce generations and its inspected
  release lacks the required per-edge temporal predicate;
- SQL/PGQ as the traversal engine, because PostgreSQL 19 Beta 3 lacked
  quantified and shortest paths. SQL/PGQ served the one-hop read from the
  cutover until PostgreSQL 19 Beta 4 removed it; the relational join over the
  same views replaced it (D98 RC 1 amendment);
- closure tables, unbounded generated joins, parser bypasses, and a permanent
  dual-run migration.

The escalation trigger is evidence: if supported, representative traversals
miss their SLO after query/index tuning, record the workload and evaluate a
native accelerator in a new proposal. A native bounded BFS/DFS implementation
is an optimization, not authority and not permission to weaken temporal
correctness.
