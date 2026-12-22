# Architecture Decision Log

Decisions made during requirements/design exploration (June 2026), with context and rationale.
Companion docs: `plan/requirements/requirements_v3.md` (what),
`plan/designs/p2_graph_design.md` (graph how), `plan/analysis/concepts.md` (data-model
explainer), `plan/analysis/ladybug_capabilities.md` (verified DB facts), `questions.md`
(open). Naming note: D1–D13 predate the E/K/P plane naming (D14) and keep their original
L-numbers as historical record.

---


## D1. Split source of truth: Postgres vs. the git repo

**Decision.** Postgres is authoritative for L0–L2 and L6 — everything deterministically
derivable. The L3–L5 git repo is *itself* a source of truth (backed up independently);
Postgres holds only its provenance and triggers.

**Context.** v1 required "the entire system rebuildable from Postgres" while also making
L3–L5 LLM-derived git-tracked layers. LLM output is non-deterministic — those layers are not
reproducible from Postgres unless model+prompt+inputs are pinned, and even then re-runs differ.
The two requirements contradicted each other.

**Consequences.** Rebuild guarantees apply to L0–L2+L6 only. The repo needs its own backup
discipline. Postgres records prompt/model/embedding versions per derived artifact so partial
reproducibility is still auditable.

**Refined by D46.** "Not reproducible" was over-scoped: LLM non-determinism blocks *byte*
reproducibility, not *semantic* reproducibility. Compiled K pages are semantically regenerable
from the spine plus their recorded compile inputs; the git repo's **irreducible** source-of-truth
core — what backups genuinely protect — is human-authored content (authored pages + curation
sidecars).

---

## D2. Claims and relations are distinct concepts (many-to-many)

**Decision.** L2 claims are atomic *natural-language assertions* (identity =
assertion-by-a-source; immutable, append-only). A separate normalization step maps eligible
claims onto **relation** records `(subject_entity, predicate, object_entity)` (identity = the
fact itself). Join table `relation_evidence(relation_id, claim_id, stance)` connects them.

**Context.** An earlier draft stamped `claim_id` directly on graph edges, silently assuming
claims ≅ triplets 1:1. They aren't: one claim can yield several facts; one fact can be asserted
by hundreds of documents; many claims (opinions, n-ary, single-entity attributes) yield none.

**Consequences.**
- Corpus redundancy collapses: N documents asserting the same fact = one relation with N
  evidence rows, not N parallel edges. `evidence_count` becomes a free confidence/salience
  signal (and a candidate filter for L5 core beliefs).
- Graph edge count scales with distinct facts, not corpus size.
- Full reasoning in `plan/analysis/concepts.md`.

**Refined by D54.** The evidence *rows* stay claim-grained (provenance, unchanged), but the
cached **count's denominator** is corrected: `evidence_count` ≡ distinct document *lineages*
with *current-testimony* support — not claim rows, which inflate under re-extraction, document
versioning, and within-document repetition. Rationale: `evidence_lifecycle_design.md` §4.

---

## D3. Supersession/contradiction adjudication operates at the relation level

**Decision.** "Alice left Acme" closes the validity window of the relation
`(alice, works_at, acme)` — one row update. Claims are never marked superseded; they remain
true as records of what sources asserted.

**Context.** Claim-level supersession would require finding and flagging every assertion that
ever implied the old fact (hundreds of records, inevitable misses → zombie facts in
retrieval). Mirrors how Graphiti invalidates edges, not episodes.

**Consequences.** Two clocks with different semantics: claim timestamps (asserted/ingested)
never change; relation windows (valid_from/valid_until + ingested_at/invalidated_at) are
revisable adjudications over evidence. Both time-travel questions ("was it true at T?" /
"what did we believe at T?") stay answerable.

**Refined by D41.** Claims additionally carry an *immutable* source-asserted validity interval
(testimony about temporal extent). It never becomes revisable and never introduces claim-level
supersession — the adjudicated window stays relation-only; this strengthens, not weakens, D3.

---

## D4. Supersession detection via entity-keyed blocking + cheap-first cascade

**Decision.** Candidate conflicts are found by blocking on `(entity_id, predicate)` over the
relations table (small — distinct facts only), then escalating: exact → fuzzy → embedding
similarity → small model → frontier LLM only for the residue. A novelty gate (similarity
thresholds) routes clear ADD/NOOP cases past the LLM entirely.

**Context.** O(N) vector-similarity scans per write are both unaffordable at millions of
claims and imprecise (they surface compatible-but-related statements, forcing wasted LLM
judgments). Convergent recommendation of both external reviews. Blocking requires a predicate
— which raw NL claims don't have — making the relations table (D2) the enabling index.

**Consequences.** Write-side LLM cost scales with ambiguity, not volume. Entity-resolution
quality becomes make-or-break (false negatives in resolution = missed supersessions) →
invest in the registry early. Coreference is a *guarantee* (no claim leaves E2 with a dangling
pronoun), not necessarily a discrete prior stage — its topology is set by D19. Tier thresholds
mentioned here are placeholders superseded by D17 (per-type, golden-set-tuned).

---

## D5. Predicate vocabulary is governed, not emergent

**Decision.** A Postgres predicate registry (name, description, synonyms, status). Extraction
is constrained to the registry with an `other:<freetext>` escape; a periodic job reviews and
promotes/maps frequent `other:` values. Start strict (high precision, smaller graph).

**Context.** Free-text predicates fragment ("works_at"/"employed_by"/"is employee of"),
silently breaking both `(entity_id, predicate)` blocking and graph queries.

**Consequences.** Ontology evolves by review, not accretion. Because live graph views read the
registry-backed PostgreSQL facts (D98), vocabulary cleanups apply on the next statement.
Loosening later is cheap; tightening a noisy
vocabulary later is not — hence strict-first.

---

## D6. The graph (L6) is a derived projection, never an authority

**Status:** graph-projection placement superseded by D98. PostgreSQL remains
the sole authority, and the live graph is now a query surface over normalized
authority views rather than copied data.

**Decision.** LadybugDB holds a read-optimized projection of Postgres facts. It makes no
decisions, stores no unique state, holds **no embeddings**, and can be deleted and rebuilt at
any time. Validity metadata has exactly one home: Postgres.

**Context.** The strongest finding from the external supersession review: replicated
invalidation state across vector/graph stores drifts (documented Mem0 desync bug class).
Deliberate divergence from Graphiti, which adjudicates inside the graph at write time — we
already paid for adjudication at L2; a second authority would only create disagreement.

**Consequences.** The graph writer is dumb and deterministic. Graph corruption is a
non-event (rebuild). All cross-store consistency questions reduce to "how stale is the
projection," bounded by rebuild cadence.

**Refined by D41.** Claim-grain asserted-validity is *evidence*, not a second validity home: it is
immutable and many-valued, lives in Postgres only, and the `claims_as_of` recipe is barred from
answering current-fact — so validity-as-current-fact still has exactly one home.

---

## D7. Rebuild-first sync; immutable GCS snapshots; read-only readers

**Status:** superseded by D98 for graph data and by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders) for P3.
P3 uses incremental mutable document folders; full repair remains, with no
snapshot or pointer-swap contract. This entry's old lifecycle is historical.
Persisting/replaying nondeterministic outputs remains required.

**Decision.** The L6 worker periodically rebuilds the entire graph from a Postgres → Parquet
export (`COPY FROM` bulk load), validates, and publishes an immutable versioned snapshot to
GCS (write-then-pointer-swap). Readers download the `latest` snapshot, open READ_ONLY, and
hot-swap on updates. Incremental event application is a **deliberate non-goal** — rebuild-first
is the design; incremental is a documented alternative (`p2_graph_design.md` §5) we would adopt
only if sub-hour graph freshness ever became a hard requirement.

**Context.** LadybugDB's verified concurrency model is one READ_WRITE process XOR many
READ_ONLY processes — snapshot serving is the intended usage, not a workaround. Sizing at the
1M-doc target (distinct relations, few GB, minutes to bulk-load) makes full rebuilds cheap.

**Consequences.**
- Drift between Postgres and graph is impossible beyond one cycle — no reconciliation jobs.
- Entity merges (nightmare incrementally — re-pointing thousands of edges) are no-ops.
- "Rebuildable from Postgres" is exercised every cycle instead of rotting as a DR script.
- Old snapshots are free point-in-time debugging artifacts.
- Freshness SLA = rebuild cadence (start 6-hourly; tighten if missed).

---

## D8. Relation fact-label embeddings live in LanceDB, not in the graph

**Status:** placement superseded by D94. Fact-label embeddings remain outside
the LadybugDB snapshot and now live as current derived columns on natural
relation/observation rows.

**Decision.** Each relation gets a canonical fact label ("Alice Novak works at Acme as VP of
Engineering") embedded in a Lance `relations` table keyed by `relation_id`, with scalar
columns (subject_id, predicate, object_id, validity window, evidence_count) for filtered
hybrid search. No vectors in the LadybugDB snapshot.

**Context.** Challenged ("is Lance really the best place?") and then verified against the
vendored LadybugDB source + official docs. Findings (detail in
`plan/analysis/ladybug_capabilities.md`):

1. **Hard blocker**: LadybugDB's HNSW vector index and BM25 FTS index support **node-table
   properties only** — relationship properties cannot be indexed. In-graph fact search would
   require reifying every relation as a node, roughly doubling the graph and contorting
   traversals.
2. **Snapshot economics**: 5–15M fact embeddings at 1024–1536 dims fp32 ≈ 20–90 GB inside
   every snapshot (vs. a few GB without) plus a full HNSW build per rebuild cycle — destroys
   the rebuild-and-ship model (D7).
3. **Lance exists regardless** for L1 chunks and L2 claims; one vector estate, one embedding
   pipeline, one index-maintenance regime.
4. **The avoided join is cheap**: top-k (~100s) relation_ids from Lance → ID-keyed
   expansion/BFS in the snapshot.

**Consequences.** Division of labor: Lance = entry (semantic + BM25 + scalar-filtered
candidate generation); LadybugDB = structure (expansion, paths, distance reranking, as-of
traversal). Revisit only if D7 changes *and* the node-only limitation disappears upstream.
The Lance relations table is derived state, rebuilt with the same guarantees as the snapshot.
Fact labels add a small write-side LLM cost (one sentence per relation, only on material
adjudication changes).

---

## D9. Search architecture: Graphiti-inspired, zero LLM calls on the query path

> **D98 amendment (2026-08-27).** Any Ladybug/P2 snapshot, generation,
> Cypher, or community statement in this decision is superseded. Independent
> semantic/BM25 channels, RRF, and zero-LLM query execution survive; graph
> distance/expansion now uses the bounded live PostgreSQL graph contract.

**Status:** channel/RRF/no-LLM decision remains binding; Lance-specific
placement is superseded by D94.

**Decision.** Parallel retrieval channels (semantic over PostgreSQL P1 fact
labels + claims/chunks, pg_textsearch BM25 over claims/chunks, structured
scalar lookups, registry entity resolution) fused with **RRF**;
reranked by **graph distance from focal entities** (bounded live PostgreSQL
frontier traversal) and
**evidence count**; optional cross-encoder as a flagged final stage. Composable primitives
plus named **search recipes** (`relation_hybrid_rrf`, `relation_near_entity`,
`claims_verbatim`, …). Hard rule: no LLM calls in the core search path.

**Context.** Graphiti's search stack (edge-fact embeddings + BM25 + graph traversal, RRF
default, node-distance/episode-mentions/MMR/cross-encoder rerankers, canned recipes, no
query-time LLM — how Zep reaches ~300ms P95), adapted to our store layout: their edge-fact
embedding maps to P1 (D94); their episode-mentions reranker is our `evidence_count`,
free from D2.

**Consequences.** Query latency is bounded by retrieval+rerank, not generation. Agents pick
strategies instead of assembling plumbing. Center-node reranking requires focal-entity
resolution first — the registry is on the hot path.

**Implemented default-path clarification (2026-07-30; storage amended by D94).**
A channel named hybrid must contain independent nominations: the shipped
claims/chunks hybrid is semantic + BM25 over the same P1 text, never two copies
of one vector search. Context results preserve fact/evidence/source grains.
PostgreSQL maintains ordinary P1 index entries automatically; generation
backfills and explicit rebuild/reindex remain controlled maintenance. Design
and rationale:
[`plan/designs/retrieval_design.md` §§3–5](plan/designs/retrieval_design.md) and
[`plan/analysis/retrieval_default_path.md`](plan/analysis/retrieval_default_path.md).

> **Refined by D87 (2026-08-10).** The hybrid nomination mechanics remain
> binding, but `question_context` is no longer the ordinary public operation.
> `testimony_context` owns the evidence-only form; `fact_context` owns
> adjudicated fact retrieval; `answer_context` is their pure two-envelope
> composition. There is no compatibility alias.

---

## D10. As-of traversal via projected graphs

**Status:** superseded by D98. As-of traversal uses deployment-scoped,
work-bounded PostgreSQL traversal with both clocks filtered during expansion.

**Decision.** Bi-temporal filtering during graph traversal is implemented with
`PROJECT_GRAPH_CYPHER` relationship predicates over the four temporal columns (project the
graph down to edges valid at `$as_of`, then traverse), since LadybugDB has no native temporal
query semantics.

**Context.** Verified: projected graphs accept rel-level Cypher predicates; nothing else in
the engine understands time.

---

## D11. Community detection runs externally

**Status:** superseded by D98. The system does not compute or persist graph
communities, PageRank, k-core, or WCC. D98 also removes the K `community` scope
and `community_changed` trigger; K retains entity, subtree, predicate, document,
and manual routing.

**Decision.** LadybugDB's algo extension ships PageRank, K-Core, and connected components but
**no Louvain/Leiden** (verified in `src/extension/extension_entries.cpp`). Community detection
runs as an external pass (igraph/graspologic) over the same Parquet export that feeds the
rebuild; results (community assignments, centrality) are written back to **Postgres**, keeping
the graph a projection (D6). Communities then serve as L3 refresh triggers ("claims in
community C changed") and salience priors.

---

## D12. Trigger model: per-document chain ends at L2; aggregates are debounced

**Decision.** L0→L1→L2 chain per document (Cloud Tasks). L3–L6 are *aggregate* layers
triggered by windows/debounce ("N new claims or T minutes"), with the rolling-window-delay
worker for hot files (index.md). Cloud Tasks: max 2 retries + dead-letter into Postgres;
idempotent workers keyed by content hash + processing version.

**Context.** "Trigger next layer when previous finishes" (v1) maps cleanly only to
per-document layers. L3+ summarize *across* documents; per-doc triggering of a serial
git-editing layer was the design's scaling bottleneck.

**Refined by D45.** The hot-file rolling-window-delay worker is superseded: the K compile driver
is the repo's only automated committer and compiles in dependency order, so hot files (the root
`index.md`) are simply the last DAG target, compiled once per cycle. The debounce/window trigger
model itself is unchanged.

**Refined by D56.** The idempotency discipline (content hash + processing version) extends one
level down: E2 keys on the **`extraction_input_hash`** (chunk text + the full context-bundle
fingerprint + extractor version), so re-ingesting an edited document re-extracts only the
changed chunks; embeddings key on (chunk content hash, embedding version). Same principle,
finer grain.

**Refined by D67.** "Max 2 retries" means one initial handler execution plus at most two
application retries: `processing_state.attempts` counts handler starts and its starting-point
`max_attempts` is three. Cloud Tasks retries transport delivery only; provider headers never
become the application counter or DLQ authority. Normalized backoff and budget-parking state lives
on the Postgres row.

---

## D13. LadybugDB accepted as the L6 engine (P2 after D14)

**Status:** superseded by D98. Retained only as the historical engine-selection
record; LadybugDB is not a runtime dependency or fallback.

**Decision.** LadybugDB (maintained community successor of Kuzu after Kuzu Inc. was acquired
by Apple and open-source development stopped, October 2025) is the L6 base: embedded,
columnar, Cypher, native paths, Parquet/Arrow interop, read-only multi-process mode.

**Context.** Confirmed via web research and a survey of the vendored source tree
(`plan/analysis/ladybug_capabilities.md`). Risks accepted: young fork; vector/FTS/algo extension
implementations live in a separate repo (not vendored) — irrelevant to our usage since
P1 vector/BM25 search uses PostgreSQL-native derived columns/indexes plus the
sole `chunk_search` sidecar (D94), while the Ladybug features
we depend on (COPY FROM, paths, projected graphs, read-only mode) are core and verified in
source.

**Reaffirmed 2026-08-14.** PostgreSQL 18 recursive CTEs and Apache AGE were reconsidered after
D94. Direct SQL is the simpler future candidate only if the product deliberately removes full
public Cypher. AGE credibly preserves Cypher and PostgreSQL-native backup mechanics, but its
label tables remain a duplicate projection, graph work shares the authority/P1 resource and
fault boundary, and the inspected PG18 shortest-path API does not expose the arbitrary
per-edge predicate needed to prove temporal filtering during traversal. Ladybug therefore
remains binding until measured operational pain and the recorded parity/isolation gate justify
a replacement. Analysis: `plan/analysis/postgresql_p2_graph_analysis.md`. Open, unchosen
proposal: `design/proposals/postgresql_p2_graph.md`.

---

## D14. Naming: three planes (E/K/P) replace the L0–L6 ladder

> **Refined by D47 and D73.** The three-plane naming stands. D47 collapsed K into one
> mechanism; D73 withdrew the K3 tier, so current Plane K is K1 plus K2 purpose scopes. The
> mapping below records the historical transition from the L-number design.

**Decision.** The system is described as three planes, each with its own internal sequence,
because the plane — not the number — determines the operational rules (trigger model, source
of truth, mutability, rebuild semantics):

- **Plane E — Evidence** (per-document processing writing into global ledgers; Postgres is
  truth): **E0 files, E1 chunks, E2 claims, E3 relations**; plus the **entity and predicate
  registries** as explicit cross-cutting substrate (layers *transform*, registries
  *canonicalize*).
- **Plane K — Knowledge** (aggregate, LLM-compiled, debounced; git is truth): **K1 general,
  K2 special-purpose scopes, K3 core beliefs**.
- **Plane P — Projections** (derived, no authority): **P1 search state**
  (PostgreSQL-native indexes plus `chunk_search`, D94), **P2 graph**
  (LadybugDB snapshots).

Mapping: L0→E0, L1→E1, L2→E2, L3→K1, L4→K2, L5→K3, L6→P2. Relations (E3) and the search
indexes (P1) previously had no name at all. L-numbers survive as colloquial shorthand;
"(formerly LX)" annotations are kept for one doc generation.

**Context.** Accepted objection O1 (`plan/analysis/objections.md`). The ladder implied a
single cascade of same-kind layers; in reality P2 is a projection of E3, not a level above
K3, and relations — the most load-bearing artifact — had no slot. Every recurring design
confusion was a plane-boundary violation: `claim_id`-on-edges (E3 vs P2), "each layer
triggers the next" (E rules applied to K), "is the graph rebuildable" (P semantics asked of
K). The asymmetry that the graph projection had a layer number while the vector indexes
didn't was a symptom of the same conflation.

**Consequences.** `requirements_v3` and `overall_design` reframed around planes;
`l6_graph_design.md` renamed `p2_graph_design.md`; future per-layer designs named by plane
(e2_claims, k_layers, …). O2 (collapsing K1–K3), if later accepted, becomes a change local to
plane K. Decision texts D1–D13 keep their original L-naming as historical record; the mapping
above translates.

---

## D15. Ontology: universal core + anchored extensions, on the registries

**Decision.** Users define their own ontology per problem; the system ships a small
best-effort core. Both live in the existing registries (D5) — ontology is content, not new
machinery:

- **Universal core, borrowed not invented**: ~8 entity types and ~10–15 predicates aligned
  with schema.org naming — *familiar, schema.org-aligned names + registry-rendered
  descriptions/examples* (LLMs interpret labels by pretrained semantics, so meaningful names
  beat arbitrary ones; **no measured schema.org-vs-good-synonym delta is claimed**). Concrete
  seed core fixed in D18.
- **Extension rule — extend, never fork**: every user-defined type declares a core parent
  (`ResearchPaper ⊂ Document`); predicates may too. This keeps blocking, graph queries, and
  cross-scope retrieval working at the core level over any custom domain.
- **Domain/range constraints** on predicates (`works_at: Person → Organization`) —
  lightweight typed columns that mechanically reject a class of extraction hallucinations.
- **Prompts render from the registry** (types/predicates/descriptions/examples): defining a
  scope = editing rows, not prompt engineering; prompt-version tracking (D12) captures
  ontology changes.
- **Deliberately not OWL**: parent-links + domain/range replicate most benefits without
  permanent reasoner/tooling cost. User-supplied OWL can be imported into the registry.

**Context.** Multiple K2 scopes are domain ontologies in disguise; a fixed universal ontology
either bloats or strangles them. The `other:` escape (D5) becomes the discovery/promotion
funnel. (An external-authority resolution tier was considered and later dropped — see D20.)
Three speeds, one registry: core (slow, each element a commitment) → scope extensions (fast,
each an experiment) → `other:` (ungoverned, monitored). Analysis:
`plan/analysis/entity_registry.md`.

**Consequences.** Adding types/predicates = inserting rows. Retyping is visible
through the live PostgreSQL graph views without a graph rebuild (D98). Only splitting heavily-used types/predicates is expensive —
hence the small core. Seed lists and constraint tables go to `registries_design.md`.

---

## D16. One graph, many lenses: scopes never get their own graph

> **D98 amendment (2026-08-27).** Scopes share the live PostgreSQL graph and
> entity space. `PROJECT_GRAPH_CYPHER`, Ladybug/P2 rebuilds, and materialized
> filtered graph snapshots are removed; `scope_interests` is a query/compile-
> time predicate and metadata footprint over live graph/fact views.

**Decision.** Multiple K2 scopes (projects, team profiling, …) share one live
PostgreSQL graph and one entity space. Scopes get ontology extensions (D15)
and query/compile-time lenses declared through `scope_interests`; the lens
selects predicates and metadata from shared live graph/fact views. It never
creates another graph or materialized graph-data snapshot. A future
performance accelerator requires a separate measured decision and cannot
become truth or weaken deployment isolation.

**Context.** Separate per-domain graphs would re-fragment identity — the exact disease the
registry cures — and kill cross-scope queries ("which team members worked on projects
connected to X?"), which are the point of having a graph. Plane discipline: K2 scopes are
consumers of plane E, not owners; a scope owns its compiled markdown, never facts.

**Consequences.** New scope = git directory + registry rows (predicates/metadata
lens) + extraction interests; never a new database. Rule of thumb: **scopes multiply;
truth doesn't.** Scope-sharing applies *within* one deployment only — separate
deployments (assistant, agency, client projects, …) are fully
independent instances with separate entity spaces (`registries_design.md` §1, deployment
model).

**Refined by D50 (trust model).** The former access-isolation arm (filtered
snapshots plus API-level authorization) is withdrawn: content-level
authorization inside a deployment is a library non-goal — a deployment is one trust domain,
and data with a different trust boundary belongs in a **separate deployment** (this decision's
own last sentence, promoted to the isolation mechanism). D98 also removes the
filtered graph-snapshot performance arm.

---

> **D17–D30 provenance.** D17–D24 formalize the entity-registry research
> (`plan/analysis/registry_research/SYNTHESIS.md`, objection O5); **D25 records the rejection of the
> value-gate mechanism** (O3 premise accepted, gate-as-answer rejected —
> `plan/analysis/value_gate_research/SYNTHESIS.md` + `plan/analysis/claimify_research/SYNTHESIS.md`);
> **D26–D30 are withdrawn-in-place** (folded into D25). Both
> efforts read 12 systems at source + literature, with adversarial fact-checkers. Where a
> number is involved it is a **placeholder to be measured on a golden set / corpus slice**, not
> a committed constant — the spikes are listed in each SYNTHESIS §5.

## D17. Canonical resolution tier cascade (T0–T4), block-loose / decide-tight

**Decision.** One authoritative entity-resolution cascade, replacing the scattered/folklore
thresholds: **T0** exact match on the LLM-emitted canonical name form (§5/D19) → **T1** fuzzy
*blocking* (`pg_trgm` GIN, recall-first low floor — candidate generation, NOT a decision) →
**T2** phonetic (Daitch-Mokotoff, **not** Soundex) → **T3** embedding similarity (PostgreSQL P1, residue
only) → **T4** LLM adjudication (small→frontier) on the ambiguous middle band → human review for
high blast-radius. **Registry-self-contained — no 3rd-party external-authority tier (D20).** Each
tier's accept/reject bands are **per-type, golden-set-measured, versioned config** stamped with
`resolver_version`. No threshold ships without a per-type precision/recall curve.

**Context.** JW≥0.92 / cosine≥0.88 were folklore: JW 0.92 is Splink's per-field Bayes *evidence
level*, not an accept bar; benchmark spread (Magellan 98.4 clean vs 43.6 textual) proves no
global constant works. Graphiti independently arrived at the same block-loose/decide-tight shape.
(R2; refines D4.)

**Consequences.** LLM cost scales with ambiguity. Blocking sets a hard recall ceiling, so cheap
tiers *escalate* near-misses, never auto-reject. Feeds O6 (every threshold needs the golden set).

**Refined by D95.** T0 exact lemma **never** auto-merges: it only lists
distinct candidate ids. T3 (profile embedding) may accept repeats; T4
handles empty/conflict/many candidates. The same spelling may be two
`entity_id`s. Profile text is T3/T4 evidence, not the identity key.

**Amended by D100.** The current T4 is one joint, match-biased binary call on
the configured simple model. It selects a candidate from the bounded snapshot
or returns `new`; the small→frontier ladder above is historical.

**Amended by [D167](#d167-conservative-recognition-split-early-merge-late).** T4 is a calibrated System One Jev `Choice` over the bounded
snapshot; it matches only above the versioned `t4_match_accept` threshold and
otherwise mints. The match-biased generative call above is historical.

## D18. Ontology seed core — 8 types + 14 predicates, schema.org-anchored, domain/range not OWL

**Decision.** Seed core: 8 entity types (`Person`, `Organization`, `Place`, `Document` (a root
anchored to schema.org `CreativeWork`), `Event`, `Concept`, `Project`, `Product`) + 14 predicates with
`subject_type`/`object_type` columns
(`works_for, member_of, affiliated_with, located_in, part_of, authored, created, about,
knows_about, knows, participated_in, works_on, founded, related_to`). `related_to` is the
predicate-side core parent for extend-never-fork (D15). Time is bi-temporal edge metadata, never a
predicate or Date-node. Enforce domain/range exactly as Graphiti's `edge_type_map[(src,tgt)→[rel]]`
— the only structural ontology gate any surveyed production system ships. Schema.org property
mappings get a spot-check before freezing.

**Context.** Concretizes D15. Graphiti's `edge_type_map` is the validated mechanism; Cognee loads
OWL but enforces no domain/range. The "familiar names help extraction" claim is true in spirit
(pretrained semantics) but no measured schema.org-vs-synonym delta is asserted. (R5.)

**Consequences.** Work-shaped concepts (Task/Decision/Goal) stay out of the core but ship as a
system-provided **extension pack**, enabled per deployment — full entity status without a core
commitment; `Decision` standing rides on bi-temporal relations, so reversals are ordinary
supersession (`registries_design.md` §4, extension packs).

**Scope clarification (D41).** "Time is never a predicate or Date-node" governs the **relation/graph**
representation of time. A claim's immutable asserted-validity interval (D41) is *claim metadata*, not
a relation object/predicate or a Date-node, so it is fully compatible — D18 is unchanged.

**Refined by D64.** The seed core is now 8 types + **16** predicates: `uses`
(Person | Organization → Product) and `reports_to` (Person → Person) promoted from the
registries §4 watchlist — the first watchlist graduations. Everything else here is unchanged.

**Refined by D69.** The eight roots, all required/behavior-bearing row values, and all concrete
signatures are fixed by the inline registry manifest. `Document.parent_type = NULL` and its
`schema_org_ref` is `https://schema.org/CreativeWork`; `CreativeWork` is not a registry row.

**Refined by D96.** Entity types and domain/range as a write gate are
**withdrawn**. Predicates remain (D5). Dual-role facts are two ids; no
Organization hat is required for “works for me.”

## D19. Coref is satisfied inside the E2 extraction call (no dedicated model)

**Decision.** Coref is the guarantee that no claim leaves E2 with a dangling pronoun — satisfied
**inside the E2 extraction call, for all languages** (the LLM reads the chunk/document and writes
claims with referents resolved). **No dedicated coref model or pre-pass** (CorPipe/CorefUD).
Rationale: the extraction LLM is already called, so coref — a per-mention understanding task —
rides that call at ~zero marginal cost; a separate model would be a separate pass, separate
infra, and (CorPipe) a CC BY-NC-SA licensing exposure, to do something the LLM already does.

**Context.** Same family of decisions as entity typing (`registries_design.md` §4): per-mention
understanding (typing, coref, name-canonicalization) is free with extraction; only *at-scale
matching against the registry* (fuzzy/phonetic/embedding) needs non-LLM tiers. 6/6 surveyed
systems do coref in-call. The earlier "dedicated coref beats LLM by ~13 CoNLL F1" finding
compared older/constrained LLMs, not a frontier model extracting with full context; Czech and
other inflected languages are well-served by frontier LLMs in-context. (R1, R3; refines D4.)

**Consequences.** Cross-*document* coref ("the CEO" referring to an entity introduced in another
document) remains an open recall gap — it is not solved by intra-document coref of any kind
(LLM or model). If a *future* deployment's language is genuinely poorly served by frontier LLMs
(a low-resource language — not Czech), a specialized model could be reconsidered as a
per-deployment alternative — a documented option, not part of the system.

## D20. No 3rd-party external-authority tier — resolution is registry-self-contained

**Decision.** Entity resolution does **not** depend on 3rd-party external registries (Wikidata,
OpenAlex, DOI, ORCID, LEI, …). Identity is resolved entirely from the system's own data via the
T0–T4 cascade (D17). The earlier "tier-0 authority" idea is **dropped from scope.**

**Context.** Two reasons. (1) **Coverage:** public registries only know publicly-notable entities
(listed companies, published researchers, papers) — near-zero coverage for the actual target
deployments, whose data is internal/private/domain-specific (a manufacturer's internal systems,
a personal assistant's contacts, statutes, internal projects). (2) **Dependency:** they put an
external, rate-limited, license-encumbered service on a core write path for little return. The
research (R4) recommended them as an *optional, never-gating accelerator*; for these deployments
that accelerator rarely fires, so the simplicity of dropping it wins.

**Consequences.** The cascade starts at T0 = exact match on the LLM-emitted canonical name form.
The genuinely valuable "authority" case is **internal/domain authoritative IDs** (a source
system's own keys, legal citations) — *not* 3rd-party registries; that is a **future
per-deployment connector** (a documented alternative, not part of the system), which would attach such IDs as aliases (never as the
canonical `entity_id`). No `external_ids` table ships now.

## D21. Clustering algorithm + incremental procedure + reversibility records

> **Partially superseded by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30).** The decide stage (HAC distance-cut on
> profile-embedding cosine inside connected-component blobs), the black-hole re-split and
> nDR neighborhood re-decision are replaced by Jev pair verdicts in a periodic job over
> entities whose profile changed. Still binding: never chain pairwise guesses (now: merge
> only on a direct verdict between the two current roots), and the reversibility records —
> append-only `resolution_decisions`, `merge_events` snapshots, `merged_into` redirects and
> exclusion edges.

**Decision.** Decision clustering = **connected-components-to-gather** (with a black-hole guard:
raise threshold + repartition above component size T) → **HAC distance-cut inside each blob**
(never bare transitive closure; never Louvain/Leiden for ER — that's D11 community detection).
Write-path incremental = max-both assignment + **nDR n=1** (re-cluster only the 1-hop neighborhood;
order-independent; n=2 only when a hub is touched). Reversibility state lives **only in Postgres**:
`resolution_decisions` (append-only, `superseded_by`), `merge_events` (append-only, pre-merge
membership snapshot), `merged_into` redirect chain, optional negative/exclusion edges. ~~A
generic-identifier guard (Senzing) down-weights + re-evaluates an alias that suddenly links many.~~
**Superseded by D103** (the guard, its table, and its ranking input are removed; the
promiscuous-signal concern moves to T3/T4 and `resolution_exclusions`).
P2 rebuild (D7) re-points edges on merge/un-merge for free.

**Context.** No OSS system (Splink/dedupe/Zingg/Graphiti) ships un-merge — building it in Postgres
is correct, not over-engineering. dedupe uses exactly HAC `linkage(centroid)`+`fcluster(distance)`
+ a `max_components` guard. (R8.)

## D22. Golden-set + evaluation plan

> **Extended by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30).** The golden-set method also calibrates the identity
> convergence thresholds: human-labelled entity pairs, Wilson lower bounds on the precision
> of Jev `same` (merge) and `different` (cannot-link) verdicts, recorded per question
> version and served model.

**Decision.** Two **separate** assets: a **golden EVAL set** (unbiased, measures P/R, tunes
thresholds) and a **training set** (built only if a learned matcher is ever added; AL-sampled,
biased, never used to measure). The eval set: ~200 human-verified labeled pairs/type (~100 hard
positives incl. synthetic father/son/inflection/married-name + ~100 hard negatives; ~400/type for
auto-merge-critical types), blocking-stratified positive over-sampling, **Wilson** CIs, per-tier
metrics, and a canary regression harness re-run per `resolver_version`. **Break the circularity:**
the cascade/LLM may *propose* candidate pairs, but measurement labels must be **human-adjudicated**.
The eval plan also covers the **retrieval half of O6** (recall@k per search recipe, rerank-weight
tuning, contradiction-detection precision). A learned matcher + active-learning training loop are
a documented **optional extension** of the cascade (D17), kept strictly separate from the eval
set — the core design resolves with the deterministic + LLM tiers, not a learned matcher.

**Context.** Closes O6's ER half concretely; the same eval set also seeds E2 Selection's
claim-verifiability golden set (D25 — junk-control moved to in-call Selection, not a salience gate).
(R7, O6.)

## D23. Registry scale & schema

**D153 amendment (2026-11-12).** UUIDs are opaque read coordinates; current
writers mint UUIDv4 and supply no ID-derived partition timestamp. The UUIDv7
pruning promise in PostgreSQL schema §12 is replaced by explicit linear
partition probing unless an exact recorded partition coordinate is available.
No ID/key migration, guessed time bound or routing registry is introduced.
Partition families, keys and their remaining policies below survive.
See [D153](#d153-shared-eligibility-and-candidate-constrained-provenance).

**Decision.** D94 amends the partition estate to exactly eight parents. Six large append-only tables use
monthly RANGE partitions managed by `pg_partman`: `mentions(created_at)`,
`resolution_decisions(decided_at)`, `chunks(created_at)`, `chunk_claims(created_at)`,
`claim_extraction_decisions(decided_at)`, and `testimony_currency_events(occurred_at)`.
`claims` becomes non-partitioned so its current-testimony HNSW/BM25 indexes
form one global retrieval corpus; pg_textsearch partition-local statistics
cannot provide one comparable cross-month BM25 rank. Two evidence joins use static HASH partitions:
`relation_evidence` by `relation_id` with PRIMARY KEY (`relation_id`, `claim_id`), and
`observation_evidence` by `observation_id` with PRIMARY KEY (`observation_id`, `claim_id`). Each
HASH parent has 64 migration-created children; 64 is a measured starting point, not a committed
constant. The hot partitioned tables remain btree-only to cap write amplification.

Do **not** partition `entities`/`aliases` (the blocking targets, ≤10⁷). Under D68's
schema-/database-per-deployment contract, the blocking GIN indexes are single-column:
`ix_entities_name_trgm` on `entities USING gin (normalized_name gin_trgm_ops)`,
`ix_aliases_lemma_trgm` on `aliases USING gin (normalized_lemma gin_trgm_ops)`, and
`ix_aliases_lemma_dm` on `aliases USING gin (daitch_mokotoff(normalized_lemma))`. The alias key is
`normalized_lemma`, not `normalized_name`. Keep the btree composite
`(subject_entity_id, predicate[, object])` on `relations`. Supersession + tiers T0–T2 run in
Postgres authority; embedding tier T3 uses the current derived vector on the
canonical entity/profile row (D94). The HNSW columns share the database but are
not exposed through the public authority surface. Load-test a representative corpus
slice before revising partition cadence, HASH child count, or index choices. Size row counts and
the load test against full, ungated extraction volume (D25).

**Context.** Monthly partitioning fits append-only rows whose transaction time correlates with
their access path. It does not fit `relation_evidence`: evidence for one relation accumulates over
that relation's lifetime, so month cannot prune the hot `relation_id → evidence` lookup and cannot
support the evidence-once primary key. HASH partitioning makes that lookup prune to one child and
lets Postgres enforce the pair uniqueness directly. The static observation-evidence family uses
the same access pattern. The large evidence tables are never fuzzy-scanned; fuzzy blocking stays
on the unpartitioned registry targets. (R9; `postgres_schema_design.md` §§9, 9.A, 12.)

## D24. Review tooling — build a thin Postgres-backed cluster-review queue

> **Amended by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30).** Merge proposals are now entity *pairs* whose Jev
> `same` verdict qualified but could not be applied automatically (auto-merge disabled, or
> hub/closure guard); HAC cluster proposals are retired. A `not_merge` verdict also records
> a human cannot-link. The queue store, append-only verdicts and `expected_impact` ranking
> remain.
>
> **Amended again by D166 (2026-12-02).** Identity has no review path: the job writes no
> merge proposals and unmerge no ripple items, setup retires every pending or deferred
> `merge_cluster` item and unmerge-ripple `split_cluster` item, and
> explicit pair decisions (stored actor `human`, meaning an explicit decision recorded
> by a principal, with the caller's principal) replace `not_merge`. The queue keeps its non-identity kinds.
> *Amended 2026-12-03 (D166 simplification):* explicit decisions record no principal;
> `human` means "an explicit decision".

**Decision.** **Build** (don't adopt as system-of-record) a thin CLI cluster-review queue over
Postgres; no OSS tool offers cluster-queue + append-only reversible verdicts + provenance +
blast-radius gating. Review **clusters, not pairs** (pairwise is quadratic); route only the
`expected_impact = blast_radius × (1 − confidence)` middle band to humans; high-degree hub merges
never auto-accept. Borrow Splink's waterfall (evidence panel), Zingg's 3-way verdict (ergonomics),
OpenRefine's cluster-card-with-exclude (interaction). Every action appends a reversible,
provenance-stamped, redirect-preserving record (D21). The design is the CLI queue; a web UI /
Argilla is an optional addition if review volume ever justifies it, not part of the core design.
(R10.)

**Amendment (2026-09-03, D107).** The queue gains a `temporal_window` item
kind for discrepancies between a fact's adjudicated verdict window and its
evidence-derived occurrence window. Its verdict is an append-only, reversible,
provenance-stamped record — target fact, seed claim, old and new canonical
bounds with bases, rationale, reviewer, reversal linkage — checked against
invariants (a start may move earlier, never later; no endpoint moves past a
neighbouring slice; a closed end is never reopened) and replayed
idempotently after caps and retractions. Full contract:
`plan/designs/temporal_clocks_design.md` §4.3.

**Amendment (2026-09-24, D108, PR #460).** The `remember review` CLI
(`review list`, `review decide`) is deleted, including its internal-ops
path; no command exposes the queue to humans. The engine's review-queue
store and its append-only, reversible verdict records remain; adjudication
is autonomous (D3/D43/D107).

## D25. No pre-extraction value/salience gate — junk-control is in-call at E2 Selection + D2

**Decision.** There is **no E1.5 stage and no value/salience gate**. Plane E is `E0 → E1 → E2 → E3`;
every document that survives chunking is fully extracted. Junk-control moves to where junk is cheapest
and safest to identify: **E2 Selection** (Claimify proposition-level verifiability KEEP/REWRITE/DROP,
in-call, zero marginal LLM calls — the ablation-proven highest-leverage stage, element-coverage
macro-F1 83.7→54.4 when removed) and **D2** (corpus redundancy collapses into one relation +
`evidence_count`, so duplicate *facts* cost nothing in the graph). Exact-content-hash dedup remains as
the **D12/D7 idempotency** mechanism (a `content_hash` short-circuit at the worker boundary), never as a
value tier. The E0 **PageIndex section path/role is fed into the E2 call** so Selection can drop
references/boilerplate/intro/conclusion at proposition grain (the structural signal is *absorbed into*
extraction, not used as a binary pre-skip).

**Context.** O3's *premise* (most raw content is low-value; junk poisons downstream) is **accepted**;
its proposed *mechanism* (a pre-extraction gate) is **rejected**. The only "value" rung (a distilled
salience classifier) is unbuilt and golden-set-dependent; the novelty rung is a corpus-scale ANN at 10⁸
claims (the gate's own #1 self-defeat risk — it becomes a new fleet-scale stage); the honest cost lever
is ~1.5–2×, not 10×, and the 10× lived entirely in the DEFERRED tier whose two Postgres state tables +
transactional outbox + `SKIP LOCKED` queue + heartbeat reconciler + four promotion triggers are pure
complexity for that 1.5–2×. Claimify's Selection ablation makes the in-call verifiability filter the
highest-leverage junk control and it is free; D2 already neutralizes redundant-fact cost. The gate also
concentrated the system's highest-severity correctness risk (the zombie-fact / supersession-skip case —
silently withholding the only superseding evidence) and the circular never-defer-by-predicate problem;
extracting every section removes that failure mode at its root. (O3 premise; value_gate_research V1–V6;
claimify_research C4/C8.)

**Consequences.**
- Plane E reverts to `E0→E1→E2→E3` (`overall_design.md` §4). Paying E2 on everything is the ~1.5–2× the
  gate would have saved; Selection's in-call precision means that spend buys *clean* claims.
- **R9 / D23 re-stamp:** the three 10⁸ tables (`mentions` / `resolution_decisions` /
  `relation_evidence`) are sized against **full extraction** again (`f_full = 1`); the favorable gate
  shrink is withdrawn and R9's partition/index load-test plans against ungated volume.
- The E1.5 design doc is retired; `plan/designs/e2_e3_claims_relations_design.md` §4 records the
  non-goal (why there is no value gate) and what handles junk instead.
- The recall-conservative discipline (defer-don't-DROP) relocates one grain down, to E2 Selection (the
  claim-layer D35 proposal): conservative KEEP bias, never-drop lexical classes, `kept_flagged` (no hard
  delete), DROP ledger, per-fact canary CI.
- **Future option (documented, not built):** if a corpus slice ever shows extraction cost is dominated
  by structurally-skippable sections, a *trivial deterministic* section filter
  (`pageindex_node_type NOT IN {references, bibliography, nav, boilerplate, legal}` on E2 entry — no
  classifier, no ANN, no defer machinery) is the cheap add-back, gated on a measured break-even. This is
  explicitly **not** a smart gate.

## D26. *(withdrawn — folded into D25)*

Was "the gate is a nested cheap-first cascade" (T-dup → T-struct → T-novel → T-salience). Withdrawn
with the gate (D25). The cheap-first philosophy survives unchanged in D4 (supersession) and D17
(resolution). Exact-content-hash dedup survives as plain D12/D7 idempotency, not a value tier.

## D27. *(withdrawn — folded into D25)*

Was "defer decision is durable, versioned Postgres state." There is no defer decision; the
`gate_decisions` / `document_extraction_state` / `salience_gate_versions` tables are not built.

## D28. *(withdrawn — folded into D25)*

Was "lazy promotion triggers." No DEFERRED tier, so no promotion. K2 scope-interest (D16) remains a
query/compile-time selection over fully-extracted facts, never a promotion trigger.

## D29. *(withdrawn — folded into D25)*

Was "defer-don't-DROP recall envelope." The recall-conservative discipline relocates one grain down to
E2 Selection (the claim-layer D35 proposal): conservative KEEP bias, never-drop lexical classes,
`kept_flagged` (no hard delete), an append-only DROP ledger, per-fact canary CI — defer-don't-DROP at
the proposition grain, where junk is actually identifiable.

## D30. *(withdrawn — folded into D25)*

Was "gate cost & break-even discipline." No gate to cost. The break-even discipline survives as a
property of E2 spend (the claimify cost model) and of the documented trivial structural-skip add-back
(D25, future option).

---

> **D31–D35 provenance.** D31–D35 formalize the Claimify E2 research
> (`plan/analysis/claimify_research/SYNTHESIS.md`, the de-contextualization + claim-level-selection
> effort); the binding design is `plan/designs/e2_e3_claims_relations_design.md`. Numbers/thresholds
> are placeholders to be measured on a golden set / corpus slice (see that SYNTHESIS §4 spikes).

## D31. E2 is a Claimify-staged extractor over a context bundle (two calls)

**Decision.** Claim extraction runs over a **context bundle** (target chunk + document header +
PageIndex section path + the E1 context prefix + ±N same-section neighbour chunks + entity hints),
never a bare chunk. The model does three jobs: **Selection** (keep only specific, verifiable
propositions; drop opinion / advice / hypothetical / generic / intro-conclusion / lack-of-info; keep
only the verifiable span of a mixed sentence), **Disambiguation/decontextualization** (resolve
references from the bundle and *only* the bundle; add the minimum context; discard when there is no
confident reading; coref in-call per D19), and **Decomposition** (atomic, attribution-preserving
claims). It runs as **two calls** (Selection separate from a fused decontextualize + decompose + ground
call); a one-call collapse is permitted only after an ablation. The literal three-calls-per-sentence
loop is not used at scale.

**Context.** Refines D4 (cheap-first) and realizes D19 (coref in-call). Selection is split out because
it is the highest-leverage stage and carries the opposite instruction to decontextualization. Design +
worked example: `plan/designs/e2_e3_claims_relations_design.md`. (C1–C8.)

**Refined by D58 (batched extraction).** The two-call shape applies to a **batch window** (a
section's contiguous chunks in one call pair) exactly as to a single chunk — the window is the
extraction unit, the calls are still two; bookkeeping stays per-chunk (per-chunk
`processing_state` commits keyed by `extraction_input_hash`; the batch's calls billed to the
claiming row — refined 2026-07-18).
`e1_chunks_design.md` §6.

## D32. Claim grounding is layered and dual-field, not verbatim-substring

**Decision.** A claim stores both a standalone `claim_text` and a verbatim `source_span` + character
offsets, plus an `added_context[]` list naming each added substring's bundle source. Acceptance layers,
cheapest first: (1) deterministic **anchor** — the source span is a real slice of the chunk; (2)
deterministic **window-membership** — every content token in non-empty added text must occur in the
union of source-derived bundle elements, while only a closed set of functional scaffolding tokens may
be absent and the declared source tag remains advisory provenance (rejects fabrication, not
mislabeling); (3) an in-call **entailment self-verdict** (incl. the "*X said* Y entails *X said Y*,
not *Y*" rule); (4) a **sampled independent** entailment audit (never per-claim). Replaces the
verbatim-substring gate, which is incompatible with decontextualization. No external knowledge.

**Context.** A decontextualized claim is a rewrite, so it is never a verbatim substring; grounding must
be provenance + entailment, as every surveyed decompose-then-verify system does. (C6.)

**Amendment (2026-07-29, union grounding).** Layer 2 searches the TARGET CHUNK slice, deterministic
document header, both available same-section neighbours, and stored context prefix as one
source-derived membership union. `added_context.source_kind` is still persisted as a best-effort
pointer but cannot veto a verbatim union match. The #161 GLM-5.2 smoke loss ledger supplied the
production evidence: 371 of 411 grounding rejections were `added_context_unverified` mislabel
deaths; sampled correct decontextualizations added names present in TARGET CHUNK turn lines but
tagged them `header` (258) or `prefix` (99), and only 27 claims from 19 documents survived.
**Section summaries remain outside the union (the stored prefix, though LLM-derived, is a designed union member per D79's accepted second-order channel); D79 consumption
rules are unchanged.**

**Amendment (2026-07-29, token-tolerant union grounding).** Layer 2 checks an addition at token
grain instead of requiring its whole connective phrase to occur verbatim. It tokenizes Unicode words
and punctuation and splits possessives (`Caroline's` → `caroline` + `'s`). Every token must either
occur case-insensitively at a word boundary somewhere in the same source-derived union or belong to
this closed functional allowlist:

- attribution scaffolding: `said`, `says`, `saying`, `asked`, `asks`, `told`, `tells`, `mentioned`,
  `mentions`, `wrote`, `writes`, `according`;
- pure function words: `that`, `the`, `a`, `an`, `of`, `to`, `in`, `on`, `at`, `and`, `or`, `is`,
  `was`, `were`, `be`, `been`, `she`, `he`, `they`, `her`, `his`, `their`, `it`, `its`, `this`,
  `these`, `those`, `with`, `for`, `as`, `by`, `from`;
- punctuation: `,`, `.`, `:`, `;`, straight or curly single/double quote tokens, and `'s`.

Empty or whitespace-only additions are no-ops. **Numeric tokens are never allowlisted**: a number
such as `2022` must occur in the union or the addition is rejected, preserving #158's rule that a
computed date cannot enter claim text through `added_context`. Proper names and every other content
noun, verb, or adjective likewise always require a union match; `Melanie` therefore passes beside
the colon in a `Melanie:` speaker label, while an absent `Paris`, `pride`, or `parade` does not.
The preserved invariant is that **every content token of every addition remains traceable verbatim
(ignoring case) to source-derived bundle text**. The allowlist can supply grammar and
attribution/decontextualization connective tissue, never outside facts.

This amendment resolves a measured contradiction in the conv-26 GLM-5.2 E2 07h loss ledger:
of 144 `grounding_rejected` decisions, the dominant class (about 40–60%) was scaffolding the prompt
itself mandates — preserve attribution ("X said Y") and resolve pronouns/possessives — rejected only
because exact connective strings such as `said` (13 rows), `Caroline said` (9), `said she` (7), or
`Caroline's` (5) did not occur whole in a bundle element. Thirteen empty additions were also rejected
despite adding nothing. Gold facts died as a result: the source turn `Melanie: Yeah, I painted that
lake sunrise last year!` yielded a correct attributed claim, then layer 2 rejected
`Melanie said, ` because the source used a speaker-label colon. Token-grain matching admits that
prompt-required scaffolding without weakening content or numeric traceability. Rejections still drop
the claim and are ledgered; `edit_detail.failed_tokens` names the tokens that failed.

**Amendment (2026-09-11, own valid-time exemption).** Layer 2 gains one traceable exception to
the numeric rule so the D41 amendment of the same day can write a resolved date into claim text.
Before tokenizing an addition, the gate removes exact occurrences of the ISO renderings of the
claim's *own* parsed `claim_valid_*` bounds, tied to the stored precision: `day` → `YYYY-MM-DD`,
`month` → `YYYY-MM`, `year` → `YYYY`, `quarter` → both calendar bounds as `YYYY-MM-DD`/`YYYY-MM`,
`open` → the start as `YYYY-MM-DD`/`YYYY-MM`/`YYYY`, `instant` → the model's ISO strings verbatim
and their UTC parse; `unknown` precision exempts nothing. Every remaining numeric token still needs
a union match, so a day written against a year-precise bound, a differently spelled date, or a date
with no structured bounds is rejected exactly as before. The invariant becomes: every content token
of every addition is traceable verbatim to source-derived bundle text **or** is the rendering of
the claim's own structured valid time, which is itself derived from the document header anchor.
The functional allowlist also admits the temporal connectives `since`, `until`, `between`, and
`during` that the prompt asks the model to write around a date. Extractor generation
`temporal-anchor-4`.

**Refined by D65 (media).** For media-derived documents grounding is **two hops**: the anchor
(layer 1) proves the claim derives from the *representation* (document.md); it cannot prove the
ASR heard or the VLM saw correctly. The layer-4 sampled audit therefore becomes
**modality-aware** — the auditor listens to the referenced time interval / looks at the
referenced frame or region, never only the derived Markdown (which would grade the converter
against its own output). `plan/designs/media_design.md` §4.

## D33. E2 selection-drops and decontextualization edits are append-only, versioned state

**Decision.** Every Selection drop (with reason) and every decontextualization edit is written to an
append-only, version-stamped `claim_extraction_decisions` table. Rebuild reads stored claims +
decisions and never re-calls the model (the LLM rungs are replay-from-storage, like any
non-deterministic stage — D7); the per-chunk worker is idempotent on content-hash + extractor version
(D12). Drops become auditable and recoverable (a better prompt re-examines only the drop set), and the
eval metrics come for free.

**Context.** The same durable-state discipline the resolution and supersession layers use, applied to
the extraction transcript. (C8.)

**Amendment (2026-07-27, issue #161).** The transcript also records the Claimify-stage losses that
were previously silent: `claimify_omitted` (a kept span the model returned no claim for — including
spans not verbatim-findable in the document, which formerly vanished traceless) and
`grounding_rejected` (a returned claim a D32 gate rejected, with the gate named in `edit_detail`).
Accounting rules: every returned claim independently ends accepted or rejected; every keep with no
range-attributable returned claim gets exactly one omission row; orphan rejections suppress no
omission. On D56 zero-claim reuse the prior transcript is copied forward — the `no_info` marker is
fabricated only when the prior transcript is itself empty. Detail:
`plan/designs/e2_e3_claims_relations_design.md` §3 amendment.

## D34. E2 Selection is the value filter — there is no pre-extraction value gate

**Decision.** Junk-control lives at the **proposition grain**, in-call: Selection (D31) decides
**verifiability** — not relevance (handled by K2 scope views, D16) and not ambiguity (the
disambiguation step). Together with **D2** redundancy-collapse (duplicate facts → one relation +
`evidence_count`) and exact-content-hash idempotency (D12), this replaces the pre-extraction value/
salience gate, which is **not built** (D25). Selection's metrics stand alone.

**Context.** The chunk-level value gate (former D26–D30) was over-engineered for a ~1.5–2× lever and
concentrated the worst correctness risk; the in-call verifiability filter is cheaper, safer, and
ablation-proven. (D25; value_gate_research; claimify_research C4.)

**Refined by D59.** The opinion-drop narrows to *unattributed* opinion: a stance attributed to a
resolvable holder is a verifiable proposition about the holder and is kept, normalizing to a
holder-anchored observation. Verifiability remains the keep/drop line — attribution is what
makes a stance verifiable.

## D35. Selection recall envelope (defer-don't-DROP, one grain down)

**Decision.** Because a Selection drop is a hard delete with no second-copy net for a uniquely-attested
fact, Selection biases **conservative KEEP**; protects **never-drop classes** (quantities, dates,
named-entity + predicate, change-of-state language) regardless of phrasing; offers a low-confidence
**`kept_flagged`** outcome (mark-for-review, not delete); records all drops in the D33 ledger for
version-filtered re-examination; and is tuned against **per-fact** false-drop (canary CI), never a
corpus average.

**Context.** Mirrors the recall-conservative discipline the dropped gate carried (former D29), relocated
to the grain where junk is actually identifiable. (C4; D33.)

---

> **D36–D40 provenance.** D36–D40 formalize the E0 (document layer) + corpus-filesystem analysis
> (`_feature_planning/e0/` — Claude + Codex). Binding design: `plan/designs/e0_files_design.md`.
> Numbers/choices are starting points to measure (CLAUDE.md), not committed constants.

## D36. E0 is the document layer — a chain of idempotent sub-workers, not a renumber

> **Refined by [D140](#d140-declared-effective-periods-section-keys-and-version-aware-references) (2026-09-30).** The `crossref` sub-worker's rows now belong to a
> source *version*, may name source and target sections by key, bind their target
> `floating` or `pinned`, and come either from extraction (`origin = extracted`, the
> rungs designed here) or from a caller-supplied reference set that this sub-worker
> materializes (`origin = supplied`). Kinds gain `refers_to`, `amends` and
> `implements`. The sub-worker chain and its idempotency rule remain binding.

**Decision.** E0 stays a single product layer (*files / structured document*) implemented as a short
chain of separately-idempotent, separately-observable sub-workers: **ingest** (store raw + hash) →
**convert** (raw → Markdown) → **structure** (PageIndex tree + roles + spans + summaries + placement
hint) → **crossref** (citations / document links). PageIndex post-processing is **not** promoted to a
top-level stage; E1/E2/E3 are **not** renumbered.

**Context.** The E-numbers name *product layers* (files → chunks → claims → relations); PageIndex
structure is metadata *about the document*, before chunking, so it belongs to E0. Renumbering would
churn every doc that references E1–E3 for no architectural gain (the L→E rename cost is the cautionary
precedent). Each sub-worker keys idempotency on `content_hash + its own version` (D12) so a single
config change doesn't rerun the whole chain.

**Consequences.** E0's output contract is unchanged (durable artifacts + queryable structure, ready
for E1). Operational complexity is handled by decomposition, not numbering.

## D37. E0 storage split — GCS holds bodies, Postgres holds the index; ID-addressed; mount-ready

> **Amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** The immutable raw/artifact authority split and
> ID-addressed E0 keys remain. Customers mount P3 copies of originals and reader
> derivatives; separate raw/artifact mounts are no longer the consumption contract.

> **Refined by D51.** The raw bucket's "never mounted" arm is reversed: raw is now mounted
> read-only but **off the navigation path** (explicit pointers only), with mandatory data-access
> audit logging and mime-routed storage classes (so "cold" is no longer blanket). The storage
> split, ID-addressing, and Postgres-metadata rules below are unchanged. Rationale in D51 and
> `e0_files_design.md` §2/§5.
>
> **Refined by D55.** `content_hash` identifies a document **version** (deduplicated as a
> content object); the *logical document* is a **lineage** identified by connector-native
> `(source_kind, source_ref)`, with append-only version rows. The GCS layout
> (`<doc_id>/<content_hash>/…`) already anticipated exactly this. `UNIQUE(deployment,
> content_hash)` moves to the content-object/version level. Rationale in D55 and
> `evidence_lifecycle_design.md` §2.

**Decision.** Two GCS buckets per deployment: a **raw** bucket (immutable originals, cold, strict
IAM, **never mounted**) and an **artifacts** bucket (Markdown + `pageindex.json` + conversion
sidecars, standard storage, reachable from the mounted corpus filesystem). Canonical objects are
**ID-addressed** (`doc_id` + `content_hash`), never title-addressed. **Postgres never stores document
body/Markdown text** — only compact query-critical metadata (identity, versions, state, artifact
URIs, hashes, costs, and the section index: titles/paths/roles/spans/summaries). `content_hash`
(sha256 of raw bytes) is the idempotency key (D12) and the only surviving dedup (idempotency, not a
value tier — D25).

**Context.** Postgres is the E-plane ledger; GCS is the blob store. Storing 1M document bodies in
Postgres bloats it for nothing and puts text where agents can't mount it. The precise rule (bodies in GCS, queryable metadata in Postgres) keeps the spine queryable while the
text lives where it can be mounted.

**Consequences.** Postgres stays lean; the artifact store is mount-friendly (D40); a converter
change re-converts by version (D7).

## D38. Configurable raw → Markdown conversion module

**Partially superseded by D139 (2026-09-27).** The example route that extracts a
digital PDF's text layer or selects OCR only for scanned/complex PDFs is replaced:
every page of every accepted PDF goes through OCR. D133's registry refinement,
the pluggable/versioned converter contract, and D57/D65's later contract and
media refinements remain binding.

**Refined by D133.** The operator-built MIME → converter table is replaced by an
engine-shipped format registry (family → posture → converter) that deployments
overlay rather than replace; routing keys are normalized. The pluggable, versioned
converter module and its contract remain binding.

**Decision.** A pluggable, **configurable** conversion module (a reusable open-source library):
interface `convert(bytes, mime, hints) -> { markdown, blocks[] }` where `blocks` carry **page +
character offsets back to the source** (load-bearing for E2 grounding D32, chunking, PageIndex). A
**router** selects a converter by input type per-deployment config (digital PDF → text extract;
scanned/complex PDF + images → OCR e.g. Mistral OCR; office/html/email → markitdown; text →
passthrough). **Versioned** (`converter_version`): a converter/routing change re-converts affected
docs and rebuilds downstream.

**Context.** Conversion quality gates the whole pipeline, so it is pinned and reprocessable.
Generalizes common practice (Mistral OCR for PDFs, markitdown elsewhere) into a routing table. (User
proposal.)

**Refined by D57.** `blocks[]` moves **out** of the converter contract: converters are
heterogeneous (Mistral OCR exposes only per-page Markdown; markitdown plain Markdown), so the
contract weakens to what every tool can deliver — `document.md` + a **page map** + `media[]` —
and a single shared, deterministic **blockizer** (ours, `blockizer_version`) derives the block
sequence from `document.md`. Offsets into document.md stay exact (grounding, D32); source
back-pointers become best-effort provenance tiers. The conversion route is pinned per lineage.
`e1_chunks_design.md` §2.

**Refined by D65 (media).** The router gains three media routes (audio → diarized ASR; video →
ASR + adaptive keyframes + optional shot notes; image → dedicated OCR and an independent vision-LLM description call
for every supported image, with no classifier — **refined by D115**, which
replaced the original exclusive document-vs-picture discriminator), and the contract
generalizes once more: the page map
becomes a **source map** (character intervals → typed locators: page / image region / time
range / video region) and the output adds a **manifest** recording route, models, versions,
and per-section derivation labels — `convert(bytes, mime, hints) → { document.md, source_map,
derived_assets[], manifest }`. `plan/designs/media_design.md` §2/§4.

## D39. PageIndex provides per-document structure — sidecar + PG index, structure-only, summaries kept, placement-hint-extended

> **Amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Root placement is an optional topic path or
> explicit `null`, not a full type/filename path. A successful no-topic result is
> persisted with a placement generation, distinct from degradation. P3 types are
> deterministic; there are no section leaves or corpus-wide model reconciliation.
> Structure, summaries, sidecar and PostgreSQL section indexing remain binding.

**Decision.** PageIndex builds a per-document hierarchical tree (`node_id`, `title`, `summary`,
nested nodes, spans). It is used as **structure, not a retrieval engine** (we keep chunk + embed +
graph, D8/D9). Stored **both** as a `pageindex.json` sidecar (artifact) **and** a Postgres
`document_sections` index (queryable path/role/span per chunk for E1/E2). **Per-section summaries are
kept** (cheap, per-section) as **context never facts** — feeding E1 prefixes, navigation, and
selection-explainability; the corpus's *global* high-level picture remains the K plane's job, so it
never depends on summary quality. The PageIndex output is **extended with a `placement` hint**: a
proposed path for the document (and key sections) in the corpus's hypothetical directory tree —
advisory input to the P3 projection (D40), not a commitment.

**Context.** Structure is load-bearing (section-aware chunk boundaries + the E2 role signal); summaries
are cheap polish worth measuring, not deleting on intuition. The placement hint lets E0 seed the
corpus filesystem (P3, D40) — a per-document path guess produced where the document is freshly
understood, reconciled into a coherent tree by the projection.

**Refined by D57 (representation).** Sections are persisted as **block ranges** on the
deterministic block grid (a snap rule normalizes PageIndex's LLM-drawn spans into a well-formed
partition; sections never cut through a block; blocks are never derived from sections). The
tool, roles, summaries, and placement hints are unchanged. `e1_chunks_design.md` §3.

## D40. P3 — the corpus filesystem: a mountable, rebuildable projection

> **D157 reference-server amendment (2026-11-14).** P3 rebuilds from
> PostgreSQL 18 plus immutable artifacts. Its projection/publication contract
> is unchanged; see [D157](#d157-postgresql-18-is-the-reference-server).

**Status:** superseded for layout, inputs, publication and K composition by
[D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders). P3 remains a read-only, derived, rebuildable consumption surface.
Its current contract is actual per-document original/derivative folders in a
mutable S3-compatible tree, with incremental work and full repair. The snapshot,
stub/facet/entity and K-cross-link rules below are historical.

**Decision.** The system builds a **canonical corpus filesystem** (a published navigable view, no source-of-truth): a materialized **GCS bucket
laid out as a directory tree** organizing the whole corpus for agent navigation, **mounted read-only**
to agentic workers (`gcsfuse`). It is a **P-plane projection** (P3) — derived, holds no
source-of-truth, **rebuilt from Postgres + document artifacts**, like P1/P2. A projection worker
materializes/maintains the tree from the **placement hints** (D39) + entities/relations + the K-plane
structure: folders by topic/source/time/entity, leaves linking to per-document artifacts, a generated
`_index.md` / `llms.txt` at each level. K (compiled understanding) and P3 (navigable index over
sources) cross-link and compose; they are not duplicates.

**Context.** Agentic consumers need to browse the memory as a filesystem, which requires a navigable
corpus tree. Cross-document organization is a function of evolving knowledge, so it must be a
**rebuildable projection** (P3), not E0 state — per-document structure is E0 (intrinsic), corpus
organization is P3 (derived). Realizes the "extend PageIndex with placement → projection materializes
a mounted bucket tree" design.

**Consequences.** Agents browse a stable, navigable hierarchy and drill into raw sources; the tree
reorganizes as the corpus grows without touching truth (placement hints are inputs). New projection in
plane P alongside P1 (search) and P2 (graph).

**Refined (P3↔K reconciliation — closes `questions.md` #25).** The phrase "+ the K-plane
structure" above is corrected: **K is a cross-link, not a structural input** — P3's *shape* is
built from Postgres (placement hints, entities/relations) + the E0 artifacts only, per the
binding `e0_files_design.md` §6. This keeps P3 rebuildable from the E spine (it does not
inherit the K repo's source-of-truth burden or its deletion-manifest reach); P3 `_index.md`
files and K pages link to each other, in both directions, as consumers — never as inputs.

---

## D41. Claims carry an immutable, source-asserted validity interval (asserted vs. adjudicated time)

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** Keys and indexes spelled below with a
> leading `deployment_id` no longer carry it; the rest of this entry is unchanged.

**Decision.** A claim gains a structured **world-time interval as the source asserted it** —
`claim_valid_from` / `claim_valid_until`, plus a `claim_valid_precision` (year/quarter/day/…/open/
unknown) and a `claim_valid_kind` (proposition-validity vs. event-time vs. measurement-period). It is
the structured form of the date decontextualization already resolves into the claim text ("launched
*in 2024*"), emitted in the same E2 call. Date text introduced through `added_context` remains
**grounded** by D32 — every numeric token must exist in the source-derived union — while #158 governs
computed structured dates separately. It is **evidence about *when***, epistemically identical to
`claim_text` (evidence about *what*) and `source_span` (evidence about *where in the source*).
Adjudicated, current-fact validity stays **exclusively on relations** (`valid_from`/`valid_until` +
`invalidated_at`, D3).

**Why this is not a second validity authority** (stated so a future reader need not re-derive it).
Three *mechanical* properties — not the `_asserted_` naming — keep claim-validity from competing with
the relation window:

1. **Immutable** — no `UPDATE` path, no `invalidated_at`, no `status`, no `superseded_by`. A column
   that cannot be revised cannot be "current belief."
2. **Many-valued per fact** — N sources may assert N different, even contradictory, windows and *all
   stand forever*. Many-valued-by-source is the signature of *evidence* (like `evidence_count`'s N
   rows); a belief authority is single-valued-by-fact.
3. **No fact-identity** — keyed only by `claim_id`, never addressable as "the validity of fact F," so
   it structurally cannot answer "fact F is true at T."

So D3's "absurd task" never returns: a contradicting source makes a **new** claim with its own
immutable window; nothing ever closes an existing claim's window. The relation adjudicator **may
consult** `claim_valid_*` as one evidence input (better than re-parsing claim text) but the relation
window stays its *computed, recorded, monotonic* verdict — never a reduction over claim columns, never
read back to override the verdict, never reopened by a late-arriving retrospective.

**Context.** World-validity windows previously lived only on relations, but **many claims yield no
relation by design** (D2: n-ary facts; single-entity / attribute facts; literal- or quantity-object
facts like "revenue was \$5M in FY2023" — objects must be entities and time is never a value, D18). For
those, the fact's world-time survived only inside NL claim text, unqueryable. An immutable asserted
interval on the claim closes that gap without a Date-node, a literal-object relation, or claim
supersession. Converged recommendation of an independent Codex analysis, a four-angle internal design
workflow, and an adversarial "amend-the-decisions" review — the last of which, tasked to argue *for*
restructuring, concluded the claim/relation split, D6, and relation-only supersession should all stay.

**Consequences.**
- New evidence-grain retrieval: a `claims_as_of(t)` search recipe answers "what did sources assert held
  over T," through normalized claim validity columns, zero LLM (D9). Belief-as-of stays relations-only (D10); the recipe
  registry/linter **bars** `claims_as_of` from answering "currently true."
- The relation adjudicator gets structured temporal inputs (a claim "Alice joined in March 2024" can
  seed `works_for.valid_from`; "Alice left in January 2026" can seed closure) instead of re-parsing
  text — with a monotonicity guard so a late retrospective cannot move an adjudicated window.
- **Refines D3 and D6 in wording, not substance**: claims may carry an *immutable* interval, never a
  *revisable* one; validity-as-current-fact still has exactly one home. **Compatible with D18** —
  the interval lives on the claim, not as a relation object/predicate or Date-node (D18 governs
  relation/edge time and is untouched).
- **Residual non-goal (documented):** two sources asserting *incompatible* windows for a
  **non-relational** fact both stand as evidence with no relation to host a contradiction/verdict;
  retrieval surfaces both. Structured *supersession of non-relational restatements* is **not** in the
  claims plane — a fact that needs an adjudicated current value is promoted to a relation (the D5
  `other:` funnel), or a future "E3 proposition-fact layer" is added. Recurrence ("every Q4") and
  un-datable anchor-events ("as of the merger") are out of the single-interval model; the documented
  upgrade is an expressivity child table (btree-indexed, D23-restamped), built only on measured demand.
  Full detail: `e2_e3_claims_relations_design.md` §5/§7, `postgres_schema_design.md` §8/§15/§17.

**Amendment (2026-07-29, issue #158).** When a source uses a relative time such as "yesterday" or
"last year" and its document header supplies an absolute date, E2 must resolve the relative time
against that in-document anchor and store the result in `claim_valid_from` / `claim_valid_until` with
the honest available precision. The claim text keeps the source's relative wording; the computed date
exists only in the structured valid-time fields. If the document has no absolute anchor, E2 leaves the
fields empty rather than guessing. D32's text-membership gate remains unchanged: it checks added claim
text, not these structured fields. Evidence payloads, including `claims_verbatim` and `explain`, now
surface `claim_valid_from` and `claim_valid_until`, so an answer agent can use the extracted time.
The same rule applies when the relative expression is inside a preserved direct quotation or
attributed claim.

**Amendment (2026-09-11, resolved dates are written into claim text).** The #158 rule that the
claim text keeps the relative wording is reversed. A relative time expression ("last Friday",
"yesterday", "last year") is context a standalone claim must not depend on — the same defect a
dangling pronoun is — so decontextualization now treats it the same way: whenever E2 can resolve
the expression against the in-document anchor and emit `claim_valid_*`, it also replaces the
expression in `claim_text` with the same absolute value in ISO form (`on 2022-01-21`, `in 2022`,
`since 2019`, `from 2024-01-01 to 2024-03-31`, an instant exactly as `valid_from_iso`). This applies
inside preserved quotations and attributed speech too; the verbatim wording survives in
`source_span`. When the expression cannot be resolved, the source wording stays as spoken and no
date is guessed — so a relative phrase still present in claim text is itself the signal that
resolution failed, to be read against `asserted_at`. The structured fields are unchanged in
meaning and remain the queryable form; the LoCoMo conv-42 miss on "printed it last Friday"
(answered with the message date rather than the resolved day) was the measured cost of making
every reader recombine claim text with separately labelled timestamps. Grounding of the written
date is the D32 amendment of the same day. Agent-facing surfaces (the consumption skill, the
`EvidenceResult` field descriptions, the LoCoMo answer prompt) now define the two source-asserted
times in plain words: `asserted_at` is *when the source made this statement*; `claim_valid_from` /
`claim_valid_until` are *when the claim says it happened or was true*, with `claim_valid_kind`
naming which (event happened / state was true / period a figure covers). Extractor generation
`temporal-anchor-4`.

**Amendment (2026-08-03, retrieval surface Batch B).** The D41-era no-default-index stance is
superseded for PostgreSQL claim-window retrieval. The default schema now carries the partial index
`(deployment_id, claim_valid_from, claim_valid_until) WHERE claim_valid_precision <> 'unknown'`.
The public `claims_as_of(from, to)` recipe filters stamped evidence in PostgreSQL before any optional
bounded semantic rerank, excludes `unknown` precision exactly, and reports the exact number excluded.
This is the storage decision bound by
[`agent_retrieval_surface_design.md` §3.1](plan/designs/agent_retrieval_surface_design.md#31-entity-and-time-spines-batch-b):
stamped claims are the minority, and the partial index avoids making global vector nomination a
recall ceiling. P1 validity scalars remain an alternative only if measured PostgreSQL p95 exceeds the
design's 250 ms adoption trigger.

---

## D42. E0 records document origin at ingestion (external vs. system-generated)

**Decision.** Every input gets an immutable `origin` stamped at **E0 ingest** — at minimum
distinguishing **external** (came from outside the system boundary) from **self/system-generated**
(produced by this deployment's own agents or workers — e.g. an email an operating agent sent).
Capture only; no consuming logic is built now.

**Context.** Provenance — "did this document come from the world, or from us?" — is knowable *only*
at the moment of ingestion; once a document is chunked → claimed (E2) → related (E3), self-generated
and external assertions are indistinguishable. The motivating case is a closed agent-driven loop where
the system's own outputs are re-ingested: without an origin stamp, an agent's own assertions inflate
`evidence_count` (D2) and entrench beliefs (K3) as if independently corroborated — a silent
self-confirmation loop that corrupts the corpus's headline confidence signal. This is the one piece of
that scenario with a **capture-now-or-lose-it** asymmetry; everything else it raises
(operational-state scopes, an E→K signal/interrupt channel, decision↔evidence-snapshot links) is
additive — a **documented scope boundary** whose admission condition is an agent-operations
deployment actually existing, not a phase marker.

**Consequences.** A small, mandatory E0 metadata field (extensible to richer origin classes and
per-action lineage grouping when needed). The intended first consumer — confidence/belief math that
counts *independent external* evidence rather than raw `evidence_count`, discounting self-generated
echoes — is a **documented non-goal** (a scope boundary with a named admission condition: build it
when belief math is designed, unblocked by this capture). No change to D2/D3/D6.

**Refined by D45–D47 (the K trigger surface).** One of the deferred items — the **E→K
signal/interrupt channel** — is now designed, its condition met (an agent-operated deployment is a
named target): routing-rule **subscriptions** with a **dispatch** consequence invoke registered
agentic workflows with debounced, delta-carrying payloads; page-level watches serve authored
consumers (`k_layers_design.md` §5). Origin capture itself is unchanged, and it is what keeps the
resulting loop non-circular — a re-ingested plan is stamped system-generated and never counts as
independent external evidence. The other boundary items (operational-state scopes,
decision↔evidence-snapshot links) remain documented non-goals.

---

## D43. Two canonical layers — typed relations for the graph, an untyped entity-anchored observation layer for non-graph facts; supersession by entity-blocking + adjudication

> **Superseded in part by [D118](#d118-immutable-claims-mutable-facts-one-world-time-window) and [D175](#d175-decision-api-only-adjudication) (2026-12-08).**
> D118 replaced direct observation writes with `FactAdjudicator` and mutable
> windows; D175 deletes the retired `ObservationAdjudicator` generative
> pair-verdict ladder (`observation_adjudication.py`), `ObservationOutcome` /
> `ObservationVerdict`, orphaned `RankEmbedCache`, and **supersedes and removes
> D43's bare-pair contradiction precision/recall eval gate (`eval/contradiction.py`)**.
> Observation adjudication runs exclusively through `FactAdjudicator` over
> `SystemOnePort`, qualified by `FactAdjudicator` / `apply_fact_decision` unit
> and PostgreSQL integration tests, D120 assertion-preservation scenarios, and
> LoCoMo regression benchmarks. The two canonical layers (`relations` and
> `observations`), the `observation_adjudications` audit table, and D43's
> semantic separation remain binding.

**Decision.** Plane E keeps **two** canonical fact layers, split by what they *are*, not merged:

1. **Relations** (unchanged, D2–D5/D18) — distinct **entity→entity** facts with a *governed predicate*.
   Typed because a graph needs typed edges; this is the only layer that projects to P2 (the graph).
2. **Observations** (new) — facts asserted about **one entity** whose object is a *value or a statement*,
   not another entity ("Acme's headcount is 600", "Acme's FY2023 revenue was \$5M"). An observation is
   **anchored to a resolved entity** and is **not typed by any governed attribute vocabulary**. It
   carries the same **bi-temporal** validity windows as a relation, so non-relational facts finally get
   first-class temporal validity and supersession (the gap relations-only left).

**The slot is found, not declared.** Supersession/contradiction among observations reuses the exact
pattern relations already use — *blocking + cheap-first adjudication* (D4) — but blocks on the
**resolved entity** (an exact key) instead of a `(subject, predicate)` pair: a new value-claim about
entity *E* → fetch *E*'s live observations (indexed; exhaustive for that entity) → for a hub entity with
many, order by **semantic similarity** over the observation label using the
versioned write-path cache → the adjudicator decides
per candidate (each gated on a **positive same-thing match** judged *semantically* from the `statement` —
same property, and for a period figure same period and value-compatibility — exactly as relations judge
"same predicate", with **no typed value/period column**): **supersede** (cap the prior `valid_until` at
the new `valid_from`), **contradict/coexist** (same property + same period, incompatible value → both
stand, shared `contradiction_group`), **evidence** (same property + value → add evidence, collapse
redundancy), or **new**. The **no-cap rule** carries the period distinction without a column:
`valid_from`/`valid_until` is the **world-validity of the belief**, and only a **changing effective
state** (headcount/balance/status) is ever capped; a **measurement / fixed-period figure** ("FY2023
revenue") is **never** capped — it doesn't stop being true at period-end, its window stays open, and a
conflicting same-period figure coexists. The conflict slot is `entity + same-property + same-period`, all
matched semantically (FY2023 *revenue* \$5M vs \$7M conflict; FY2023 revenue vs FY2023 *profit*, or FY2023
vs Q1-2023, do not). The "never silently resolve" property is a
**binding adjudicator contract** (supersede only on a positively-matched prior above an explicit margin,
with a persisted reason; otherwise coexist) **plus an eval gate** — not a schema invariant. The design is
explicit that this is policy, and that it fails toward *duplicate coexisting rows*, never silent
overwrite.

**Context.** Non-relational facts (values, measures, single-entity properties) need temporal validity
and supersession — relations couldn't hold them (a relation's object must be an entity), and surfacing
them statelessly is information-lossy. Two fuller alternatives were explored and **rejected** (their
work is preserved in closed PRs, not on main):
- *A unified, typed `facts` table* (one table for entity- and literal-object facts, supersession gated
  by a registered relationship type + a governed `value_domain`/`cardinality` vocabulary). Rejected:
  it merges graph and non-graph data under one roof — a heavy mental model — and the per-attribute
  typing (`value_domain`, `unit_dimension`, `cardinality`) must be LLM-inferred, is brittle, and adds
  registry-maintenance cost. The typing existed only to make literal supersession *schema-enforced*; if
  supersession is adjudicated (as relations always have been), the typing is unnecessary.
- *Mutating claims to carry validity.* Rejected (D3): it destroys the immutable evidence record and
  faces the "absurd task" of closing every prior claim. The observation row is the right unit of
  supersession — one window closes, N immutable claims stay as evidence.

The **D6 "one belief home"** objection does **not** apply to two tables here: a relation and an
observation can never represent the *same* belief (entity-object vs value-object are disjoint), so they
cannot drift against each other the way a relation and a duplicate "proposition-fact" could. Two
disjoint canonical layers, not one polymorphic table, is the simpler correct shape.

**Consequences.**
- **Relations are untouched** — typed, governed, graph-projected, with their existing `(s,p,o)` blocking
  and overlap-EXCLUDE.
- **Observations are deliberately lean** — entity-anchored, bi-temporal, evidence-linked. The value and
  any reporting period live in the NL `statement` (matched semantically); there is **no governed
  attribute registry, no `value_domain`/`unit_dimension`/`cardinality`, no structured value/period
  column, and no typed EXCLUDE.** Supersession is the adjudicator's job (CI-gated), not a schema
  invariant. (A structured `value` for cross-entity numeric range scans is an additive change if that
  need ever becomes real — deliberately omitted now.)
- **No semantic-clustering recall hole.** Because observations are anchored to a *resolved entity*
  (exact key), every prior observation about that entity is found by the exact block — semantic search
  only *ranks* candidates for a hub entity; it never gates membership. The only residual fuzziness is
  the supersede-vs-coexist *judgment*, which fails safe to coexist.
- **Retrieval is through projections** (D9/D94): observations are embedded in PostgreSQL P1 (semantic + value
  search; entity-anchored timelines); they **never** enter the P2 graph (D18 holds — a value is not a
  node). The canonical layer is storage; projections serve queries.
- **Claims stay immutable** (D2/D3), entity-linked (mentions), with asserted validity (D41) feeding an
  observation's initial window.
- The "never silently resolve" guarantee moves from a (would-be) schema gate to an **adjudicator
  fail-safe + eval gate** — the rigor lives in E3/eval, not the DDL.

Design: `plan/designs/observations_design.md`. Schema: `postgres_schema_design.md` §9.A. Normalization:
`e2_e3_claims_relations_design.md` §5. Open items (qualitative/opinion belief — still an *upstream* E2
question; the enforcement dial) tracked in `questions.md`.

---

## D44. The P2 projection contract — Postgres `v_graph_*` views are the LadybugDB COPY boundary; merge-redirect + keep-retracted + casts live in Postgres

**Status:** Ladybug/COPY/Parquet/generation portions superseded by D98. The
surviving semantic requirement is redirect-safe, deployment-keyed, temporal
graph views over PostgreSQL authority data. D98 drops the six snapshot-export
`v_graph_*` views named below and replaces them with no-row private live source
views plus SQL/PGQ metadata (the metadata was removed by the D98 RC 1
amendment; the views remain). `v_graph_survivor` remains private identity
infrastructure. D163 makes it a projection of the shared walk in
`v_memory_entity_survivor`. The graph design owns the current graph contract.
[D163](#d163-drive-fact-eligibility-from-its-own-evidence)

> **Amended by [D180](#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) (2026-12-11).** Resolving endpoints by a recursive walk of
> the merge redirects on each read is historical execution: under D180 a
> stored survivor mapping, maintained at write time, supplies the survivor.
> Deployment-keyed, cycle-safe survivor resolution and the endpoint-retention
> semantics below stay binding.

**Decision.** The Postgres→LadybugDB (P2) projection is defined by a set of read-only **Postgres views**
(`v_graph_entities`, `v_graph_documents`, `v_graph_relates`, `v_graph_mentioned_in`, `v_graph_crossref`,
`v_graph_is_document`, + the shared `v_graph_survivor`) — `postgres_schema_design.md` §10.A. The LadybugDB
side is then a trivial `COPY <T> FROM SQL_QUERY('pg', 'SELECT * FROM v_graph_<t>')` (or the same view via
the Parquet hop). The graph model is **one `Entity` node + one `Document` node**, and **one generic
`RELATES` rel table with `predicate` as a property** (+ structural `MENTIONED_IN`, `DOC_CROSSREF`,
`IS_DOCUMENT`) — *not* per-type node tables or per-predicate rel tables (the vocabulary is governed,
extensible registry data, not DDL; D5/D15/D18). Entity ids stay native **`UUID`** primary keys.

**Context.** A full multi-agent analysis (Codex + Antigravity, both source-verified against the LadybugDB
tree, + an internal multi-angle workflow, both review rounds) confirmed the Postgres structures transfer
**cleanly** *because* the graph is a dumb projection (D6): it inherits outcomes (a believed
`(subject, predicate, object)` fact + validity windows), never constraints — so generated columns, EXCLUDE
arms, composite FKs, and the D18 domain/range signatures correctly **stay in Postgres**. The transfer
reduces to three mechanical transforms (cast `timestamptz` → naive UTC; cast Postgres ENUM → text; drop
graph-irrelevant columns) — which belong in the **views**, the single auditable boundary. Full record:
`plan/analysis/ladybug_translation_research/SYNTHESIS.md`.

**Consequences.**
- **Two correctness rules the projection MUST obey** (a naive `WHERE status='active'` projection is
  *wrong*): (1) **merge-redirect** — `entities.merged_into` is a redirect, not a rewrite, and relations
  are not re-pointed in PG, so endpoints must be recursively resolved to their surviving entity (cycle-safe;
  a pre-snapshot validation gate aborts on cycles/dangling endpoints) or every edge touching a merged
  entity is silently dropped; (2) **keep every retracted edge by default** for *transaction-time* as-of
  (not `invalidated_at IS NULL` and not an age filter), while **aligning node/edge retention** — an edge
  whose survivor-redirected endpoint was retired/forgotten (§13) is dropped because that endpoint cannot
  be an emitted node. Parallel edges (distinct `relation_id`) are preserved, never blind-`DISTINCT`-
  collapsed (same-(s,p,o) collapse is E3's job, D43). A finite hot-snapshot horizon requires a measured
  P2 design revision; it is not a Phase-0 literal, setting, migration input, or hidden default (D69).
- **`observations` and claims never project** (D43/D18): a value is not a node, and a LadybugDB REL
  endpoint must be a node table — the engine rule and the design rule are the same constraint.
- **As-of (refines D10).** LadybugDB has no native temporal semantics, **and you cannot `MATCH`-traverse a
  projected graph** — `PROJECT_GRAPH[_CYPHER]` feeds GDS algorithms only (it is `(STRING,STRING)`; there is
  no `MATCH … IN GRAPH`). As-of is therefore **inline path-predicate filtering** (`WHERE all(r IN rels(p)
  …)`) for correctness, or a **materialized persistent `CREATE GRAPH`/`USE GRAPH`** for heavy/repeat
  analytics. D10's "as-of via projected graphs" holds for *algorithms*, not path traversal — note added.
- **Transport.** `COPY <Node|Rel> FROM SQL_QUERY('pg', …)` is verified, but the **committed transport
  stays the Parquet hop (D7)** until cross-DB attach throughput at 10⁷–10⁸ rows is measured; both
  transports consume the same views. Graph-derived metrics (`pagerank`/`graph_degree`) are computed
  post-load (D11), never reprojected.
- **Spikes** (none blocking): UUID-PK smoke test on the deployed build; attach scan-pushdown/throughput;
  the merge-recursion cycle gate; inline multi-hop path-filter performance. Tracked in `questions.md`.

---

> **D45–D47 provenance.** D45–D47 formalize the plane-K design (July 2026), triggered by the
> second step-back review (`plan/analysis/design_review_2026_07.md`, F1) and the K-plane design
> discussion it opened; they **accept objections O2 and O4** (`plan/analysis/objections.md`).
> Binding design: `plan/designs/k_layers_design.md`. Numbers/thresholds are placeholders to be
> measured (CLAUDE.md).

## D45. Plane K compilation is planned and manifest-driven — planner / writer / driver replace free agent sessions

> **D98 amendment.** The planner/writer/driver, mechanical routing, citations,
> and staleness contracts stand. Remove `community` from the closed rule set,
> remove D11 community keys/writeback, and remove `community_changed`; entity,
> subtree, predicate, document, scope-interest, and manual rules remain.

**Decision.** The K plane is produced by a compile system with three roles: a **planner** (LLM)
that owns *structure* — which pages exist and each page's **routing rules**, recorded as
append-only `knowledge_plan_decisions`; **writers** (LLM — Codex/OpenCode, optionally full agent
sessions with retrieval tools) that own *content* — one writer per page per cycle, full creative
latitude; and a deterministic **driver** that computes staleness, schedules writers in dependency
order (a scope's shared model page first, children before parents, the root index last), validates
outputs, and is the repo's **only automated committer**. Routing rules are **mechanical** — a
closed kind set (`entity`, `entity_subtree`, `predicate_beat`, `doc_set`,
`scope_interests`, `manual`) evaluated by SQL over keys plane E already produces (canonical
entities, governed predicates, document metadata) via an inverted key index; an
LLM never decides routing at evidence-arrival time. **Citations are a binding writer output**
(recorded in `knowledge_artifact_evidence`, uncited candidates counted). **Staleness is
mechanical**: a page is stale iff its recorded `inputs_hash` (candidate evidence IDs + validity
fingerprints + curation + child summaries + prompt/model version) no longer matches — computed,
never guessed. In-session merge-conflict retry and the hot-file rolling-window worker are
**removed** (refines D12); the semantic linter is demoted from staleness detection to prose
quality assurance.

**Context.** The prior mechanism (concurrent sessions editing shared files) left the two
load-bearing steps — routing new evidence to pages (`knowledge_refresh_queue.artifact_id` NULL =
"decide which at processing time") and deciding which pages exist — as unrecorded, per-cycle LLM
improvisation, then added contention machinery to survive its consequences. It also made "is this
page stale?", "which pages does this deletion touch?", and "is coverage complete?" undecidable,
because the compile's read set was never recorded. Plane K was the only non-deterministic stage
whose decisions were not durable state — this applies D33's ledger discipline (extraction ledger,
adjudication transcripts, resolution decisions) to the last holdout. Routing rides on E-plane
labels, so it costs no new intelligence and zero LLM calls (the D9 rule, applied to the routing
path). **Accepts O4** (input manifests / semantic regenerability).

**Consequences.** Staleness, deletion reach, and incremental refresh become SQL ("recompile only
summaries whose referenced claims changed" is now exact); contention is structurally impossible
(disjoint writes + one committer); every compiled page carries freshness provenance (feeds the
mixed-freshness story); K cost scales with dirty pages; planner structure decisions are
reviewable, blast-radius-gated state (D24 pattern). New control-plane tables in
`postgres_schema_design.md` §11. Full design: `k_layers_design.md`.

## D46. Two page kinds — compiled vs authored; the ownership contract narrows K's precious surface to human-authored content

**Decision.** Every K artifact is one of two kinds. **Compiled** pages are evidence-derived:
machine-owned body, regenerated by their writer when stale. **Authored** pages are first-class
human/agent-authored content (target states, designs, decisions, position papers): **never
auto-regenerated**; when evidence they cite changes they receive a **review flag**, not a
rewrite. Both kinds carry citations; authored pages declare them (plus optional **watch rules**
— routing rules whose consequence is a flag) in frontmatter the driver syncs to Postgres. Human
input to compiled pages lives in a per-page **curation sidecar** (pins, exclusions, corrections,
guidance) — a first-class compile input whose enforceable subset is enforced mechanically. A
direct human edit to a compiled body is detected (`content_hash` mismatch) and **quarantined**
into a proposed sidecar entry — never silently overwritten, never silently absorbed.

**Context.** Two forces. (1) Not all knowledge is derivable from evidence: a to-be architecture
or a mapping decision *is not compiled from claims* — it is authored content that must still know
what evidence it stood on (the migration deployment's as-is/to-be case). (2) D1's "the git repo
is not reproducible" over-scoped the precious surface: compiled pages are semantically
regenerable from the spine + recorded inputs; only human words are irreducible.

**Consequences.** Backup criticality concentrates on authored pages + sidecars (refines D1). The
deletion cascade reaches K mechanically: compiled pages recompile without removed evidence,
authored pages flag for the author (the system never rewrites human words, even to forget); the
hard-forget residual is git *history* erasure, named in `k_layers_design.md` §10. Authored
decisions get automatic invalidation alerts when the ground under them moves — "contradictions
are surfaced, never silently resolved" extended to the knowledge plane.

## D47. One compilation mechanism, N scopes — K1 is the default scope, K3 is the belief tier (accepts O2)

> **Refined by D73.** D47's one-mechanism/many-scopes decision stands, but its shipped K3
> belief-tier configuration is withdrawn. The shipped layout is K1 plus K2 scopes; normative
> principles and stances are authored K2 content. The Decision/Context/Consequences below
> record D47 at adoption time; D73 is the current policy.

> **D98 amendment.** K1 no longer contains topic/community pages. Entity pages,
> source digests, and the root index remain the default layout.

**Decision.** Plane K runs **one mechanism**; K1/K2/K3 survive as *content tiers*, not separate
machinery. **K1** = the default scope (entity pages, source digests, the
root index). **K2** = additional purpose scopes — each a git subtree + registry rows (D16),
each with a **shared model page** (vocabulary + domain shape) that is a declared compile input of
every page in the scope (cross-page coherence). **K3** = the belief tier: compiled pages under
stricter configuration — rules select only settled evidence (`evidence_count ≥ N`, no live
`contradiction_group`; N is a placeholder to measure), updates are evidence-gated (never
timer-driven), and every belief cites supporting **and** contradicting evidence. The separate
`k3_beliefs_design.md` is folded into `k_layers_design.md`.

**Context.** Objection O2: by mechanism, K1/K2/K3 were one thing (compile evidence → git
markdown) wearing three names, and a layer must earn its existence with a distinct mechanism.
The belief tier's distinctness is *configuration* (evidence gating, mandatory dual-role
citations), not machinery — exactly O2's "curated view seeded from high-evidence,
zero-contradiction relations", now with a defined update rule. The "whose beliefs are these"
question stays open (`questions.md` #5) — the mechanism is agnostic to its answer; the answer
will configure it, not replace it.

**Consequences.** One pipeline to build and operate; "general" is just a scope; new scope = a
subtree + registry rows + rules (never new machinery). Dedicated K3 machinery would be justified
only by a use case the belief-tier configuration provably cannot express — a documented
alternative, not a plan. The tier layout itself is **configuration, not contract**: K1–K3 is the
shipped default; a deployment — including any user of the open-source library — may reshape,
rename, drop, or invent scopes and tiers freely. What is *not* configurable is the framework
contract: page kinds + ownership (D46), binding citations (D45), the single automated committer,
and the trigger surface's acyclicity ("knowledge structure is configuration, not machinery" —
the D15 principle one plane up; `k_layers_design.md` §2).

---

> **D48–D51 provenance.** D48–D51 formalize the retrieval design (July 2026), driven by the
> scenario battery (`plan/analysis/retrieval_scenarios.md`, S1–S59 — written first, per the
> review's F4: validate the query surface against concrete consumer questions before it
> hardens). Binding design: `plan/designs/retrieval_design.md`. Numbers are placeholders to be
> measured (CLAUDE.md).

## D48. Projections propose, the spine disposes — hydration re-verifies against live Postgres

**D94/D98 amendment:** for PostgreSQL-native P1, nomination and authority
confirmation execute in one statement/MVCC snapshot. Live graph expansion can
share that snapshot and needs no P2 nomination/confirmation round trip;
progressive evidence/source deepening still uses by-ID hydration.

**Decision.** Every **query-engine result** (API / CLI / MCP) is confirmed
against live PostgreSQL authority before reaching a caller. PostgreSQL-native
P1 ranking joins its authority view in the same statement and MVCC snapshot;
live graph expansion reads invariant views directly in the same database snapshot. Confirmation re-reads validity
windows, invalidation state, and contradiction membership; ineligible candidates
are dropped, and relevant drop/candidate counts are reported. **Compound results
revalidate as units** (a graph path with one invalidated edge drops whole — never returned
with a hole, never silently re-routed). Two surfaces are explicitly *outside* the invariant:
**mounted reads** (snapshot reads by construction — covered by visible freshness metadata +
the skill's verify-on-spine motion, D51) and **K prose** (re-checking a page's cited IDs
detects staleness but cannot repair a stale synthesis — K answers are always compiled-grain
with freshness state, never live-confirmed belief).

**Context.** Every entry channel is a projection with lag (P1 write-behind, P2 an hours-old
snapshot per D7, K debounced). Without a single confirmation point, mixed freshness
(`questions.md` #23) forces every consumer to reason about three store ages — or worse, serves a
superseded fact as current (the zombie-fact class D3 exists to kill). With the rule, staleness
can only cost **recall** (bounded by projection cadence, reported per source), never
**correctness** (live, always). D94 removes the P1 cross-store confirmation hop;
P2 remains independently projected and keeps its batched by-ID confirmation.

**Consequences.** Mixed-freshness reasoning becomes data (per-source freshness stamps in the
envelope, D49) instead of consumer folklore. Projections stay dumb and rebuildable (D6/D7
untouched). The nominate-then-drop artifact is surfaced honestly. Hydration depth is progressive
(record → evidence → sources → bytes), so the confirmation hop doubles as the provenance walk.

**Clarified 2026-07-30 (chunk search).** A P1 chunk nomination is not returned directly.
Postgres first confirms that the chunk belongs to the lineage's current ready
version/representation; P1 then supplies the text body it owns, and the engine verifies and
separates the Postgres-recorded generated prefix from source text. A missing row, stale source
coordinate, or prefix mismatch is a hydration drop. This preserves D48 even though large chunk
bodies deliberately do not live in Postgres.

## D49. The response envelope: grain type-discipline, inline contradictions, typed negatives, freshness stamps

> **Partially superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** K freshness/open-flag disclosure
> remains in existing K provenance/retrieval contracts; P3 no longer links K
> or mirrors its per-page status. Other retrieval/envelope contracts remain.

> **D98 amendment (2026-08-27).** P2 snapshot freshness and generation
> provenance are removed. The envelope's grain, contradiction, negative,
> truncation, and per-source honesty rules survive; graph freshness is the
> applied live PostgreSQL statement/transaction instant and temporal scope.

**Decision.** Every retrieval response is an **envelope** carrying, besides results: the
**grain** (`fact` / `evidence` / `compiled` / `composite` — declared by every primitive and
recipe, enforced at composition: current-fact answers may be assembled only from
validity-filtered relations/observations; claims never answer "is it true now" — D41's bar made
mechanical; a `composite` answer is `parts[]`, each part strictly single-grain, so mixed
answers like S47's said-vs-believe pair never dilute the discipline); **contradiction
co-members never silently absent** (inline up to a guaranteed cap; beyond it the block always
carries `group_id` + returned/total + a continuation — one-sided answers are a **contract
violation**, not a ranking choice); **per-source freshness stamps** (PG live;
P1 write lag; live graph applied statement/transaction instant; K `compiled_at`
+ staleness + open-flag count — the K block is the
reader-facing flag surface `k_layers_design.md` §11 spike 9 called for, and P3's `_index.md`
mirrors it for the browse path) **including each channel's `believed_at` horizon** (`null` means
that the channel is not age-bounded). Under D69 the live history relation view has no retention-age
horizon: it keeps all invalidated relations whose survivor-redirected endpoints remain emitted
active nodes. A channel with a real age boundary still returns a typed `boundary` naming its
fallback rather than silently truncating history;
**explicit truncation markers** with continuations (no silent caps — hub answers are ranked
pages, never a quiet top-k, never a timeout); the applied temporal scope echoed in
composition-ready, discriminated form (`mode`, `evaluated_at`, `believed_at`,
mode-specific world-time fields, and the **identity regime** — resolution
follows *current* aliases/merge-redirects by default; pre-merge identity reconstruction is the
explicit transcript-based `identity_as_of` recipe over D21's `resolution_decisions` /
`merge_events`, and the envelope states which regime answered); and a **typed negative
taxonomy**: `unknown_entity` / `known_empty` / `boundary` (named limitation + workaround —
e.g. the D43 cross-entity numeric-scan boundary) / forgotten ≡ never-existed (not a kind —
indistinguishability is the requirement; as a CI gate it activates only when the end-to-end
deletion cascade, `questions.md` #24, is designed). There is deliberately no `denied` kind:
content-level authorization is out of library scope (D50 trust model).

**Context.** The callers are agents that must *reason about* answers, not just receive them; and
the requirements make three read-path properties non-negotiable: the claim/relation temporal
split explicit, contradictions surfaced never resolved, hard-forget indistinguishable from
absence. A taxonomy of "no" cannot be retrofitted onto a deployed API. Mixed-grain answers
("everything Alice *said* + what we *believe*", S47) stay honest only if the grain travels with
the data as a type, not a doc-comment.

**Consequences.** Contract tests become CI (grain truthfulness, co-member completeness,
truncation marking, forgotten≡never-existed). Agents plan against freshness and
flag counts instead of guessing. Envelope size on hub answers is a named spike.

**Refined by D65 (media).** The envelope's provenance block additionally carries **source
locators** (deep links to the exact page/region/time interval of the raw original) and the
**derivation disclosure** labels (`derivation_kind` + `evidence_mode`) for media-derived
evidence; a deployment without a configured media embedder reports the missing
`media_segments` search channel as the existing typed `boundary` negative — configuration
absence, never design absence. `plan/designs/media_design.md` §4/§5/§7.

> **Refined by D87 (2026-08-10).** A D49 `Envelope` remains the complete
> response contract for one retrieval authority. `Envelope.parts` and
> `EnvelopePart` are removed; the `composite` grain remains available only for
> one operation's cohesive typed result, not as an envelope-of-envelopes.
> The sole cross-authority composition is `ContextBundle/v1`, exactly
> `{contract: "ContextBundle/v1", testimony: Envelope,
> facts: Envelope}` with extra fields forbidden. It preserves the two complete
> child envelopes instead of flattening or partially copying them. Thus
> `answer_context` is an explicit, narrow exception to the opening sentence's
> “every response is an envelope” wording, not a competing second way to
> represent the same composition. D87 additionally binds `fact_context` to the
> required closed `temporal_scope` result union in
> `open_query_space_design.md` §3.1; `answer_context` preserves that child block
> unchanged.

## D50. Query capability = composable zero-LLM primitives; recipes are registry data

> **D98 amendment (2026-08-27).** The zero-LLM compositional model survives,
> but its graph primitive is the typed live PostgreSQL graph plus the three
> bounded helpers. Ladybug/Cypher/P2 generation wording below is superseded.

**Decision.** The query machine is **primitives + recipes + surfaces**. Primitives are typed,
orthogonal, side-effect-free, zero-LLM operations: `resolve` (the registry's non-LLM tiers
T0–T3 — exact, trigram, phonetic, embedding; no T4 adjudication on the hot path; ranked
candidates, never a silent guess; current identities with merge-redirects disclosed), `lookup`,
`search` (channel × target), `graph`,
`fuse` (RRF as an explicit operator), `rerank` (graph-distance / evidence-count / flagged
cross-encoder), `hydrate` (progressive depth), `transcript` (the audit trail as a query),
`delta`, `pages_about` (the K rule-key index read backwards — the reader's discovery index),
enumerated `aggregate` forms, and streaming `scan` (the batch surface, separate resource pool).
**Recipes are registry rows, not code** (the D5/D15/D45 move): declared compositions with
name / description / typed parameters / a typed primitive chain / **`output_grain`** and
**`answer_intent`** enums / version — so the linter enforces grain semantics **mechanically on
the enums** at registration (`answer_intent = current_facts` requires `output_grain = fact`
over validity-filtered belief primitives; prose-name checks are advisory only), the eval
harness measures recall@k per recipe, and **MCP tools render from the registry** the way
extraction prompts render from the ontology. Recipes add
convenience, never capability (testable: each recipe replays as its primitive chain and diffs
empty). **Non-goal:** any NL→query-plan compiler on the query path — the callers are agents;
the intelligence lives in the caller (D9 taken to its conclusion).

**Context.** The zero-LLM rule means the system cannot be smart at query time; it must be
composable, self-describing, and honest instead. Registry-declared recipes are how the
query-plan vocabulary evolves by governance rather than code accretion, and how three surfaces
(API/CLI/MCP) stay automatically consistent. `aggregate` is enumerated because an unbounded
ad-hoc GROUP BY over 10⁸ rows is a denial-of-service against the spine; `scan` is the escape
hatch.

**Consequences.** Adding a query pattern = inserting a registry row. Temporal composition needs
no machinery beyond D49's parameter echo. **Trust model — content-level authorization and
per-user scoping are library non-goals**: a deployment is one trust domain (every agent that
reaches it is trusted with all of it); isolation is achieved by **deployment separation** —
the deployment model's own mechanism (registries §1) — never by content filtering inside one
deployment (which would have to hold across every channel at once; mounts cannot
query-time-filter, so it degenerates to a deployment inside a deployment). Perimeter security
(who reaches the API/mounts) is deployment infrastructure. D16's filtered snapshots remain a
scope-view/performance tool, no longer carried as access control. (Refines D16's
access-isolation arm; `retrieval_design.md` §9.)

> **Refined by D83 and D87.** The registry-backed and zero-LLM mechanics stand,
> but the public assured-operation registry is closed to exactly the four
> platform-owned D87 descriptors. Adding a customer query pattern means adding
> a saved query, not minting a top-level MCP tool. A fifth assured operation
> requires the evidence gate in `open_query_space_design.md` §1.13.

> **Refined by [D136](#d136-one-signed-key-one-shared-mcp-tool-catalogue-and-a-bridging-remember-mcp) (2026-09-23).**
> "MCP tools render from the registry" now means: the agent-facing fields of the
> four operations (name, description, input schema, `mutates`, version) are defined
> once in the public `remember.mcp_tools` catalogue, the engine registry generates
> them from it, and every MCP host — including hosts outside this repository —
> renders from the catalogue rather than from `GET /operations`. The registry still
> owns the primitive chain, grain and intent enums and the linter; the trust model
> above (one deployment, one trust domain) is unchanged, and the host-resolved
> `project` argument never reaches the engine.

## D51. Consumption is filesystem-first for agent harnesses; four read-only mounts (raw included, off-path); a consumption skill ships with the system

> **Partially superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Customer filesystem consumption
> is one read-only P3 mount containing original copies and reader derivatives;
> raw/artifact mounts, original-pointer-only access, and rejection of duplicate
> originals are replaced. K remains a standalone git repo. Filesystem-first
> preference, unmounted API parity, the consumption skill, audit logging and raw
> MIME-class routing remain; every P3 copy is hot.

**Refined by D132.** The original MIME class is decided from bytes before this
raw routing rule runs. D132 also requires explicit classes on derived, snapshot,
and internal object writes; D51's hot-media/cold-audit split for originals remains.

**Decision.** The primary consumers are **agentic coding harnesses** (Claude Code, Codex,
OpenCode). Four surfaces mount read-only where the environment allows: **P3** (navigate first),
**E0 artifacts** (Markdown + structure + *derived* media — figures, thumbnails, transcripts),
**E0 raw originals** — mounted but **off the navigation path**: reached only via explicit
pointers from P3 stubs / `document.md` frontmatter, for whole-file media ingestion (video /
audio / photos — conversion is lossy exactly there), with **mandatory data-access audit
logging** and **mime-routed storage classes** (agent-readable media → standard/nearline;
audit-only originals → archive) — reversing D37's never-mounted arm while keeping its storage
split — and the **K repo** (read-only checkout). **Precedence rule:** full mount/API parity is
required (some environments cannot mount; API/CLI then carry everything, including byte fetches
by artifact handle); when mounts are available, agents are instructed to prefer the filesystem
for everything a filesystem can do (navigate, read, grep) and reserve API/CLI for what has no
filesystem equivalent (semantic search, graph traversal, as-of, hydration, transcripts, deltas).
The system ships a **consumption skill** — versioned with the system, partially rendered per
deployment (scopes, mounts, enabled recipes differ) — teaching a cold agent the planes, the
grains (and why `claims_as_of` never answers "is it true now"), contradiction and freshness
semantics, the mount layout, the precedence rule, and the orient(K) → verify(spine) →
audit(evidence) motion. Scenario **S58** — a never-seen harness using the memory correctly from
the skill alone — is the skill's acceptance test, run per revision.

**Context.** Harnesses are exceptionally good at filesystem work; mounted trees cost the serving
stack nothing and fit how harnesses already operate. The raw-mount reversal: the old rule's
audit property came from *logging*, not unmountedness (a gcsfuse read is a GCS read under Cloud
Audit Logs); its Markdown-first intent is a *navigation* property (promotion ≠ reachability);
its real cost was archive-class retrieval fees — solved by routing storage class per mime, not
by denying access. For whole-file media the original **is** the artifact: duplicating a 2 GB
video into the artifacts bucket would be pure waste, and a transcript is precisely the lossy
rendering a multimodal agent needs to bypass. The skill is the D15 registry-renders-the-prompt
move aimed at consumers: the system must be usable well with zero human explanation.

**Consequences.** `media/` in artifacts holds only *derived* media; whole-file originals serve
from the raw mount. E0 gains a storage-class routing spike. EXIF / embedded-metadata exposure
via raw is accepted under per-deployment IAM — the deployment is one trust domain (D50); data
with a different trust boundary belongs in a separate deployment, never behind an in-library
filter. The skill joins the eval surface (S58). Requirements §Retrieval is reframed around
harness-first consumption.

**Amended by D116 (originals on the navigation path).** D51's "off the navigation path"
clause is withdrawn: every original is reachable from its document's directory alongside the
representation, not only through an explicit pointer. The rest of D51 stands, including its own
basis for the audit property — provider data-access logging, not unmountedness.

**Refined by D65 (media).** Confirmed and completed: raw pointers gain **typed source
locators** rendered as deep links (`original.mp3#t=873`) so the agent lands on the exact
moment/region, not a 90-minute file; unmounted parity requires a **locator-aware serving
operation** (a seekable, codec-aware segment — a naive byte-range is a false promise for
arbitrary video); the skill additionally teaches the three kinds of time and the derivation
disclosure labels. `plan/designs/media_design.md` §4/§8.

## D52. Execution classes are bound — no agent harness on volume or query paths; every LLM worker carries a ledger

**Decision.** Every worker in the system is one of three execution classes (inventory +
per-worker contracts: `plan/analysis/workers.md`): **deterministic** (pure computation; may
invoke non-generative inference such as embeddings or OCR), **programmatic LLM** (fixed-shape,
schema-constrained calls inside a cheap-first cascade — spend scales with ambiguity, never
volume, D4/D17), or **agent harness** (a Claude Code / Codex / OpenCode tool-loop session with
a declared write surface it may not exceed). Two bindings: (1) an agent harness may exist
**only on plane K and the review/audit seats** — never on a per-document, per-claim, or query
path (D9's zero-LLM query rule, generalized to the write side); (2) **any worker that gains an
LLM call gains an append-only transcript with it** — the D33 ledger discipline as a standing
rule for new workers, not a per-design choice.

**Context.** Compiling the worker inventory showed the discipline already holds everywhere
without being stated: the three load-bearing LLM workers (the extractor, the adjudicator pair,
the K writers) are exactly the three with transcript tables (`claim_extraction_decisions`,
`*_adjudications`, `knowledge_compilations`), and the harness surface is exactly plane K plus
review. A harness on a volume path would be unrecorded per-item improvisation at corpus scale —
the same failure D45 rejected for K routing — and cost/latency with no compensating judgment
gain.

**Consequences.** New workers classify before they are built; a proposed harness anywhere
outside plane K / review must argue against this decision, not drift in. The orchestration
design (`plan/designs/orchestration_design.md`) operationalizes the classes (queues, lanes,
budgets, DLQ); the schema's `pipeline_stage` / `pipeline_component` / `processing_target`
enums carry a value for every worker (schema §1).

## D53. Producer/checker separation across model families

**Decision.** Every **checking seat** — the sampled grounding judge (D32 layer 4), the
contradiction and citation-faithfulness evals (D22/O6, k_layers §7), the reviewer agent
consuming the D24 band and K plan-decision reviews, and the K reflection pass — runs on a
**different model family than the producer it checks**. With Codex/OpenCode fixed as plane K's
producer agents (requirements, D45), checker seats default to the **Claude family**; if a
producer changes family, its checkers move.

**Context.** Already stated for reflection in `k_layers_design.md` §7 ("a different
agent/model than the planner — fresh eyes"), assumed by D32's "self-grading is optimistic",
and implicit in D24's review-outside-the-proposing-context. Generalized here because the
failure mode is uniform: same-family checking correlates blind spots exactly where the design
depends on independence — a judge sharing the producer's family inherits the producer's biases
about what looks correct.

**Consequences.** Model assignments in `pipeline_component_versions` make the split auditable
(producer and checker versions name their models). Applies to every future eval/judge seat by
default; running a checker in the producer's family is a recorded exception, not a quiet
config choice.

---

> **D54–D56 provenance.** D54–D56 formalize the evidence-lifecycle analysis (July 2026) —
> review finding F3 (re-extraction inflation) + document versioning for watched sources —
> produced as two parallel independent analyses (internal + Codex) with a reconciling
> SYNTHESIS: `plan/analysis/evidence_lifecycle/`. Binding design:
> `plan/designs/evidence_lifecycle_design.md`. Numbers are placeholders to be measured
> (CLAUDE.md).

## D54. Testimony currency + the counting rule — evidence_count ≡ distinct current-testimony lineages

> **Refined by [D143](#d143-processing-layers-can-be-switched-off-per-deployment-and-per-request).**
> When a deployment's facts layer is off (or deferred for a version), reconciliation runs at a
> claims-mode component version that applies the same currency and counting logic but opens no
> fact follow-ups. In a configured deployment a reconcile computes `living` supersession only once
> the lineage's current version has complete claim occurrences, and a version's claims tail waits
> for earlier fact work of its lineage. The currency and counting contract is unchanged.

**Refined by D133; that refinement withdrawn by D138.** D133 made a container and its members one
counting lineage (`counting_lineage_id`). D138 removed container expansion, so no members exist and
the count stays `COUNT(DISTINCT doc_id)`. This entry is binding as written.

> **Refined by D73.** The testimony-currency and counting contract stands. Only D54's former
> K3-eligibility consequence is removed because there is no shipped K3 tier.

**Decision.** Claims gain **testimony currency**: a claim is *current testimony* iff it belongs
to its document lineage's current extraction basis under the lineage's versioning mode
(re-extraction: the superseded generation's claims flip non-current, wholesale by coordinates —
no content matching; `living`-mode version supersession: claims whose chunks left the current
version flip non-current; `snapshot` mode: version succession flips nothing). Currency is
**bookkeeping, never validity**: an append-only, reason-coded transitions ledger (the D33
pattern; replayable, D7) plus a cached flag — no adjudication, no `invalidated_at`, claims
immutable in every D3 sense; transaction-time reconstructions still see old generations. The
cached counts are redefined once: **`evidence_count`/`contradict_count` (relations and
observations) ≡ distinct document lineages with current-testimony support, per stance** —
invariant under re-extraction, version churn, and within-document repetition; D42's
independence math gets its denominator (distinct *external* lineages). Zero-current-support
handling splits by cause: **source/curator-driven** loss (living-mode removal, deletion at
source or by operator) **closes** solely-supported facts per shape (states: `valid_until` cap;
measurements: `invalidated_at` — D43 no-cap), recorded as `retracted_source_removal` — no
flag; **processing-driven** loss (a new extractor generation fails to re-derive a claim from
an *unchanged* file) is mechanically undecidable (artifact-corrected vs extractor-regressed
demand opposite actions) and is **flagged `support_withdrawn`** for review — the flag's *only*
trigger; the flag rate per extractor version doubles as the rollout canary. Flagged facts
carry their state in the retrieval envelope. K stability: compiled-page `inputs_hash` keys on **fact state**, never raw
claim IDs; claim-grain citations key on `(lineage, chunk_content_hash)`; "a new claim row for
the same testimony" is not an evidence change (the stale-storm guard). Retrieval claim
primitives default to current testimony with an audit opt-in; P1's default channel indexes
current testimony only (re-extraction replaces the searchable claim; the audit channel sees all
generations).

**Context.** Review F3: evidence-once is keyed `(fact_id, claim_id)`, and a re-extraction mints
new claim IDs for the same sentences — every extractor generation doubled the headline
confidence signal (D9 reranking and adjudication weight), non-uniformly (only
re-extracted documents inflate), while duplicate generations polluted claim search. The
orchestration lanes (D52-era work) make re-extraction routine, so the leak was structural.
Both parallel analyses converged on the counting meaning ("current testimony from distinct
sources — never claim rows, extractor generations, source versions, or poll cycles"); the
divergent mechanism (a reified evidence-basis layer with a cross-generation assertion matcher)
was **rejected** — the matcher is the riskiest component in either proposal and every consumer
is servable from coordinates the pipeline already records; it remains the documented
documented alternative in exact-key mode only, adopted only on measured insufficiency (SYNTHESIS §2; design §9).

**Consequences.** Counts become comparable across facts again and mean what consumers always
assumed. Fail-safe direction preserved: withdrawn support flags, never silent vanishing (the
D25 lesson). Schema: a currency ledger + cached flag on claims; count-definition comments on
relations/observations; `support_withdrawn` review kind. Recount cost is bounded (a lineage's
evidence links) — hub-lineage cost is a spike.

**Refined by D65 (precision fix).** Three identities kept apart: the **source snapshot**
(`version_id`), the **representation** (`representation_id` — one conversion run's immutable
output; a version can own several generations, one current), and the **extraction basis** =
`(representation_id, blockizer_version, structurer_version, extractor_version)` — so "the
toolchain changed" and "the source changed" are formally distinct events, and the structurer
(already an extraction boundary in D56's `extraction_input_hash`) is named in the basis. This
matters most for media, where the common upgrade is the *converter* (a better ASR/VLM
re-reads unchanged bytes → a new representation object): such upgrades flow the
processing-driven ruleset exactly as an extractor bump does (currency swap; counts unmoved —
same lineage; `support_withdrawn` on non-rederivation; never retraction). The basis
coordinate is persisted on occurrence records and currency transitions.
`evidence_lifecycle_design.md` §1/§3; `plan/designs/media_design.md` §6.

## D55. Document lineages and immutable versions — connector-native identity; snapshot vs living semantics

> **Partially superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Lineages remain stable source
> identities and P3 serves the completed current version. A P3 folder path may
> move on type/topic/title or shard changes: store `doc_id` and resolve its applied
> publication path. The F6 stable-folder-path clause is withdrawn. K citations,
> immutable versions, testimony currency and paid-work reuse are unchanged.

> **Refined by [D140](#d140-declared-effective-periods-section-keys-and-version-aware-references) (2026-09-30).** A `snapshot` lineage's versions may carry declared
> **effective periods** (when the text is in force). An identical-byte observation that
> declares a period adds it to the existing version: a period is neither snapshot
> metadata nor extraction input, so the metadata no-op rule below is untouched.
> `current_version_id` keeps its meaning (the served version: newest non-deleted version
> whose processing completed); time-scoped reads select versions by period. `living`
> lineages cannot declare periods. Versions may carry an immutable caller `version_key`
> (pinned references address it); `source_version_ref` remains the mutable cursor. The
> A→B→A case already creates a new version (migration `p3_01_0008` dropped per-lineage
> content uniqueness); D140 relies on that.

> **Refined by [D135](#d135-a-caller-can-delete-a-document-soft-lineage-grain-finish-or-refuse)
> (2026-09-23).** Lineage deletion (operator or source-observed) now tombstones every version
> with the lineage. The identical-byte no-op below therefore never matches a deleted version:
> bytes that return after a deletion become a new version and are processed afresh, and D56
> reuse never draws on a deleted version. "Resurrecting" a tombstoned lineage still revives the
> lineage identity, not its retired testimony. Everything else here remains binding.

> **Clarified 2026-07-30 (metadata no-op):** an identical-byte observation may
> advance `source_version_ref` so a connector does not refetch forever, but it
> never mutates the existing version's `source_modified_at`. That timestamp is
> stable extraction input and feeds immutable claim `asserted_at`; changing or
> clearing it without reprocessing would make the version row disagree with its
> derived header and claims. The revision value is therefore a mutable connector
> cursor, not permission to rewrite semantic snapshot metadata.

**Decision.** The *logical document* is a **lineage** (stable `doc_id`) identified by
connector-native **`(source_kind, source_ref)`** (Drive file ID, message ID, watched URL;
renames/moves are metadata over a stable ref; a new ref is a new lineage). Lineages carry
append-only **version** rows (one per observed snapshot; conversion/structure provenance,
artifact URIs, `source_modified_at` → derived claims' `asserted_at`, D41) referencing
deduplicated **content objects** (bytes stored/converted once per `content_hash`, even across
lineages). Each lineage has a **`versioning_mode`**: **`snapshot`** (fail-safe default — every
version is independent dated testimony forever; right for versioned archival sources) or
**`living`** (the current version is the source's standing statement; superseded-version-only
claims lose currency per D54). **Absence is never *silent* retraction — in `living` mode,
removal retracts** (stress-test amendment O-B; the interim `removal_semantics: review`
softener was **removed** on user review — a documented alternative, not a dial): removal of a
fact's **sole current support** adjudicates the fact closed, **per shape** — relations and
effective-state observations get `valid_until` capped at the version's `source_modified_at`;
measurement/fixed-period observations get `invalidated_at` instead (capping valid-time would
violate D43's no-cap rule — the figure stays true *of its period*; what ends is our belief) —
both recorded as `retracted_source_removal`: loud, attributed, reversible; with other current
support, decrement only. Rationale: `living` *declares* the current version the source's
standing statement — serving a fact whose only support left that statement, while a review
queue waits, is the zombie-fact failure; wrong retracts are visible and self-healing. Every
source class the softener seemed to serve is served by the modes themselves (rolling logs are
misclassified snapshots; a messy living doc's sole-supported facts deserve to end); its re-add
condition — a measured source class with unacceptable false-retract rate that snapshot cannot
serve — is recorded in the design. The `support_withdrawn` review flag survives independently
as the *re-extraction* zero-support path (D54). Retraction checks evaluate **after the
connector's sync cycle completes**, so an intra-cycle section *move* resolves as a support
swap, never retract-then-reassert. **Deletion is uniform** (user decision): deleting a
document — one version, a lineage by operator, or **the file observed deleted at its source**
(treated as lineage deletion, stamped with the observing sync cycle) — removes its
contribution: claims retained as history with currency ended; solely-supported facts closed
per shape, recorded; no flag, no per-mode split. A source also always retracts by asserting a
retraction — itself a claim. Changed content is **new testimony** through ordinary E2→E3 (supersession
where it conflicts — D3/D4/D43 unchanged). Watched-source ingestion debounces (a stability
window coalesces rapid edits; unchanged revision/etag and unchanged bytes are no-ops).
Deletion gains a grain: delete a version (currency ends; lineage continues) / delete a lineage
(the existing cascade) / hard-forget (S55 semantics across versions). P3 paths and K
citations anchor on lineages (the F6 stability contract).

**Context.** The system had no model for a document that changes — the primary ingestion mode
for every target deployment (watched Drive folders, mail, URLs). Without lineage identity,
every edit is an unrelated document and the unchanged 95 % of its content double-counts —
versioning *is* the inflation problem at document grain. The E0 GCS layout
(`<doc_id>/<content_hash>/…`) always implied this design. The snapshot/living split is the
honest answer to "what does an edit *mean*": a property of the source, not of the system —
and the parallel analyses' one gap in each other (Codex missed `snapshot`; the internal
analysis initially had occurrences only implicitly) is reconciled in the SYNTHESIS.

**Consequences.** `documents` becomes the lineage table; new `document_versions` +
`content_objects` (schema §6); sections/chunks/claims hang off versions with the lineage
denormalized. Refines D37 (identity) and enriches D41 (per-version assertion times). Connector
identity rules per source kind are a named spike.

## D56. Content-addressed reuse — the cost of a new version is proportional to the edit

> **Refined by [D140](#d140-declared-effective-periods-section-keys-and-version-aware-references) (2026-09-30).** The date among the "stable header facts" is the
> chunk's **text origin time**, recorded once when the chunk is created: the text origin
> time of the earliest chunk, dated no later than the new version, of a non-deleted version
> of the lineage with the same
> date-free reuse identity (own and neighbour block hashes, non-date header facts,
> toolchain versions), else the new version's source time. It replaces both date header
> facts in the key, is the date in the E2 header, and is the `asserted_at` of claims
> freshly extracted from the chunk. Otherwise every dated version missed every key and
> this decision's cost promise did not hold. [D162](#d162-split-oversized-chunks-before-embedding) gates both versions.

**Decision.** Extraction and embedding work is keyed by **content, not by document version**:
E2 idempotency keys on the **`extraction_input_hash`** — a fingerprint of **stable components
only**: the chunk's own block hashes + neighbor-chunk block hashes + stable header facts + the
extractor version + the structurer version (a stable config string — so a deliberate structurer
bump, which can reclassify section roles that Selection depends on, is a re-extraction boundary
by key construction; Codex review F10). **No LLM output participates in the key** (section path, summaries, and the
E1 prefix are excluded — non-deterministic across re-runs, they would make the key unmatchable:
the ~0%-reuse hazard; LLM-derived context is instead **carried forward** for unchanged regions,
D7 replay discipline — amendment A3). An unchanged chunk reuses its claims (re-attached to the
new version's chunk row); a chunk whose *neighbors* changed correctly re-extracts; embeddings
key on (chunk content hash, embedding version); conversion artifacts on (content object,
converter version). Reuse alignment is a **block-hash sequence diff** (A1) with
anchor-stabilized chunk boundaries (A2) — mechanics bound in `e1_chunks_design.md` §7. Reconciliation (D54) runs once per completed
basis change and emits **delta-only** K triggers. The efficiency ladder, cheapest exit first:
connector-metadata no-op → content-object no-op → conversion reuse → chunk-grain extraction
reuse → delta-only downstream. The claim-occurrence record is the **`chunk_claims` map**
(written on fresh extraction and on reuse — one immutable claim attaches to every
version-chunk that carried it; exact, never inferred from content-hash joins) — how
`claims_as_of` answers over living documents.

**Context.** An hourly watcher over an edited corpus must not pay per-version costs
proportional to document size (a 50-page doc with a two-paragraph edit re-extracts ~2 chunks,
carries ~148 forward). Extends D12/D25's content-hash idempotency one grain down — same
principle, finer key. The known boundary (chunk-boundary shift re-hashing unchanged text) is
bounded by section-aware chunking and measured by the reuse-rate spike; boundary-stabilized
chunk packing is bound in `e1_chunks_design.md` §4 (the spike measures its parameters, not whether it exists).

**Consequences.** Chunks gain content/input hashes; E2 workers check the reuse key before
calling the model; the E2/E3 cost model for watched sources scales with edit volume. Reuse
hit-rate and per-source conversion floors are spikes.

**Refined by D65 (representation-aware reuse).** "Conversion artifacts key on (content
object, converter version)" becomes an **identified immutable object**: the
`document_representations` row (representation-addressed artifact paths; a version's
`current_representation_id` swaps only on downstream completion — `media_design.md` §6).
Reuse gains the representation dimension (a chunk belongs to a representation's block grid;
an unchanged toolchain re-run replays the stored representation per D7), and the
`chunk_claims` occurrence map becomes the **occurrence-grain provenance home**: it carries
the resolved derivation labels + locator set for the claim occurrence (schema §7), because
those vary per representation generation even when the claim text does not (timestamps,
speaker labels, model family). D57–D58 formalize the chunking-strategy design discussion (July
> 2026), including the stress-test amendments A1–A3
> (`plan/analysis/evidence_lifecycle/stress_test_amendments.md`). Binding design:
> `plan/designs/e1_chunks_design.md`. Numbers are placeholders to be measured (CLAUDE.md).

## D57. The block substrate — a deterministic blockizer owns identity; sections snap to the block grid

> [D162](#d162-split-oversized-chunks-before-embedding) supersedes the blanket
> blockizer-bump reuse rule below for `07b` → `07c`. Versioned block grids and
> section snapping remain binding.

**Decision.** Between conversion and everything else sits one deterministic layer: the
**blockizer** (ours, versioned `blockizer_version`) derives the document's **block sequence**
(paragraph-grain structural atoms: paragraphs, headings, list items, atomic tables, code
fences) from `document.md` via CommonMark-grammar segmentation + normalization, emitting
`blocks.json` (ordinal, type, char span into document.md, best-effort page/bbox provenance,
`block_hash`). **Converters do not produce blocks** (they are heterogeneous — Mistral OCR
exposes only per-page Markdown): the converter contract is `document.md` + a page map +
`media[]` (refines D38), and one shared blockizer runs downstream of every route — no
per-converter block semantics can drift. `document.md` stays clean Markdown — the immutable,
content-hash-addressed **coordinate system** that claims' spans, blocks, sections, and chunks
all reference by offset. Blocks are **not Postgres rows** (sidecar + derived keys only, the
D37 split). **PageIndex sections are persisted as block ranges**: a deterministic snap rule
normalizes the structurer's LLM-drawn spans onto the block grid (backward-snap, partition
enforcement, nesting validation, degrade-to-parent — a document never fails structuring).
Direction invariant: sections are *expressed in* block coordinates; **blocks are never derived
from sections** (LLM output must not touch the identity layer). Blocks alone carry identity
through edits (the D56 diff); sections carry meaning; both are views over one text.

**Context.** The chunking discussion's two corrections: (1) the idealized "converters emit
blocks" story fails against real tools (closed OCR outputs), so blocks must be derived by one
deterministic parser we own; (2) "chunks are whole blocks" ∧ "chunks never cross sections" is
satisfiable only if sections are unions of whole blocks — and LLM span output needs a
deterministic normalization target anyway (the system's standing propose/dispose pattern).
Block imperfection is tolerable by design: a mis-merged block costs diff *locality*, never
correctness — a far lower bar than sections, which is why blocks and not sections carry
identity.

**Consequences.** New E0 artifact (`blocks.json`) + `blockizer_version` on versions; grounding
gains one fixed coordinate system with tiered source provenance (exact into document.md;
page/bbox best-effort); a converter swap or blockizer bump is a document-wide reuse boundary
(route pinned per lineage). Design: `e1_chunks_design.md` §2–§3.

**Refined by D65 (media).** The best-effort provenance tier generalizes from `{page?, bbox?}`
to the typed **`SourceLocator` union** (page / image region / time range / video region —
version-pinned, precision-honest, integer milliseconds), fed by the converter's **source map**
(the page map generalized). Blocks from time-coded media carry time-range locators the same
way paper blocks carry pages. `e1_chunks_design.md` §2; `plan/designs/media_design.md` §4.
[D162](#d162-split-oversized-chunks-before-embedding) also allows hosted chunk boundaries inside blocks.

## D58. Chunks are non-overlapping runs of whole blocks; retrieval is multi-granularity by architecture

> Anchored whole-block packing is the base packer for every binding.
> [D162](#d162-split-oversized-chunks-before-embedding) adds lossless cuts of oversized
> candidates for the pinned hosted binding. Section ownership and non-overlap still apply.

**Decision.** A chunk is an ordered run of **whole blocks within one section**, packed by
semchunk (the imposed constraint, kept as the packer) to a measured token budget, with
**anchor-stabilized boundaries** (packing restarts at content-defined anchor blocks, so an
early edit perturbs packing only to the next anchor — load-bearing for sectionless documents).
**No overlap, ever**: overlap double-extracts (duplicate claims within one generation — the
inflation D54 just killed), bloats P1 with near-duplicates, and its offset-arithmetic
boundaries destroy D56 reuse; the E2 bundle's ±N neighbors provide cross-boundary context
explicitly instead. Edge rules: an oversized *atomic* block (a table) becomes its own
oversized chunk; a pathological giant paragraph falls back to deterministic sentence-splitting.
`chunk_content_hash = hash(ordered block hashes)`; the reuse key adds `structurer_version`
(F10) and per-chunk commits under batching (F9). **Embedding granularity:** the dilution
problem is answered by architecture, not tiny chunks — **claims are the needle index** (P1
embeds every decontextualized claim; the ideal fine-grain unit by construction), **chunks are
the passage index** (sized for coherence; BM25 catches verbatim needles; RRF fuses), and
default search recipes **filter out `references`/`nav`/`boilerplate`/`legal` chunks by role**
(a normalized section-authority join inside ranked search; D25 untouched). **Extraction
batching** decouples cost from granularity: E2 batches a section's contiguous chunks per call
(bundle shared; claims still anchor per-chunk; idempotency keys stay per-chunk). The
**embedding-model choice (questions #3) is the design's one open branch point**: conventional
model → the E1 prefix stage exists (stored, carried forward); contextual model → the prefix
stage is deleted. Everything else is invariant across that branch.

**Context.** Chunks serve six masters (retrieval granularity, embedding quality, extraction
units, grounding, reuse stability, cost); the user's dilution objection is correct for
chunks-only systems and answered here by the claims channel — small-chunk/sliding-window
strategies approximate what decontextualized claims already are. Sliding windows are the worst
choice on every axis that matters to this system.

**Consequences.** semchunk honored as packer; token budget, anchor criterion, batch size,
blockizer fidelity, and reuse hit-rate are spikes (`e1_chunks_design.md` §10); P1 chunk rows
gain a role scalar; the E1 design no longer blocks on #3 — it branches on it.

---

> **D59 provenance.** D59 resolves the **attributed-stance / qualitative-belief fork** — review
> finding F2 (`plan/analysis/design_review_2026_07.md`), left open through the observations and
> lifecycle designs — by user decision (July 2026): option 2 of the fork (keep attributed
> stance; normalize to holder-anchored observations), with option 3 (surfaced distributions)
> recorded as the documented alternative.

## D59. Attributed stance is a keep class — stances become observations on their holder

**Decision.** E2 Selection's opinion-drop narrows to **unattributed** opinion. A stance
**attributed to a resolvable holder** — "X said / believes / prefers / opposes Y", including
the document author's own voice (the bundle header names the author, so an email's "I think we
should delay" attributes to its sender) — is a **verifiable proposition about X** (D32's
attribution rule already carries the epistemics: "*X said* Y" entails "X said Y", never "Y")
and is **kept**: extracted as an attributed claim, then normalized (E3) into an **observation
anchored on the holder** — statement e.g. "Bob opposes the pricing change" — untyped and
bi-temporal like every observation, on unchanged D43 machinery. A changed mind is **ordinary
supersession** (a stance is an effective state: the old stance's window caps at the new
stance's asserted time — "what did Bob think in March?" is an ordinary as-of query);
conflicting same-time reports of X's stance coexist via `contradiction_group`. **The guard:**
a stance claim never asserts its *content* as a world-fact — no relation or observation about
Y itself is ever derived from "X believes Y"; only the stance-about-X. Still dropped,
unchanged: holderless opinion, advice, hypotheticals, generic truisms (the rest of the D31
Selection list); a stance whose holder cannot be decontextualized to a resolvable entity
falls back to **drop** (the existing `opinion` ledger reason, which now means
*unattributed-only*).

**Context.** For the target deployments (assistant, agency brain, law engine), "what does X
think about Y, and did it change?" is core memory content, and the blanket opinion-drop
discarded it at extraction (F2). The keep/drop line is verifiability, exactly as D34 states —
what changed is recognizing that *attribution makes a stance verifiable*: you can check the
source and confirm X said it. Stances then get precisely the treatment they need for free:
they change over time, which is what bi-temporal observations with supersession were built
for. **Documented alternative (not built):** surfaced distributions — store every stance
assertion, never adjudicate a current stance, surface the spread ("3 for, 2 against, shifting
over June"); adopt only if group-stance distributions prove load-bearing, on measured demand.

**Consequences.** Scenario S37 ("who disagreed with the ESB decision?") unblocks: stance
observations, holder-anchored, semantically searchable, as-of-queryable. Selection's rubric
and golden set gain stance keep/drop coverage (extends D22/D35; **stance-holder resolution
quality is a spike** — "the team" must resolve to the right entity or the candidate drops).
Requirements §E2 updated; refines D31/D34 (the Selection lists), touches no schema DDL
(stance observations are ordinary `observations` rows; the drop ledger's `opinion` reason
narrows in meaning).

---

## D60. The library boundary — this repo is the complete single-deployment memory system; the human/operations layer is a separate product

**Decision.** The system ships as an **open-source library (Apache-2.0) with a commercial cloud
around it** — the Sentry-shaped split: fully self-deployable OSS, with the cloud absorbing the
infrastructure hardship and adding the human layer. This repo delivers the **complete memory system
for one deployment**: every stage that determines what the memory believes and whether it can be
trusted — E0–E3, the registries + resolution cascade (D17), supersession/contradiction (D3/D4/D43),
grounding (D32), the K compile machine (D45–D47), P1/live graph/P3, the retrieval primitives/recipes/envelope
+ MCP server + CLI + mounts + consumption skill (D48–D51), the review CLI (D24), the eval harness +
canaries (D22/D35), cost metering with enforced budgets, DLQ, and the deletion cascade — plus a
runnable self-host stack (D61). Two **binding constraints on all future design work**:

1. **Correctness is never gated.** No mechanism that determines whether the memory can be trusted
   may live outside this repo or be conditional on a commercial offering.
2. **The cloud consumes this library unmodified**, through published extension points; no extension
   point may allow a consumer to bypass an invariant (ingestion always writes through E0; review
   always appends reversible D24-style verdicts; a control plane is never an authority for E/K/P
   truth).

Two **documented non-goals of the library** (scope boundaries, not phases): a **human web UI** — the
consumers are agent harnesses, and the agent surfaces (API / CLI / MCP / mounted filesystems) are the
complete consumption story (D48–D51; D24 already draws exactly this line for review tooling — CLI in
the library, web UI outside — generalized here to every surface); and a **multi-tenant control
plane** (orgs/users/SSO, billing, fleet management) — one deployment is one trust domain (D16, D50),
and operating *many* deployments is the cloud product's job.

**Context.** Written into the decision log — rather than left as business context — because this
boundary erodes *silently*: a design doc casually assumes a dashboard exists, or a
correctness-adjacent feature lands cloud-side under revenue pressure, and each step looks small. The
split principle in one line: **agents get the library; humans and operations get the cloud.** The
system's designed consumers are agent harnesses (requirements §Retrieval); a web UI appears nowhere
in the library's design, so the human layer is a genuinely separate product, not a carve-out that
weakens the OSS — which is also why the biggest commercial risk is *not* giving away too much but
shipping an OSS that nobody can run or trust (either kills the adoption the cloud depends on). The
supporting analysis lives in the (private) cloud repo; per Rule 1 the reasoning is carried inline
here so this entry stands alone.

**Consequences.** Future designs must not assume a web UI or shared tenancy. The retrieval API
carries a swappable perimeter-auth seam (API keys in the library; D50's trust model unchanged).
Watched-source/connector contracts (D54) write through E0, never around it. `README.md` carries the
outward promise (the "Open source and the cloud" section); `CLAUDE.md` Rule 3 carries the inward
enforcement; requirements name self-hostability explicitly. Governance instruments (CLA with a
relicense grant, trademark policy) are tracked in `questions.md` and must be settled before outside
contributions are accepted.

**Phase-7 scope reconciliation (2026-07-21).** "Complete memory system" means the OSS library
ships the mechanisms required for correctness, portability, and one-deployment self-hosting; it
does not absorb the hosted service's operating policy. The library therefore owns resumable
backfill/reprocessing, reproducible scale batteries, provider-neutral I/O batching, cost metering
and configurable budget parking, typed telemetry plus CLI inspection, the deletion contract and
adapter hooks, release artifacts, and a portable-state/restore contract. Real corpus forecasts,
monetary ceilings,
HA/failover topology, dashboard backends, backup schedules, fleet capacity, on-call runbooks, and
vendor-specific topology tuning belong to the deployment operator or `ultimate-memory-cloud` and
are not OSS implementation gates. Reference adapters remain in this repo; operating the reference
deployment does not. A hard-forget operation must purge every active library-controlled surface
and emit durable state that prevents a restore from resurrecting forgotten data; physically
expiring provider backups is the operator's implementation of that contract. This is an
application of D60's existing boundary, not a new subsystem or a retreat from correctness.

---

## D61. Provider ports — the deployment substrate is pluggable; the imposed constraints become the reference deployment

> [D162](#d162-split-oversized-chunks-before-embedding) replaces semchunk with anchored block packing.

> **Partially superseded by [D157](#d157-postgresql-18-is-the-reference-server) (2026-11-14).**
> PostgreSQL 18 replaces every PostgreSQL 19 runtime/image requirement in
> this entry, including prerelease upgrade policy and the RC-only compiler
> workaround. Relational live graph, search and other contracts survive.
> References to PostgreSQL 19 below record historical decisions or measurements.

> **Amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders) for corpus storage/mounts.** The existing S3
> adapter serves mountable.io, AWS S3, GCS XML/HMAC and MinIO; local FS is the dev
> adapter. The port adds only streamed whole-object replacement, paginated prefix
> listing and idempotent deletion for mutable P3. No native GCS adapter or separate
> raw/artifact customer mounts; managed mounting is the remember.dev-ticket CLI
> contract. Immutable E0 writes and other provider boundaries remain.

> **D152 measurement extension.** Retained-resource evidence is a narrow
> substrate capability. Its engine-owned classification/native capture and
> exact ACK contract are defined in
> [storage capture](plan/designs/storage_capture_consumer_design.md).
> Provider facts do not author memory truth or customer charges.

> **D98 amendment (2026-08-27).** D61's no-engine-abstraction principle
> survives, but LadybugDB is removed from the fixed engine identity. The graph
> implementation is PostgreSQL 19 SQL/PGQ plus bounded frontier functions
> (since the D98 RC 1 amendment, a relational one-hop join instead of SQL/PGQ).

**Decision.** The deployment *substrate* is reached only through narrow **ports** (interfaces with
swappable implementations), each with exactly **two maintained adapters** — a **self-host adapter**
and the **reference adapter** (which is also what the cloud offering runs):

| Port | Self-host adapter | Reference adapter |
|---|---|---|
| Object store (raw, artifacts, snapshots) | S3-compatible (e.g. SeaweedFS, which the Compose profile bundles); local FS for dev | GCS |
| Task queue / scheduler (at-least-once announcement, scheduled delivery, rate limits) | Postgres-backed queue (`SKIP LOCKED`; application retry/DLQ state is the row, D12/D67) | Cloud Tasks + Cloud Run jobs |
| Mount publication (P3 + artifact/raw/K mounts, D51) | local directory trees | GCS + gcsfuse |
| K git remote | any git remote | hosted per-deployment repo |
| Model / embedding providers | BYO keys | configured providers |
| Telemetry export | OTLP / stdout | managed collection |
| Auth perimeter | API keys (the D50 trust model) | swappable middleware (SSO lives outside the library) |
| Hard-forget manifest + store purge capabilities (D74/D94) | dedicated append-only manifest root + LocalFS/local-Git erasure; PostgreSQL transaction scrubs P1 state | separately durable manifest store + reference object/mount/K erasure; PostgreSQL transaction scrubs P1 state |
| Retained-resource evidence (D152; measurement only) | qualified native local/store capture capability | authenticated scoped native-provider capture capability |

**Anti-goal — the engine is not abstracted.** PostgreSQL 19 with
pgvector/pg_textsearch and the live relational/bounded-frontier graph (SQL/PGQ until the D98 RC 1 amendment), the E/K/P data model,
PageIndex/semchunk/Claimify, and the K compile machine are the system's *identity*, not substrate; no
port wraps them, and no design should hedge on them. The requirements' former "Imposed constraints"
section is re-titled the **reference deployment**: the fixed production profile (Postgres on Hetzner;
GCP Cloud Run jobs via Cloud Tasks; GCS + gcsfuse) — now *a profile of the ports* rather than an
assumption embedded in every design.

**Context.** As previously written, the requirements pinned the deployment substrate to one vendor's
cloud accounts — an "open-source library" a self-hosting user could not actually run (D60's
biggest-failure-mode). The port set is deliberately narrow — substrate only, two adapters each,
provider maximalism rejected — so the fix costs little: the queue port's self-host adapter is barely
new machinery (dead-letter state is already Postgres rows), mount publication already produces plain
generated files (D40), and the K driver already speaks ordinary git.

**Consequences.** Requirements §"Imposed constraints" reframed (fixed engine choices vs. ports vs.
reference profile). Designs that reference Cloud Tasks/GCS semantics mean the *port contract*
(at-least-once delivery, scheduling, rate limiting, immutable versioned paths, read-only mounts)
with the reference adapter as one implementation. A runnable self-host stack (docker-compose
profile) becomes definable — part of the D60 deliverable. The packaging/distribution design
(packages, deployment profiles, upgrade + migration policy) is a planned design doc, tracked in
`questions.md`.

**Refined by D62 (the queue row, strengthened).** The task queue port is **delivery-only**:
`processing_state` (D12) is the sole authority for what must run; both adapters merely *announce*
rows (self-host: `LISTEN/NOTIFY` + `SKIP LOCKED` claiming with transactional enqueue; reference:
Cloud Tasks push), and one **janitor sweep** re-announces lost deliveries on both — closing the
reference adapter's non-transactional-enqueue window with the same mechanism. A third
**test-tier** in-process adapter exists as test infrastructure, outside the two-maintained-adapter
discipline. `packaging_distribution_design.md` §3.

**Refined by D67 (queue state and vocabulary).** The port announces an existing
`processing_state` row by `processing_id`; route and `not_before` in a delivery envelope are
snapshots only. Postgres owns nullable lane, due time, defer reason, handler-attempt limit, and the
DLQ. The self-host initial wake is a schema-owned transactional `AFTER INSERT` notification, not a
port-side insert; explicit port announcements only wake existing rows. Cloud Tasks delivery
attempts and self-host wake-ups cannot consume an application attempt.

**Refined by D74/D94 (portable hard-forget).** `ForgetManifestPort` is the sole
durable source of lineage-forget intent outside the ordinary restore set.
`ObjectPurgePort`, `CorpusFsPurgePort`, and `KGitPurgePort` are narrow erasure
capabilities implemented by the same two maintained store adapters above, not
new engine abstractions or provider families. PostgreSQL P1 state is scrubbed
inside the PostgreSQL transaction, not through a separate adapter. Every
serving readiness pass re-honors every manifest; local completion is progress,
never permission to skip a separately restored store or database.

---

> **D62 provenance.** D62 formalizes the packaging/distribution brainstorm (July 2026, user +
> Claude; PR #37), filling the unwritten design D60/D61 named. Binding design:
> `plan/designs/packaging_distribution_design.md`.

## D62. Delivery artifacts, delivery-only task execution, and the enforced code architecture

> **Amended 2026-09-24 (bundled object store):** the Compose self-host profile
> runs **SeaweedFS** (`chrislusf/seaweedfs`, Apache-2.0) as its S3-compatible
> object store instead of MinIO. The pinned MinIO image became unpullable
> (quay.io answers 401 for `minio/minio`, and Docker Hub has no matching
> tag). SeaweedFS covers everything the self-host object-store adapter uses
> (path-style SigV4, bucket create, conditional create with
> `If-None-Match: *`, user metadata, list/delete) and is the store the
> commercial cloud already runs. "Postgres + MinIO + api + worker" below
> reads "Postgres + SeaweedFS + api + worker"; the rest of D62 is unchanged.

**Decision.** The library ships as **three artifacts**: the GitHub repo (source + the design
corpus), **one PyPI package positioned as the client** (base install = typed SDK + CLI + MCP
server; extras `[server]`, `[connectors-*]`, `[k]`; the original 2026-07-13 naming was later
superseded by D76: dist/import `rememberstack`, CLI `remember`, product RememberStack, canonical
home `remember.dev`; the pre-release mechanical rename is complete), and
**one shared container image on GHCR + a CI-tested docker-compose self-host profile** (Postgres +
MinIO + api + worker; one image runs the API, worker, or setup command because those processes
share the same package and dependencies; the ten-minute quickstart is a release gate). The **client surface** is: query
(SDK/CLI/MCP), **lineage-aware ingest** (`source_kind/source_ref/source_modified_at/
versioning_mode` optional on push — external feeders get full D54–D56 lifecycle semantics;
writes always through E0), **connector management never execution** (connectors run
deployment-side — sync-cycle semantics must not depend on a client process), and the D24
review/admin CLI. **Task execution is one model with two delivery shells**: work is
`processing_state` rows (D12 — the sole authority); handlers are registered per stage,
idempotent, shell-agnostic; the self-host shell wakes on `LISTEN/NOTIFY` and claims with
`SKIP LOCKED` (enqueue transactional with the caller's state writes), the reference shell is
Cloud Tasks push; a **janitor sweep** re-announces lost deliveries on both. **The code
architecture is hexagonal with mechanically enforced arrows**: `model/core/spine/ports/
adapters/llm/workers/surfaces/eval/profiles`; core is pure and infra-free; SQL only in
`spine/`; vendor SDKs only in `adapters/`; **import-linter contracts fail CI on illegal
imports** (architecture erosion fails loudly); profiles are explicit composition roots — no DI
framework. **Portability rides rebuild-first (D7, refined by D75)**: portable state = Postgres +
raw/artifact objects + the K repo + the separately durable D74 manifest root; native operator tools
move the authoritative stores, readiness re-honors deletion before serving, and projections rebuild
after restore — the cloud↔self-host migration path in both directions without a transport subsystem.

**Context.** Fills D60's deliverable and D61's profile mechanics. Redis/arq was considered for
the self-host queue and not chosen for maintenance: a second stateful service in every
deployment and the loss of transactional enqueue, bought for throughput this LLM-bound
pipeline never needs — the port contract still admits a community adapter. The delivery-only
framing dissolves the push-vs-pull asymmetry the two shells would otherwise leak into
application code.

**Consequences.** Roadmap §3 and Phases 0/5/7 updated (port interfaces + self-host adapters +
compose in Phase 0; PyPI packaging in Phase 5; release engineering + portable restore drill in
Phase 7). The remaining stack-convention slots (package manager, lint, CI provider, secrets)
still gate WP-0.1. `questions.md` §11a's packaging item closes; the rename + CLA gates stay
open there.

**Refined by D67 (task execution only).** Both shells announce a `processing_id`; any route or
schedule values carried by the delivery provider are non-authoritative snapshots. The handler
re-reads Postgres, where lane, `not_before`, defer reason, application attempts, budget parking,
and dead-letter state have one normalized home. The self-host schema trigger couples initial row
creation and `NOTIFY` in one transaction; the delivery port never creates the row.

> **Superseding note (2026-07-17) — `PLAN-RECONCILIATION-WP-0.1-STACK-CONVENTIONS` /
> WP-0.1.** The final historical sentence above no longer describes the repository: the
> formerly open package-manager, lint/format, layout/naming, CI-provider, and secrets/config
> slots now have merged implementations or binding enforcement. [PR #39](https://github.com/writeitai/remember-stack/pull/39)
> (merge [`eccc693`](https://github.com/writeitai/remember-stack/commit/eccc693a16d3e32305f142f8f6e04273793996e0))
> established `uv` with a committed [`uv.lock`](uv.lock), Hatchling in
> [`pyproject.toml`](pyproject.toml), the single-package [`src/rememberstack/`](src/rememberstack/)
> layout and test naming, Ruff/Pyright/pytest/coverage, and GitHub Actions
> [CI](.github/workflows/ci.yml). [PR #41](https://github.com/writeitai/remember-stack/pull/41)
> (merge [`ec5ce3a`](https://github.com/writeitai/remember-stack/commit/ec5ce3ac8e3ca3850ac0eab4e3bce7a8dc87d470))
> established the typed pydantic-settings/`SecretStr`/`SecretBytes` convention and Ruff's ban
> on direct environment access. That evidence supersedes only D62's obsolete WP-0.1 gate
> claim: it closes the roadmap stack-conventions gate and records WP-0.1 done. It does **not**
> claim that D61 ports, the two delivery shells, the intended hexagonal package directories,
> or import-linter contracts are implemented; those remain the planned
> [WP-0.4](plan/plans/phase-0-foundations.md). D76 later closed the mechanical release rename,
> and D77 closed the remaining owner governance gate through explicit risk acceptance and the
> repository-native bounded CLA.

## D63. The embedding model is port configuration; default `qwen3-embedding-8b` via OpenRouter — the E1 branch resolves to conventional + prefix

**Decision.** The embedding model is **per-deployment provider-port configuration** (D61), never
architecture: every embedded artifact already carries an embedding version resolving to
`pipeline_component_versions` (model, dimension, params), and changing models is a
version-scoped re-embed batch (D7/D12), not a redesign. The **shipped default** is
**`qwen/qwen3-embedding-8b`** served through the OpenRouter adapter of the embedder port
(OpenAI-compatible embeddings API; $0.01/M input tokens, 32K context — a starting point to
re-verify at contract time), with **self-hosting the open weights (Apache-2.0) as the second
documented adapter** of the same port. This resolves the E1 branch point
(`e1_chunks_design.md` §5): the default is a **conventional** (non-contextual) embedder, so the
**context-prefix stage exists as designed**; the contextual mode (voyage-context-class / late
chunking) remains the fully designed alternate configuration a deployment may choose — the
choice is port config plus a re-embed migration, never new design work. **D94
amendment (2026-08-14):** the PostgreSQL reference profile pins Qwen output and
pgvector columns to **1,536 dimensions**. Pgvector float32 HNSW cannot index the
model's 4,096-dimensional default. Another deployment may provision one
supported fixed dimension, but changing it is an explicit semantic-channel
maintenance migration, not a runtime knob or a benchmark gate.

**Context.** F8 named extraction-side spend and the embedding model as the dominant unmade cost
decisions, and questions #3 called the model "the single hardest thing to change later". The
default was chosen for three properties over benchmark deltas: **strongly multilingual**
(100+ languages — the inflected-language deployment path, registries §5, makes English-only
embedders a trap), **open weights** (self-hosting is a real second adapter, and the model
cannot be discontinued out from under the corpus — the discontinuation risk is what makes
"hardest to change" dangerous), and **hosted-cheap at one of the most-used embedding slots on
OpenRouter** (ecosystem liquidity: multiple providers serve it). "Hardest to change" is
thereby mitigated, not avoided — the migration path (version-filtered re-embed + P1 batch
rebuild) exists by design and is exercised by drills.

**Consequences.** The `context_prefix` worker's conditional existence resolves to *exists*
(workers inventory row 6; the per-chunk prefix call stays in the E1 cost model per F8's
three-calls-per-chunk math). E1 spike 8 narrows from "which model" to "which stored dimension +
prefix quality", measured on the golden set. P1 index/parameter choices unblock (dimension now
bounded). Questions #3 closes; review finding F8 closes. The embedder port gains its two named
adapters (OpenRouter-hosted; self-hosted weights).

**Amendment (D80, 2026-08-03).** The product path remains **conventional** embedders with the
same default model and dimension knob. How location enters the embedding string is **no longer**
“per-chunk LLM context-prefix stage exists.” **D80** binds a **versioned deterministic
embedding-input policy** (conditional location headers, typed location facts, durable batch
embed). **Contextual embedders are a product non-goal** (interchangeability). See
`plan/designs/e1_embedding_input_policy.md` and D80.

## D64. Core predicates grow to 16 — `uses` and `reports_to` promoted from the watchlist

**Decision.** The D18 seed core gains two predicates, taking the core from 14 to **16**:
**`uses`** (Person | Organization → Product — adoption/consumption of a product/system/tool;
change-prone, ordinary supersession; deliberately distinct from `works_on`, which means
building/active engagement, not using) and **`reports_to`** (Person → Person — the
organizational reporting line; change-prone). Both move from the predicate watchlist
(registries §4) into the core table with these tight signatures; their formerly designated
pack homes (systems; work/HR) no longer apply to them. The watchlist keeps `owns`/
`acquired_by`, `lives_in`, and the guardrailed `enables`; the D5 `other:` promotion funnel
remains the default path for everything else — this is an owner promotion, not a change to
the funnel rule.

**Context.** The watchlist promotes on demonstrated `other:` volume, not intuition. These two
are promoted ahead of volume because every named deployment (registries §1) needs them
first-class from day one: "who uses which system/tool" is the backbone of the migration
deployment's as-is landscape and a bread-and-butter assistant/agency query ("person A uses
software X"), and `reports_to` is the org-chart backbone of people-centric retrieval. Both
carry exactly the properties that qualified the original fourteen: tight domain/range over
core types (the D18 gate bites), natural evidence aggregation (the same usage/reporting fact
recurs across sources), and clean supersession semantics (tool adoption and reporting lines
end and change — the bi-temporal model fits). Waiting for the funnel would have meant an
interim of `other:uses` / `other:reports_to` edges that bypass domain/range validation
(tier='other' is ungoverned until promotion) for facts already known to be wanted governed.

**Consequences.** Registries §4: the core table has 16 rows (`related_to` stays last as the
permissive parent); the watchlist shrinks to three entries. p2 §3's seed vocabulary updated;
extraction prompts pick both up by registry render (D15 — rows, not prompt engineering).
Core-tier obligations attach: D22 golden-set coverage for both, and the core stability
commitment (a future split pays the D15-flagged split cost). Signature notes: systems-pack
subtypes (`System`/`Module ⊂ Product`) inherit into `uses`'s range via D15 inheritance;
`reports_to` stays strictly person-to-person (a role-based reporting line is modeled through
the person holding the role).

---

> **D65 provenance.** D65 binds the media-handling analysis (July 2026) — produced as two
> parallel independent analyses (internal + Codex gpt-5.6-sol) with a reconciling SYNTHESIS:
> `plan/analysis/media_handling/`. Both divergences were resolved in Codex's favor
> (media search designed-in, not a boundary; claim-grain derivation disclosure). Binding
> design: `plan/designs/media_design.md`. Numbers and tool picks are starting points to be
> measured (CLAUDE.md).

## D65. Media is an E0 input modality — bound routes, typed source locators, derivation disclosure, and direct media search

> **Partially superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Binding (8)'s stubs/previews-only
> and no-original-copy rule, and (1)'s raw-mount-only original access are replaced
> by actual P3 folders containing a copied original and reader derivatives.
> `media/` still means derived assets; canonical Markdown, immutable source and
> representation identity, locators, disclosure and unmounted source access remain.

**Refined by D133.** The locator union gains `sheet_range`, `table_region`,
`json_pointer` and `line_range`; `evidence_mode` gains `computed`. The media
routes, contract shape and every other D65 binding remain.

**Decision.** Standalone images, audio, and video enter the system as **E0 inputs, never a new
plane or parallel pipeline**: a media file is a source whose testimony reaches the system
through a lossy, versioned transcription, with the original always one explicit pointer away.
Eight bindings. (1) **Canonical text lives in `document.md`** — all text eligible for
extraction, search, and grounding; a transcript existing only in a sidecar (`.vtt`/JSON) is
*interchange*, never canonical, and does not exist as testimony (fixes the
`e0_files_design.md` §2 transcript-placement ambiguity); `media/` holds only regenerable
derived assets (keyframes, crops, thumbnails, interchange transcripts), whole-file originals
stay on the raw mount (D51 unchanged). (2) The **D38 router gains three media routes**, each a
versioned converter: audio → **diarized ASR** (one block per speaker turn; speakers resolved
to entities only on positive evidence, else kept as stable anonymous labels — wrong
attribution corrupts stance memory (D59), missing attribution merely loses claims); video →
ASR + **adaptive keyframes** + optional VLM shot notes; standalone picture → **VLM
description** + OCR of visible text, behind a document-vs-picture discriminator (MIME cannot
tell a scanned page from a photo). Each route emits **sectioned Markdown** whose sections
carry their derivation kind structurally. (3) The **converter contract generalizes** (refines
D38/D57 again): `convert(bytes, mime, hints) → { document.md, source_map, derived_assets[],
manifest }` — the page map becomes a **source map** (character intervals → locators), and the
manifest is the route's complete self-account (component graph, execution context per D61,
output hashes, coverage policy + result, gaps/warnings, range→derivation labels). (4)
**Typed `SourceLocator` union** (`page | source_range | image_region | time | video_region` —
normative schema: `media_design.md` §4), pinned via its carrier to the document **version and
representation** (never a lineage or P3 path), precision-honest on every variant (never
fabricated by interpolation), integer milliseconds half-open on a declared timeline (never
frame numbers); grounding becomes **two hops**
(claim → `source_span`, exact — D32 unchanged; span → source map → raw locator, converter
precision) and D32's sampled audits become **modality-aware** (the auditor listens to the
interval / looks at the region — auditing only the derived Markdown would grade the converter
against its own output); deep links on every surface (P3 stubs, frontmatter, envelope
provenance handles, a locator-aware serving operation for unmounted parity — mounted, the
structured locator + local seek; the `#t=` fragment is display rendering, not a path). (5)
**Derivation disclosure**: converters label mode-homogeneous ranges with `derivation_kind` +
**`evidence_mode`** (`source_expression | model_observation | model_interpretation`; labeling
is total across all routes); claims **inherit both through their `source_span` →
labeled-range intersection** (a span crossing modes takes the most-mediated one) —
deterministic, cached on the claim's occurrence record (`chunk_claims`), no per-claim
judgment anywhere; the retrieval envelope surfaces them **per evidence item**; the mode is
disclosure, never a verdict (Selection's verifiability rules still govern keeps), and
distinct-lineage counts stay the only confidence input — correlation-aware adjustment is a
documented alternative, not in the system. (6) **Representations become identified immutable
objects**: a conversion run's output is a `representation_id`-keyed object
(`document_representations`), representation-addressed artifact paths
(`<doc_id>/<content_hash>/<representation_id>/…`), a `current_representation_id` pointer
swapped only on downstream completion — a re-conversion never overwrites the coordinate
system old claims resolve against; the **extraction basis** is `(representation_id,
blockizer_version, structurer_version, extractor_version)` (precision-fixes D54/D56): an
ASR/VLM upgrade is a processing-driven re-derivation (currency swap, counts unmoved,
`support_withdrawn` on non-rederivation — never retraction). (7) **P1 gains the
`media_segments` semantic target** — a logical target over per-modality PostgreSQL P1
tables/indexes (one row per image / keyframe / bounded audio segment; modality + embedding
family/version/dimension + representation + immutable locator per row; RRF-fused, zero LLM on
the query path, rebuildable); embedders are port configuration (D63), capability is
advertised **per query→target modality pair**, and any unconfigured pair answers as D49's
typed `boundary`. (8) **P3 shows media stubs + previews only** — stub frontmatter carries
`raw_uri` + duration + preview links; never whole raw media in the tree, never per-keyframe
pseudo-documents; raw stays off-path but fully reachable, mounted and unmounted (D51).

**Context.** The driving requirement: *the memory ingests the derived information; the
consuming agent keeps access to the raw files whenever it decides it needs them.* Both
analyses found the conceptual model already right (built in the D51 round) and the machinery
below it missing: no media routes at all in the router table; block provenance built for paper
(`{page?, bbox?}` — a claim from minute 14 of a recording could only point at the whole
file); model-mediated testimony auditable and correctable but invisible at read time; the
basis definition not naming the converter whose upgrade is the *common* media event. Direct
media search is designed in rather than deferred because **access is not discovery**: an agent
can open any file it has found, but it cannot decide to open a file it never retrieved, and
derivations are selective — the VLM never mentioned the small red connector, the transcript
says nothing about the alarm sound; under CLAUDE.md Rule 2 the earlier "documented boundary
with an admission condition" framing was deferral dressed as a boundary, and the mechanism is
cheap by design (one more P1 target riding existing projection machinery).

**Consequences.** Design home: `plan/designs/media_design.md` (routes, locators, disclosure,
lifecycle, search, mounts, spikes). Cross-edits: `e0_files_design.md` §2–§3 (canonical-text
rule; generalized contract; routes), `e1_chunks_design.md` §2 (locator union replaces
`{page?, bbox?}`), `evidence_lifecycle_design.md` §1/§3 (basis), `e2_e3` §3.3
(modality-aware audits), `retrieval_design.md` §3/§5/§8 (media_segments target; envelope
locators + disclosure; skill teaches the three kinds of time — media-timeline `start_ms` ≠
world validity D41 ≠ transaction time). Scenarios: S59 strengthened (deep link to the exact
interval, mounted and unmounted); S62 (media-segment discovery), S63 (image-region grounding)
added. Counting is already safe: a caption and a transcript of one video are two views of
**one** lineage (D54); the envelope keeps derivation-family provenance visible (ten images
captioned by one VLM family share one systematic perception error — composes with D42).
Refines D38/D57 (contract, routes), D51 (completed with locator deep links), D32 (two-hop +
modality-aware audits), D54/D56 (representation objects + basis + occurrence provenance),
D49 (envelope + boundary); D8/D9/D63 unchanged.

**Refined by D115 (agent-visible source access).** Two of the eight bindings are amended, and
one contract is added. Binding (4)'s "locator-aware serving operation for unmounted parity"
gains a sibling: `hydrate depth=bytes` continues to serve bytes, and `source_open` serves the
same material as perceptual content, which nothing in D65 had required. Binding (2)'s
document-vs-picture discriminator is removed: every supported image runs dedicated OCR
and an independent vision-LLM description call, with no classifier or conditional budgets.
Scoped readiness (`source_stored`/`agent_view_ready`/`text_retrieval_ready`/
`visual_search_ready`) is a *new* contract, not a replacement: D65 bound no readiness flag at
all.

## D66. The public documentation site — the WriteIt docs module in-repo, with a same-PR truthfulness contract

**Deployment trigger updated.** The current workflow builds every `main`
push and publishes only the current `main` revision. See
[docs site hosting](plan/designs/docs_site_design.md#2-location-and-hosting)
for the queue and PR build rules.

**Decision.** The project ships a **public documentation site** for humans (developers
evaluating, installing, operating the system) as a delivery artifact beside D62's three: a
self-contained static Next.js + MDX app at **`website/`** in this repository, exported to
plain HTML and served by **GitHub Pages at `docs.remember.dev`** (verified custom domain plus
a DNS-only CNAME in the `remember.dev` zone; deploy via
`.github/workflows/docs-deploy.yml` on pushes to main touching
`website/**`; PRs build as a check). The stack **replicates the proven WriteIt docs module**
(loopy-loop's documentation site, itself lifted from orchestra's — the pattern of Next.js's
own docs), inheriting its argued decisions and its adversarial-review fixes wholesale:
`@next/mdx` page-as-route authoring, Tailwind v4 + typography themed to the WriteIt palette
with an open font, `remark-gfm`/`rehype-slug`/`rehype-pretty-code`, **Pagefind + `cmdk`** ⌘K
search over the built HTML (self-hostable, no search service), a hand-maintained navigation
array, `output: 'export'`. Two standing rules keep it truthful through implementation:
(1) **same-PR docs** — any PR changing user-facing behavior (CLI, API/MCP, configuration,
mounts, connectors, deployment, the consumption skill) updates the affected `page.mdx` in
that PR, bound in `CLAUDE.md` and in the roadmap's WP execution rules; (2) **docs describe
what ships** — pages document behavior on `main`, never aspirations; the full-scope intent
stays in `plan/`; unshipped subsystems appear only on `/docs/project-status`; pages are
created when their subject ships (target IA in `website/README.md`), and empty placeholder
stubs are prohibited. Seeded now: Introduction, Concepts, Architecture, Project Status —
the material already true before features ship.

**Context.** The coding agents are about to build the system phase by phase; if docs are an
afterthought they will drift from day one — so the contract is installed *before* phase 1,
at the two places implementing agents already read (CLAUDE.md, roadmap §6). Replicating the
sibling module instead of redesigning: the decisions were already argued and reviewed for
loopy-loop (framework choice vs Fumadocs, GitHub Pages vs Firebase/Vercel, Pagefind vs
hosted search, palette/font substitution, accessibility fixes), and org-wide consistency of
the docs stack is itself worth more than any local optimization. The docs/skill split
mirrors the system's own epistemology: the *site* serves humans, the D51 *consumption skill*
serves agents against a running deployment — they must agree but never merge; and
plan-vs-docs is claims-vs-facts honesty applied to the project itself (the design states
intent; the docs state what is currently true of the artifact).

**Consequences.** Design home: `plan/designs/docs_site_design.md`; authoring conventions +
target IA: `website/README.md`; CLAUDE.md gains the docs section; roadmap §6 gains the
same-PR rule; eval check `delivery_docs_site` guards the contract. One-time ops step
recorded (Pages source + custom domain + DNS) — until bound, the site serves under
`writeitai.github.io/rememberstack/` where root-relative assets do not resolve.
Non-goals: versioned docs, docs SaaS/external search, server-rendered features;
API-reference pages render from the assured-operation registry when retrieval ships (D50) rather than
being hand-maintained.

> **Reconciled 2026-07-30 with the managed-cloud D14/D22 domain allocation.**
> The 2026-07-23 claim that this GitHub Pages site would own the apex is
> superseded. RememberStack keeps one product identity across two scoped
> surfaces: `remember.dev` is the product and managed-cloud home, while
> `docs.remember.dev` is the canonical repository-owned OSS documentation
> home. The subdomain is served directly by this repository's GitHub Pages
> deployment; the cloud project is not an authority or proxy for OSS
> documentation. Analysis:
> `plan/analysis/docs_domain_ownership_reconciliation.md`. Design home:
> `plan/designs/docs_site_design.md` §2.

---

## D67. Queue routing and retry state have one normalized home in Postgres

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** Keys and indexes spelled below with a
> leading `deployment_id` no longer carry it; the rest of this entry is unchanged.

> **Refined by [D145](#d145-a-claim-is-a-renewable-lease-a-reaper-takes-back-the-claims-of-dead-workers).**
> A `running` claim carries a renewable lease (`lease_until`); renewal, complete and fail are
> conditional on the claimed attempt, and a reaper returns expired claims to `pending` or the
> DLQ. Everything below stays binding.

**Decision.** `processing_state` is the authoritative work ledger and also owns the fields that
govern delivery: `lane`, `not_before`, `defer_reason`, `attempts`, and `max_attempts`. A plane-E
row has `lane='steady'` or `lane='backfill'`; a K- or P-plane job has `lane IS NULL` because those
trigger models do not use lanes. The logical queue route is therefore
`(deployment_id, stage, lane)`, with `NULL` meaning the one unlaned route for that deployment and
stage. No physical queue name is persisted. Lane is routing and cost-attribution state, not part of
the D12 idempotency key: discovering the same `(deployment, target, stage, component_version)` in
both lanes cannot create two units of work. First insertion establishes the route; a duplicate
steady enqueue may promote a pending/failed backfill row so live work keeps its freshness
guarantee, while a backfill enqueue can never demote steady work. An explicit operator replay may
also reroute a dead letter. Historical cost rows keep the lane on which each billed call ran.

Promotion changes only backfill-specific waiting. A `budget`-parked row becomes steady/pending,
clears that defer reason, sets `not_before=now()`, and immediately faces the steady budget check;
if the steady budget is also exhausted it parks against that window. A caller-requested
`scheduled` wait and a failed row's `retry_backoff` are preserved exactly, including
`not_before`, attempts, and error, so promotion cannot bypass an intended schedule or a failure
backoff. The promoted row is then announced on its new route.

`not_before` is the one canonical name for the earliest instant at which work may be claimed;
`run_after` is retired as a synonym. `defer_reason` makes the reason queryable:
`scheduled` is caller-requested future delivery, `retry_backoff` is a failed application attempt
waiting for its backoff, and `budget` is healthy work parked until its budget window rolls.
Immediate work has no defer reason. Budget parking sets `status='pending'`, moves `not_before`,
and changes neither `attempts` nor `last_error`; it can never cause dead-lettering.

`attempts` counts application handler executions that actually began, not Cloud Tasks delivery
attempts or self-host wake-ups. `max_attempts` is the total execution limit; its starting value is
three, preserving D12's initial attempt plus at most two retries. A retryable handler failure with
attempts remaining sets `status='failed'`, records the full failure through the worker boundary,
and schedules `not_before` with `defer_reason='retry_backoff'`. A failure at the limit, or a
classified non-retryable failure, sets `status='dead_letter'`. The DLQ remains exactly those
Postgres rows; there is no adapter-owned DLQ.

Attempts are monotonic across manual replay so cost-ledger deduplication remains stable. Replaying
a dead letter sets it back to `pending` and raises `max_attempts` above the current `attempts` by
the operator-approved allowance; it does not reset `attempts` to zero.

Every `cost_ledger` row names its owning `processing_id`, the handler `attempt`, a
`provider_call_id`, and a deterministic `call_key` that identifies one logical call attribution
within that attempt (for example D31's `selection` and `decontextualize` calls). The
processing/attempt/call-key tuple is unique, so an acknowledged-late retry cannot double-bill while
one handler attempt may still make multiple calls. A batched provider call shares one
`provider_call_id` across the participating processing rows and allocates tokens/cost pro rata as
D31 requires; those slices must sum to the provider total and may not cross lanes. Nullable
diagnostic target fields are not part of deduplication. `cost_ledger.lane` records the
authoritative lane copied from the claimed `processing_state` row when the call begins. Budget
enforcement sums by
`(deployment_id, stage, lane, occurred_at-window)`; unlaned K/P costs use `lane IS NULL` rather
than inventing a third operational lane. A matching btree begins with
`(deployment_id, stage, lane, occurred_at)`. The self-host runnable index begins with
`(deployment_id, stage, lane, not_before)` over pending/failed rows, so workers can claim due work
with `FOR UPDATE SKIP LOCKED` without inspecting `payload`.

The task-queue port and its adapters are **delivery-only**. They may announce a delivery envelope
for an already committed `processing_id` plus a snapshot of route and `not_before`, but never
insert the work row. The receiving worker must re-read and atomically claim Postgres. A stale
duplicate, an early delivery, a mismatched route snapshot, or a Cloud Tasks attempt header cannot
override the row or increment `attempts`. Self-host initial enqueue has no state/announcement
crash window because a Postgres `AFTER INSERT` trigger emits the `NOTIFY` transactionally; the
self-host adapter's explicit `announce` operation emits only a wake-up for an existing row
(retry, replay, janitor). Cloud Tasks creation remains post-commit and is repaired by the shared
janitor. Correctness-critical route, schedule, retry, budget, and DLQ state is never hidden in
`payload`.

**Context.** D61/D62 made adapters delivery-only, packaging required queue/lane plus scheduled
delivery, and orchestration required per-lane budgets with no-retry parking. The schema had none
of the normalized lane/due-time fields or indexes, leaving an implementer to put them in opaque
JSON, trust delivery-provider metadata, or fork semantics between self-host and GCP. This decision
makes the same state machine implementable by both shells and keeps D16 deployment isolation,
D12 idempotency, and D60's correctness-in-the-library boundary intact.

**Consequences.** `plan/designs/packaging_distribution_design.md` §3 uses `not_before` and an
announce-existing-row contract; `plan/designs/orchestration_design.md` §§2–4 and §6 use the same
state transitions; `plan/designs/postgres_schema_design.md` §§1–2 specify the enums, columns,
constraints, claim query, and indexes, and §16 maps this decision to both tables. D12 is refined
only in retry vocabulary (`attempts` is total handler starts; default three means two retries),
and D61/D62 are refined only by making delivery snapshots explicitly non-authoritative. No queue
Protocol, migration, adapter, or runtime implementation is created by this decision.

---

**Refined (2026-07-18) — batched-call attribution simplified.** A batched provider call is
billed as **one** `cost_ledger` row on the claiming processing row; `provider_call_id` and
pro-rata slicing are removed. A batch window is a section's contiguous chunks (D58), so it can
never cross a document or a lane — lane budgets and document-level accounting stay exact
without splitting, and nothing downstream consumed per-chunk cost. The
`(processing_id, attempt, call_key)` uniqueness and multi-call attempts are unchanged;
per-chunk cost splitting returns only via a measured need.

## D68. Each deployment has its own Postgres instance or schema

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** One database still holds exactly one
> deployment, but `deployment_id` now stays only on `deployments`, which holds
> at most one row. Every other table, key, foreign key, index and `memory_v1`
> view drops it; the "constant column as defense in depth" and composite-key
> clauses below are superseded. The schema-per-deployment alternative is
> superseded too: the query-space schemas and roles have fixed or
> per-database names, so a deployment is exactly one database. The
> single-column blocking indexes and the rejection of a shared
> multi-deployment database remain binding.

**Decision.** The physical tenancy realization is **schema-/database-per-deployment**. Each
deployed memory system operates in its own Postgres instance or isolated schema; one operational
database does not route rows for several deployments. The `deployment_id` column remains on every
deployment-scoped table and is constant within that database/schema. It is a stable identity and a
structural defense-in-depth key for composite uniqueness and foreign keys, not a cross-deployment
routing key.

**Context.** This makes the physical contract explicit and reconciles sources that already agree
on it. `registries_design.md` §1 says separate deployments have separate Postgres
instances/schemas, registries, and graphs. D16 says scope sharing occurs only within one deployment
and that separate deployments are fully independent instances. D50 makes a deployment one trust
domain and requires a separate deployment for a different trust boundary. The Postgres projection
contract (§10.A) already states that one graph snapshot is one deployment because Postgres is
separate per deployment, and the resolved tenancy entry in `questions.md` records the same answer.

The rejected alternative was one shared operational database with `deployment_id` as the leading
column in every blocking GIN index. Composite foreign keys can prevent accidental cross-deployment
references in that topology, but it conflicts with the independent-instance trust boundary and
adds a constant leading key to blocking indexes under the selected topology. Multi-deployment fleet
management belongs to the D60 cloud control plane; it is not a second tenancy model inside the
single-deployment library.

**Consequences.** `postgres_schema_design.md` §0 carries this as the sole operational contract.
The `deployments` table identifies the deployment served by its database/schema; after structural
Alembic head exists, D69's library-owned `bootstrap_deployment(...)` creates or verifies that one
row from typed profile inputs before it creates any deployment-scoped core registry row. Composite
deployment-scoped keys remain as defense in depth. The three blocking GIN indexes are
single-column (`ix_entities_name_trgm`, `ix_aliases_lemma_trgm`,
`ix_aliases_lemma_dm`), and `btree_gin` is not a required extension; `btree_gist` remains required
for the relations exclusion constraint. D23 records the exact index expressions and the reconciled
partition estate.

---

## D69. Unbounded graph-edge retention and post-head deployment bootstrap

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** The core registry keys below are
> `(type)` and `(predicate)`; the signature registry they mention was already
> dropped by D96. `deployment_id` remains the bootstrap idempotency key on the
> one `deployments` row only.

> **D98 amendment (2026-08-27).** The no-age-cut retention semantics survive
> in `memory_v1.memory_history` and the eligible live/history edge views.
> The six snapshot-export `v_graph_*` views, Ladybug COPY, P2
> snapshots/generations, and their rebuild/spike procedure below are superseded
> by the live PostgreSQL graph contract. The separately named
> `v_graph_survivor` merge helper remains identity infrastructure only.

**Decision.** This refinement closes three executable-contract gaps found while preparing the
WP-0.2 migration (`postgres_schema_design.md` former §10.A retention predicate and former §3 seed
ownership; `registries_design.md` former §4 `Document⊂CreativeWork` shorthand):

1. **The P2 relation projection is unbounded by age by default.** `v_graph_relates` emits every
   relation, whether live or invalidated, when both recursively survivor-redirected endpoints exist
   as emitted active entity nodes. Endpoint joins are the retention boundary. There is no
   invalidation-age `WHERE` clause, retention literal, setting, Alembic argument, or hidden input.
   A finite hot-snapshot horizon may replace this default only through a measured P2 design
   revision; the P2 spike measures whether one is needed rather than supplying a Phase-0 value.
2. **Alembic owns schema shape, not deployment data.** `upgrade head` creates structural objects
   only. The library operation
   `bootstrap_deployment(DeploymentBootstrapInput) -> DeploymentBootstrapResult` runs after head in
   one database transaction. It validates typed profile inputs; creates or verifies the single D68
   `deployments` row; creates or verifies the eight core entity-type roots; creates or verifies the
   sixteen core predicates; creates or verifies every concrete predicate signature; then commits.
   Any failure rolls back the whole operation. Its typed input/result and implementation belong to
   WP-0.3's library-owned tenancy/pipeline substrate, not to Alembic or a cloud control plane.
3. **The exact core is registry data, not shorthand.** `registries_design.md` §4 is the normative
   inline manifest. It fixes every required and behavior-bearing entity-type/predicate field and all
   116 concrete signatures. All eight entity types are roots. In particular,
   `Document.parent_type = NULL` and
   `Document.schema_org_ref = 'https://schema.org/CreativeWork'`; `CreativeWork` is the external
   schema.org anchor, not a ninth registry row. Extension-pack definitions and per-deployment pack
   activation remain separate from this universal core.

**Bootstrap identity, idempotency, and conflicts.** The idempotency key is the D68
`deployment_id`. Profile input maps directly to the documented deployment columns; database
defaults own status and timestamps. Each registry key is compared against the complete normative
manifest value: `(deployment_id, type)`, `(deployment_id, predicate)`, and
`(deployment_id, predicate, subject_type, object_type)`. The sole mutable-field rule is explicit:
`predicates.usage_count` is inserted as zero, but a retry verifies it is non-negative and preserves
its runtime-maintained value. A retry with the same complete definition succeeds without duplicates
or mutation. A conflicting deployment identity/profile value, core-row definition, extra/missing
core key, or signature set raises a typed bootstrap conflict and leaves no partial writes.

**Context.** The former view contained executable SQL
`interval '<retention>'`, but no binding source supplied a value. The former seed sentence assigned
deployment-scoped rows to a migration even though a fresh structural migration has none of D68's
truthful deployment UUID/slug/name/bucket inputs. The core list also used the same `⊂` glyph for
Document's external schema.org anchor and for extension rows' real intra-registry parent FKs. Two
independent PostgreSQL 16.14 reproductions confirmed the interval, NOT NULL, and FK failures. The
eight-root Document representation was separately proven executable.

**Rejected alternatives.** A magic or sentinel deployment, empty/placeholder buckets, nullable or
global core rows, a global seed template, a seed trigger, deployment data in migration history,
Alembic `-x` or environment side channels, and a newly invented Phase-0 retention setting/default
are rejected. They weaken D23/D68 constraints, hide correctness inputs, make migrations vary by
deployment data, or merely move the unresolved choice. A finite retention horizon remains a named
measured design alternative, not an unimplemented promise.

**Consequences.** D44/D49, schema §§0/2/3/10.A/16/17, registries §§1/4, P2 §8, retrieval §3,
questions 20a(e), and the Phase-0 WP-0.2/WP-0.3 boundary carry this contract. WP-0.2 remains
responsible for the complete structural migration and its PostgreSQL lifecycle proof. WP-0.3 owns
the typed bootstrap runtime and its transaction/idempotency/conflict tests. D15/D18/D23/D60/D64/D68,
the extension-pack model, indexes, and partition estate are otherwise unchanged.
This is a design/plan reconciliation only: it changes no shipped user-visible behavior or
configuration, so D66 requires no website or `/docs/project-status` edit and no aspirational public
documentation is added.

**Refined (2026-07-18) — the signature manifest is derived, not hand-listed.** The compact
domain/range unions plus the deterministic expansion rule (product of unions, subject-major;
same-kind diagonal for `part_of`; `any` = all eight roots in display order) are the normative
form of the 116-signature manifest, in both `registries_design.md` §4 and the packaged
`core_manifest`. The 116 concrete rows are always derived by that rule and count-asserted at
bootstrap and at import — the same 116 rows, one representation, no hand-maintained expansion
to drift from its source. Point 3's "normative inline manifest" is refined accordingly; nothing
else in D69 changes.

---

## D70. Per-stage model defaults are port configuration; the extraction default is `gpt-5.6-luna`

> **Defaults amendment (2026-11-25, owner).** Every chat seat now defaults to
> `openai/gpt-6-luna`: structure fallback, skeleton check, section role and
> section summary (formerly flash-class, D79), claim extraction, relation
> normalisation, entity resolution and the prompt fact engine. The
> `gpt-5.6-luna` default and the cross-family checker-seat default below are
> superseded; per-stage configuration stays binding.

> **D98 amendment (2026-08-27).** Per-stage model configuration remains
> binding. Any model seat or generation work attributed below specifically to
> Ladybug/P2/community building is removed; live graph reads add no LLM stage.

**Decision.** Per-stage LLM choices are per-deployment **model-provider port configuration**
(D61), never architecture — every stage's calls resolve through
`pipeline_component_versions` (model + prompt hash), so changing a model is a version bump
with version-scoped reprocessing (D7/D12), not a redesign. The **shipped extraction default
(E2 Claimify, both calls) is `gpt-5.6-luna`** (OpenRouter `openai/gpt-5.6-luna`; $1/$6 per 1M
at decision time — re-verify at contract time): the cheap end of the current smart tier,
strongly multilingual (the registries §5 inflected-language path), native structured output
for registry-constrained extraction, and prompt-cache pricing that lands exactly on E2's
shared per-document bundle. The same default serves the adjudication cascades' **small
rung**; the **frontier rung** defaults to `gpt-5.6-sol`. Checker seats stay cross-family per
D53 (grounding and eval judges default to a non-OpenAI family). K producer seats stay as
fixed by requirements (Codex/OpenCode) and are not this decision's subject.

**Context.** Phase 1's entry gate #4 needed the extractor pick. "Cheap yet smart, and
interchangeable — not set in stone" is the owner's requirement; the port + versioning
machinery is what makes interchangeable true, and the golden set (D22) measures the default
before any number locks.

**Consequences.** Phase 1's entry gates are both closed (#3 → D63, #4 → this decision for the
extractor seat; the phase-2/6 seats inherit the same principle and are gated by their own
phases' measurements). Gate register and questions #4 updated; a deployment overrides any
seat in its profile.

## D71. The structure route is a port-configured LLM seat; no PageIndex service dependency

**Decision.** The full D39 structure route runs entirely inside the library. The structurer
is an ordinary model-provider port seat (D61/D70): a prompt over `document.md` asking for the
PageIndex-style section tree (titles, roles, char spans, one-line summaries, nesting) plus
the placement hint, with the deterministic snap (e1 §3) normalizing whatever comes back onto
the block grid. **"PageIndex" names the output shape, not a dependency** — neither the hosted
PageIndex API nor a vendored self-hosted deployment of the tool is part of the system. The
seat defaults to the extraction tier (`openai/gpt-5.6-luna`) and is overridden per deployment
like every other seat (`REMEMBERSTACK_STRUCTURER_*`).

**Context.** Gate #7 asked "hosted API or self-hosted?" — a cost/privacy/rebuild trade.
Examined against the machinery that had accumulated since the question was posed, both
options buy nothing: the snap already makes any LLM's proposal safe (a malformed tree
degrades to a coarser partition, never a failure), so the *only* thing the external tool
would contribute is the proposal itself — which any configured frontier/smart-tier model
produces from the same prompt. The hosted API would move document content outside the
deployment's configured providers (privacy regression, and a D60 boundary erosion); the
self-hosted deployment would add an operational dependency the deployment must run, version,
and secure, for no correctness gain.

**Consequences.** Gate #7 is closed. Privacy: documents reach only the deployment's own
model provider. Cost: the seat rides the same execution-class ladder as every stage (D52),
and short documents skip the call entirely (the synthetic root serves them). Rebuild: every
section row and `pageindex.json` sidecar carries `structurer_version`, so reprocessing is
version-scoped like any component bump (D7/D12). Degradation is total: no provider, a short
document, or a failed call all land the synthetic root — a document never fails structuring.

## D72. Community detection runs natively — Louvain ships on the deployed engine (refines D11)

**Status:** superseded by D98. Retained as the historical WP-4.4 result; the
runtime no longer computes, stores, or exposes communities or centrality.

**Decision.** Community detection runs **inside the graph engine** on the freshly built
snapshot: `LOUVAIN` over a projected graph, alongside `PAGE_RANK`, `K_CORE_DECOMPOSITION`,
and `WEAKLY_CONNECTED_COMPONENTS`. Assignments and centralities are still written back to
**Postgres** (D6: the graph stays a projection, and analytics are never reprojected into the
node tables). D11's external igraph/graspologic pass is **removed as machinery**, not
deferred — a simpler mechanism makes it unnecessary at any scale — and remains documented
here as the fallback shape if a future engine build drops the algorithm.

**Context.** D11 rested on a source-tree survey of the pre-fork engine
(`plan/analysis/ladybug_capabilities.md` §3: "No Louvain/Leiden"). Verified live against the
deployed build (`ladybug` 0.18.2) during WP-4.4 scoping: `LOUVAIN` is registered and is real
community detection, not a relabeled connected-components pass — on two 4-cliques joined by a
single bridge, WCC reports one component while Louvain correctly returns the two cliques
(asserted as a canary in the spike battery, so a future build that drops it fails loudly).
The `leiden | louvain` schema enum already anticipated both.

**Consequences.** No external analytics dependency, no second export consumer, and no
cross-process handoff for the community pass: the rebuild worker computes assignments on the
graph it just loaded and persists them **only once that snapshot publishes** — a snapshot that
fails validation or upload leaves no derived rows behind. The writeback lands in `communities`
(one row per detected community, membership carried by `entity_graph_metrics.community_id` —
there is no separate members table) and `entity_graph_metrics` (pagerank, degree, k-core,
community, component), and both are GC'd when their snapshot is superseded: they are
per-snapshot derived state, not history. Analytics measure CURRENT connectivity — the
projection retains invalidated and expired edges for transaction-time as-of (D69), and a
filtered projected graph keeps those withdrawn facts from inflating centrality or fusing
communities. The detector generation registers as a `community_detector`
`pipeline_component_versions` row (D12), so an algorithm or label-model change is traceable to
the assignments it produced. Community *labels* (the K1 navigation aid) remain a
batched micro-LLM call over each community's top members by PageRank, versioned under the
`community_detector` component (p2 §7). The general lesson is recorded with the engine
rulebooks: **vendored capability surveys go stale — verify on the deployed build**, which is
exactly what the WP-4.1 battery exists to do.

## D73. Core principles are authored K2 content; the shipped K3 belief tier is removed (refines D47)

> **D98 amendment (2026-08-27).** Authored K2 principles and the removal of K3
> remain binding. Community-derived K routing/topic pages and P2 community
> change inputs are removed; entity/source/root/manual scope inputs survive.

**Decision.** Plane K ships with **K1 general knowledge plus any number of K2 purpose
scopes**. It does not ship a K3 belief tier. Personal or organizational core principles — for
example, "prefer simple codebases" — are normative commitments, not conclusions an evidence
threshold can discover. They live as **authored pages in a K2 purpose scope**, cite the
experiences and decisions they rest on, and use D45/D46/WP-6.6 watches, review flags, and
dispatch when that ground changes. Compiled K2 pages may summarize recurring evidence and
suggest a candidate principle, but only an accountable author may promote, rewrite, or retire
the principle. No numeric stance score is inferred.

The system's current evidence-qualified facts remain in E3 and are served through the D48–D51
retrieval contract. Compiled K1/K2 pages may synthesize those facts, but are freshness-stamped
prose, not a separate belief authority. D47's **one compilation mechanism, N scopes** remains
binding; only its K3 default is withdrawn. The already-migrated `knowledge_layer = 'K3'` enum
label remains an inert compatibility value: built-in configuration and behavior never create
or special-case it, and removing an unused PostgreSQL enum value does not justify a destructive
schema rewrite.

**Context.** Gate #5 exposed a category error in the old K3 proposal. "The evidence currently
supports X" is an epistemic summary; "I want my projects to favor X" is a chosen stance. The
first is already represented by E3 facts and ordinary compiled summaries. The motivating
personal-memory use case needs the second: a tiny, cross-project operating doctrine whose
words remain under the user's control while the system keeps it connected to changing project
evidence. K2 already supplies the scope, shared model page, compiled support material, authored
ownership, citations, watches, and notification flow. Selectivity and distillation do not earn
a new tier.

**Consequences.** Question #5 and WP-6.7 close by removal rather than implementation; Phase 6
ends at WP-6.6. There is no belief-threshold spike, belief-only scheduling exception,
machine-promotion path, or calibrated confidence score to build. Supporting/contradicting
citation roles remain useful generic provenance, but no special tier mandates both roles on
every page. A future concrete use case that cannot be expressed as a K2 scope must earn a new
decision; K3 is not a reserved roadmap promise. D45/D46, authored review flags, single-committer
compilation, and configurable scope layout are unchanged. This changes terminology and project
status documentation, but adds no new public runtime feature or configuration surface under
D66.

## D74. Hard-forget is an append-first, fail-closed lineage purge with one portable manifest

> **Superseded by [D159](#d159-archive-and-forget-replace-delete-forget-hides-at-once-and-sweeps-until-clean) (2026-11-24).** The manifest port and store, global barrier and drain,
> acceptance cut, readiness replay, authored-page refusal and permanent ingest guard are removed.
> The S55 contract and the erasure scope survive in the archive and forget design. The text below
> is history.

> **P3 stage amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Under the same portable intent and
> fail-closed/drain barrier, erase only the document's deterministic-suffix folders
> and controlled serving copies, then regenerate indexes from scrubbed DB authority.
> Replay this after independent restores even for locally complete manifests.
> This replaces clean-snapshot publication plus old-prefix purge; manifests need
> no historic friendly paths. All non-P3 erasure/restore rules remain.

**Refined by D134** (document metadata, people and observed-name rows are deleted with their
lineage). An earlier D133 container rule here is withdrawn by D138: containers are not expanded.

> **D98 amendment.** The graph is removed from the external purge inventory.
> PostgreSQL authority/P1 scrubbing removes it from later live graph statements;
> only P3 has graph-adjacent snapshot prefixes, builders, caches, and pointers.

**Decision.** Hard-forget targets one document lineage and runs one straight, resumable path
across the existing lifecycle cascade, PostgreSQL authority/P1/live-graph scrubbing, object
deletion, clean P3 rebuild plus old-snapshot removal, and K history erasure. Before the request is accepted, a
content-free, versioned manifest is appended through a narrow `ForgetManifestPort`; that manifest
is the durable source of intent outside the ordinary restore set. PostgreSQL materializes it and
tracks the ordinary worker's progress. While a request is `preparing` or an accepted manifest is
incomplete, every serving surface for the deployment fails closed. Completion requires mechanical
store verification and the S55 contract; failures remain visible and never reopen admission.

The manifest carries only stable IDs, hashes, exact object/P3-snapshot targets, P1 row IDs, and K
artifact IDs needed to replay after any one store has already been scrubbed. A readiness step
enumerates manifests before traffic, rematerializes missing work, and re-honors the external purge
for **every** manifest even when PostgreSQL still says `complete`; an old database, index, snapshot,
object bucket, local serving cache, or K restore therefore cannot serve forgotten content.
Completed source-identity/content hashes remain irreversible ingest guards. Physical
backup schedules and expiry remain operator/cloud policy under D60, but a backup is not an active
serving store until manifest replay succeeds.

Authored K pages and compiled-page curation sidecars must be redacted by their accountable owner
(human or agent) before manifest append. The library reports the exact blocking paths and never
invents replacement authored prose. Once clean, the K adapter erases affected paths from all
reachable history and re-adds only their sanitized current files. Independently supported facts
survive; source-exclusive payloads and derived identities do not. The normative workflow, record
shape, adapter responsibilities, restore gate, and acceptance canary live in
`plan/designs/hard_forget_design.md`.

**Context.** Question #24 was the remaining gap between normal, audit-preserving deletion and the
S55 promise. Rebuilding derived surfaces only changes their current state: it does not erase
immutable P3 bytes, local serving copies, K history, or data restored from an older backup.
PostgreSQL backups may contain prior authority/P1/live-graph-visible state. A database-only
tombstone also cannot survive restoration of a database from before the request. Conversely,
putting backup topology, lifecycle schedules, or a hosted deletion controller in the OSS library
would cross D60 and violate the simplicity rule.

**Rejected alternatives.** Distributed rollback/transactions across the active stores; a second deletion
scheduler or control plane; provider-specific backup policy in the library; semantic similarity
erasure; treating hard-forget as normal soft deletion; silently rewriting authored prose; and
claiming projections purge "for free." Durable preparation followed by append-first acceptance,
idempotent stages, and a temporary serving/ordinary-work barrier (with the forget coordinator
explicitly authorized) are intentionally less available but much smaller and easier to prove.

**Consequences.** Gate #24 is resolved and WP-7.5 may implement the design. The OSS adds one
portable manifest port and exact purge hooks, not a hosted operations layer. D75/WP-7.7 require
the operator to carry the same separate manifest root before restored data becomes readable; the
library does not transport stores. S55 activates only when WP-7.5's deterministic active-store and
restore canary is green; design resolution alone does not pretend the runtime contract is shipped.

## D75. Portability is a state-and-ordering contract; operators move bytes (refines D60, D62, D74)

> **Amended by [D159](#d159-archive-and-forget-replace-delete-forget-hides-at-once-and-sweeps-until-clean) (2026-11-24).** There is no manifest root to transfer and no readiness
> replay; clauses about them below are history. After a restore the operator runs
> `remember ops forget-reapply` to re-run the sweep for every forget record.

**Decision.** The OSS library defines which deployment state is authoritative and the only safe
restore order; it does not implement `remember export` / `remember import`, a universal archive
format, or a
backup coordinator. Portable state is the PostgreSQL database, raw and artifact objects, the K Git
repository, and the separately durable D74 hard-forget manifest root. Operators transfer those
stores with their native tools while preserving the deployment id. P1 and P3 are derived state
and are rebuilt through their normal production paths after restore rather than copied as portable
state. The live graph is PostgreSQL schema metadata and authority views restored with the database.

The manifest root is transferred and verified first. Preserving the deployment id is an operator
precondition; changing deployment identity is outside this portability contract. After the other
authoritative stores are restored and ordinary schema migrations run, the existing hard-forget
readiness pass must
rematerialize and re-honor every manifest before any public or ordinary-work admission opens. Only
then do the ordinary P1/P3 builders and live-graph catalog/helper ensure run and the S55/control canaries gate traffic. Omission or loss
of the manifest root is an unsafe restore. An unavailable or unprovisioned root fails readiness;
a reachable empty replacement cannot disclose lost manifests, so transfer verification remains an
operator obligation. Snapshot consistency, credentials, provider-specific copy commands, progress,
retries, retention, and backup scheduling remain operator or `ultimate-memory-cloud`
responsibilities under D60.

**Context.** D62 correctly made rebuild-first portability part of the no-lock-in promise but
over-specified a pair of library CLI commands. Coordinating PostgreSQL, arbitrary object providers,
and Git behind one command would require an archive protocol, partial-failure and resume state,
credential handling, consistency policy, and provider-specific transport behavior. Mature native
tools already own those jobs. D74 supplies the only extra correctness mechanism the memory system
itself must own: portable forget intent that survives an older data restore.

**Rejected alternatives.** A library-managed multi-store archive; a backup scheduler or migration
control plane; exporting P1/P3 bytes; embedding provider credentials; and treating a
database-only dump as complete portable state. Each either duplicates operator tooling, crosses the
D60 boundary, or can resurrect forgotten content.

**Consequences.** WP-7.7 becomes a contract-and-drill work package, not a runtime feature. Its
acceptance adds a real PostgreSQL old-state restore/rematerialization proof and composes it with the
logical whole-store and real self-host independent-external-store canaries from WP-7.5. The
already-shipped WP-7.4/WP-7.5 contracts, as amended by D98, separately prove delegation to the production P3
builder and live-graph readiness; they are dependencies rather than a claimed composed restore test. The result proves
preserved control data, manifest-first replay, and forgotten-data non-resurrection without new
ports, schema, settings, services, or public CLI commands. Deployment-id preservation and
manifest-root transfer verification remain explicit operator preconditions.

## D76. RememberStack is the product; remember.dev is its canonical home

**Decision.** The public product mark is **RememberStack** and its canonical website is
`https://remember.dev`. Public attribution may read “RememberStack by WriteIt.ai.” The repository
is `writeitai/remember-stack`, the single PyPI distribution and Python import are `rememberstack`,
the container is `ghcr.io/writeitai/remember-stack`, and the deliberately shorter CLI executable is
`remember`. Product prose, help/version output, package metadata, and release artifacts identify
the product as RememberStack; `remember` is a command name, not a second product mark.

The pre-release working identifiers (`Ultimate Memory`, `ultimate-memory`, `ultimate_memory`,
`ugm`, and `UGM_*`) received one clean mechanical rename before the first public release. Runtime
configuration uses the `REMEMBERSTACK_*` prefix. Because no public artifact exists, the project
ships no compatibility package, import, CLI alias, or duplicate environment variables.

The repository and container paths use the readable slug `remember-stack`; the hyphen is URL
punctuation, not part of the product mark. Python keeps the conventional unhyphenated
distribution/import `rememberstack`.

**Context.** The 2026-07-13 decision to use `remember.dev` as both address and brand left the
generic word “remember” carrying the whole identity and exposed a close in-category neighbour,
Remembra. A compound product mark preserves the exceptional domain while making the source name
clearer. RememberStack accurately describes the layered OSS system and can cover both the library
and a hosted deployment without inventing a second architecture or brand.

Preliminary exact-name checks on 2026-07-22/23 found no in-category RememberStack product or
package, but did find Recallstack in the same agent-memory category and Remembra remains close.
Those checks are not legal clearance. The product/domain pairing is adopted for implementation;
focused attorney clearance against both neighbours remains a release gate rather than a claim
made by this engineering decision.

**Rejected alternatives.** `RememberKit` is already an active agent-memory package; `RecallStack`
is already an active product; plain `remember.dev` leaves the generic word doing all trademark
work; `RememberOS` overstates the product; and separate names for the OSS library and hosted
service add complexity before either has earned it. Using `rememberstack` as the executable was
also rejected: the verb-shaped `remember` command is clearer and no compatibility alias is needed.

**Consequences.** The release-gate rename in D62/WP-7.6 executed mechanically against these exact
targets. `remember.dev` is the canonical product and managed-cloud home;
`docs.remember.dev` is the canonical OSS documentation URL in website metadata
and deployment documentation. Alternate documentation hosts redirect to the
docs subdomain. This is a hostname split within one RememberStack identity, not
a second product brand; see D66 and
`plan/analysis/docs_domain_ownership_reconciliation.md`. The repository rename is complete.
Domain/DNS setup, PyPI Trusted Publisher, and public GHCR visibility are account-level release
steps. The former legal-clearance and CLA gates are resolved by D77.

## D77. Public release proceeds with an in-repository, self-hosting-bounded CLA

**Decision.** The owner accepts the documented naming risk around Recallstack and Remembra and
chooses to release RememberStack without making focused attorney clearance a blocking gate. This
is a risk acceptance, not a finding of trademark availability or legal clearance.

Before the first outside contribution, the repository enforces the RememberStack Contributor
License Agreement v1.0. Contributors retain their copyright. They grant WriteIt.ai s.r.o. the
copyright and patent rights needed to maintain, distribute, and relicense their contributions, but
the outbound grant is bounded: every future license must keep the corresponding source available
without a license fee and permit personal, research, nonprofit, and internal commercial
self-hosting without seat, instance, data-volume, or duration limits. A future license may restrict
offering RememberStack as a hosted or managed service to third parties. Apache-2.0 remains the
launch license, and versions already published under it stay Apache-2.0.

Acceptance is deliberately repository-native. Each human-authored pull request contains an exact
versioned assent checkbox, and a metadata-only `pull_request_target` workflow fails the `CLA`
status unless it is checked. The workflow never checks out or executes pull-request code.
Agreement revisions are versioned, require fresh assent, and do not retroactively enlarge an
earlier grant. Known dependency/automation bots are exempt because they cannot assent; maintainers
remain responsible for the provenance of bot-authored changes.

The repository also ships a narrow trademark policy. Copyright permissions remain broad:
truthful references, interoperability identifiers, unmodified redistribution, and clearly
distinguished "based on RememberStack" forks need no permission. The policy reserves product,
service, package, domain, logo, and endorsement uses that could imply an official source. It does
not claim that the marks are registered.

**Context.** D60's governance analysis rejected a plain DCO because it would not preserve the
option to adopt a source-available license if a competing hosted offering becomes material. An
unbounded CLA would solve that business problem by creating a larger contributor-trust problem.
The bounded grant makes the intended trade explicit. It is adapted from the Harmony Contributor
Agreement Template rather than invented from a blank page.

The owner chose not to add a hosted CLA service, OAuth application, or separate signatory
database. GitHub's authenticated identity, pull-request body, edit history, and required status
form the acceptance record. This is the smallest mechanism that enforces the project decision
inside the public repository. Legal review remains advisable, particularly before an actual
relicense, but is no longer a release gate.

**Consequences.** `CLA.md`, `TRADEMARKS.md`, `CONTRIBUTING.md`, the pull-request template, and the
`CLA` workflow ship together. The `CLA` status becomes a required `main` check with administrator
enforcement after the workflow lands. The PyPI pending publisher, matching protected GitHub
environment, and protected `v*` tag ruleset are already configured. The first GHCR push creates
the container package; making that package public is the only post-publish owner action. WP-7.6
may proceed to its first tagged artifact proof after CLA activation.

## D78. LoCoMo measures the ordinary OSS query system, not a claims-only shortcut

> **P3 attestation amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Runs using document-folder P3
> verify selected publication markers and mounted folder inventories,
> not a global build timestamp or snapshot marker. This is a benchmark protocol
> change; existing source-pinned results keep their original evidence unchanged.

> **Current protocol amendment, 2026-11-11.** Execution uses only
> `RS-LoCoMo-Full-v43` (`full-v43`): the Luna/Flex and Jev profile with native
> OCR/Luna image inputs, the restored historical semantic judge, and the
> best-supported-answer policy. Relevant replies with missing initiating
> context require an adjacent-chunk read even when another candidate seems
> plausible; attachment ownership and concrete subject matter are checked.
> Existing models, ingestion generations and eight-tool/nine-model-call budgets
> remain. This is a new evaluation identity, not a claim of improved accuracy.
> See the [current benchmark design](plan/designs/locomo_benchmark_design.md)
> and [branch audit](plan/analysis/locomo_unpublished_branch_audit_20261111.md).

> **Historical D106 amendment.** The D106 protocol was `RS-LoCoMo-Full-v21`. It retains
> v20's dataset, rendered documents, models, tools, budgets, prompts, and
> scoring and pins the D106 observation adjudicator generation.

> **Historical D105 amendment.** The D105 protocol was `RS-LoCoMo-Full-v20`. It retains
> v19's surface, dataset, ingestion, models, tools, and budgets while adding the
> D105 complete-direct-values answer instruction.
>
> **Historical D104 amendment.** `RS-LoCoMo-Full-v19` retained
> v18's surface, dataset, ingestion, models, tools, and budgets while adding the
> D104 evidence-grounded counterfactual answer instruction.
>
> **Historical D102 amendment.** `RS-LoCoMo-Full-v18` retained
> v17's surface, dataset, models, and budgets while rolling the D102
> document-local exact-T0 resolver/normalizer generations.
>
> **Historical D100 amendment.** `RS-LoCoMo-Full-v17` retained
> v16's 21-tool surface, dataset, models, and budgets while rolling the D100
> binary match-biased T4 resolver generation.
>
> **Historical D99 amendment.** `RS-LoCoMo-Full-v16` retained
> v15's 21-tool surface, dataset, models, and budgets while rolling the D99
> resolver/convergence generations. The answer loop mechanically enforces its
> existing instruction that identity metadata alone cannot justify `Unknown`:
> one bounded content-bearing read is required. Existing malformed-reader retry
> remains unchanged.
>
> **Historical D97 amendment.** `RS-LoCoMo-Full-v15` retained
> the D98 live-graph 21-tool surface but fingerprints the D97
> `fact_context@2` / `answer_context@2` neighborhood semantics. V14 and earlier
> protocol identities are historical.
>
> **D98 amendment.** `RS-LoCoMo-Full-v14` removed P2/Cypher from the answer
> surface, verified live PostgreSQL graph readiness and P3, and fingerprinted
> the 21-tool catalog. That graph cut remains binding; earlier protocol text is
> historical.

> **Refined by D85 and D87.** V10 and v11 remain historical protocol records.
> The D87 assured catalog requires the separately fingerprinted v12 contract in
> `plan/designs/locomo_benchmark_design.md`; removed operation names are not
> restored as compatibility tools.

> **Amended 2026-08-07 (v10 — measure the shipping clean-cutover surface):**
> the only executable protocol is **`RS-LoCoMo-Full-v10`**. It uses
> `openai/gpt-5.6-luna` for both answering and judging and exposes exactly the
> three operations shipping on `main`: `resolve_entity`, `question_context`,
> and `current_context`. The runner pins and verifies the authoritative
> `surface_manifest_hash` and compares the live recipe descriptors with the
> canonical three before ingestion and again before answering; those
> descriptors include hashes computed from the live registry chains. It also
> requires live lineage/current-version coordinates to equal durable run
> checkpoints before every upload and before answering, and requires a new
> version from every ingest. Both Luna seats pin
> reasoning effort to `none` and reject a different provider-resolved model.
> The obsolete v9
> executable profiles and
> their frozen 20-tool catalog are removed rather than retained as a
> compatibility layer. Historical artifacts keep their own identities; v9
> and v10 scores are not comparable. See
> [`locomo_current_surface_cutover.md`](plan/analysis/locomo_current_surface_cutover.md)
> and the companion design §2.

> **Amended 2026-07-24 (protocol v2 — stronger judge):** the judge is
> `openai/gpt-5.6-luna` and the protocol is **`RS-LoCoMo-Full-v2`**. The judge is
> one call per question against nine agent calls, so it is the cheapest component
> to strengthen, and its verdict is the primary metric. This is a design
> judgement, not a measured result: no leniency comparison between the two judge
> models has been run. The **answer agent stays on
> `gpt-4o-mini`**: it is under measurement, and keeping it at the commodity tier
> keeps baseline comparison honest. No v1 result is comparable to a v2 result.
> Everything else in D78 is unchanged. See
> [`plan/designs/locomo_benchmark_design.md` §2.1](plan/designs/locomo_benchmark_design.md).
>
> **Also amended 2026-07-25 (provenance and preflight):** the image carries the
> source revision it was built from, the readiness response reports it, and the
> answer stage refuses a deployment whose revision differs from the prepared run
> — an unstamped image is a hard stop, because a checkout proves nothing about
> what the containers run. Ingest additionally preflights the provider with one
> chat and one embedding call before uploading anything. Provider responses that
> ignore the declared JSON schema are reported with provider metadata rather than
> a bare decode failure (design §2.4); no in-adapter retry is claimed, and the
> rate of such failures is unmeasured. The revision stamp and the preflight both
> follow from real failures observed on 2026-07-25: a fresh host silently served the released
> `0.1.0` image against a development checkout, and a run configured with the
> `.env.example` placeholder key ingested every session and then failed each
> model-calling stage with HTTP 401. See §§2.2–2.3 of the companion design.
>
> **Also amended 2026-07-26 (v3 — strict-representable agent step):** the answer
> agent's tool arguments travel as a JSON-encoded string (`arguments_json`), and
> the protocol is **`RS-LoCoMo-Full-v3`**: Azure, enforcing strict structured
> output, rejects a free-form arguments object with HTTP 400, so v2's schema was
> invalid for compliant providers. The agent loop takes the first complete JSON
> object from the string and records any trailing text. No v2 score ever
> existed. See the companion design §2.4 and the v2→v3 note in §2.
>
> **Also amended 2026-07-27 (v4 — recipe ergonomics and answer-loop guards):**
> the protocol is **`RS-LoCoMo-Full-v4`**. Public recipe descriptors carry
> when-to-use guidance; `claims_hybrid_rrf` hydrates ranked claim text (keeping
> RRF scores) so the envelope is usable without a follow-up the descriptor never
> mentioned; the answer-agent prompt forbids identical tool+arguments retries,
> requires switching tools after a useless result, and requires a claims search
> before "Unknown". Prompt, tool-catalog hash, and descriptors all change, so
> the protocol version bumps. No v3 score is comparable. See the companion
> design §2 (v3→v4 note) and §7.
>
> **Also amended 2026-07-27/29 (v5, strong variant, and reader recovery):**
> `identity_as_of` discloses its recent-first bound and accepts a recoverable
> limit, which changed the catalog and created v5. The separately fingerprinted
> `RS-LoCoMo-Full-v5-strong` changes the answer agent to
> `openai/gpt-5.6-luna` with reasoning effort `none`. Final-answer structured
> reads may retry twice within the existing nine-call budget; the retry count is
> durable and charged. Weak and strong results are not comparable, and all
> pre-amendment measurements were smoke diagnostics. See companion design §2.
>
> **Also amended 2026-07-30 (v6 — explicit LoCoMo temporal ingestion):** the
> dataset supplies session wall times without a timezone. V6 treats them as UTC
> in this adapter only, records `source_timezone_basis=assumed_utc`, discloses
> the assumption in rendered text, and sends the aware value as
> `source_modified_at`. This repairs the boundary with E2, whose deterministic
> document header must carry an absolute date before relative-time arithmetic is
> allowed. The shared SDK and HTTP surface continue to reject naive or non-UTC
> datetimes, durable models enforce the same invariant, and E0 validates before
> writing raw bytes. Missing source time stays unknown. Rendered bytes,
> ingestion metadata, and derived claim times change, so v5 and v6 scores are
> not comparable. See the companion design §§2 and 3.
>
> **Also amended 2026-07-30 (v7 — independent hybrid evidence retrieval):**
> semantic and BM25 claim nominations are now genuinely independent, and live
> source chunks provide a second hybrid evidence path when extraction omitted
> an answer. The public `question_context` recipe composes both paths while
> preserving claims and chunks as distinct types. Chunk bodies are returned
> only after D48 confirmation of the current ready version/representation. The
> answer agent uses `question_context` first; its repeated prompt sees a compact
> response projection that retains freshness and every evidence row, while
> durable records retain the raw envelopes. The tool
> catalog, prompt, adapter identity, and protocol fingerprints change, so v6
> and v7 results are not comparable. See the companion design §§2, 3, and 7.
>
> **Also amended 2026-07-31 (v8 — answer-stage correctness):** the conv-47 v7
> re-score was 91/150. Its six-word answer cap caused 7 terminal invalid-answer
> failures and made 19 longer gold answers structurally impossible to reproduce
> completely. V8 requires the shortest complete entity/value phrase, permits
> twenty words, and forbids explanations or reasoning. The same run also lost
> 23/150 questions to malformed structured completions on the first agent call,
> before any tool result. The existing two-retry allowance now applies there as
> well as at the reader position and is shared across the answer loop; every
> attempt consumes the ordinary per-question, run-wide, and cost budgets. Plain
> provider outages remain non-retried. Reader-position attempts and additional
> first-step calls are reported separately. The prompt, adapter identity,
> runner behavior, and fingerprints change, while the tool catalog remains
> unchanged, so v7 and v8 results are not comparable. See the companion design
> §§2 and 7.
>
> **Also amended 2026-08-03 (v9 — Batch B retrieval and flag-gated answer cap):**
> four ordinary public recipes add entity-anchored documents and testimony,
> source-validity-window testimony, and current chunk neighbors. Their descriptors
> roll the catalog and protocol identities to **`RS-LoCoMo-Full-v9`** and
> **`RS-LoCoMo-Full-v9-strong`**. The answer-length limit is now the fingerprinted,
> persisted `answer_word_cap` protocol field; both registry entries set it to `None`,
> so v9 renders no word-count instruction and applies no word-count guard by default.
> The qualitative shortest-complete-phrase/no-explanation rule remains unconditional.
> V9 scores are not comparable to v8 or earlier. See
> [`agent_retrieval_surface_design.md` §4](plan/designs/agent_retrieval_surface_design.md#4-benchmark-protocol-impact-v9).

**Decision.** The first competitive benchmark is **`RS-LoCoMo-Full-v1`** over the exact pinned
LoCoMo ten-conversation file and categories 1–4. Each conversation is an isolated deployment;
each session is one immutable Markdown source. The deployment processes every document through
the ten implemented continuous E/P1 routes, then publishes fresh P2 and P3 projections.

Questions are answered by a bounded `gpt-4o-mini` agent using only the deployment's ordinary
registry-rendered public recipe tools. The agent may resolve entities, read current relations and
observations, search/hydrate evidence, inspect timelines and transcripts, discover K pages, and
traverse P2. It has at most eight tool calls and nine model calls per question. Every request,
response envelope, model binding, component version, latency, usage, and failure is recorded.
One frozen `gpt-4o-mini` judge pass supplies the primary accuracy metric; official deterministic
LoCoMo F1 is secondary. Gold answers and evidence never enter retrieval or answer context.

The API, not an operator assertion, proves readiness: every exact expected stage generation for
the requested versions is terminal and P2/P3 builds began after their latest terminal stage. The
answer command checkpoints that report and refuses a changed tool catalog. Prompts, schemas,
tool catalog, dataset/manifests, rendered documents, models, adapter, and repository revision
are fingerprinted. Failures and missing records remain in the full denominator.

The former `RS-LoCoMo-v1 J@30` hard-coded `search_claims(k=30)` path is not the primary
RememberStack benchmark. It bypasses the truth, graph, recipe, envelope, and agent-consumption
logic the OSS package is designed to provide. A claims-only result may return as a separately
named diagnostic/ablation, never as the full-system headline.

Plane K is disclosed rather than simulated. The stock self-host profile has no reproducible K
planner/writer runtime or seeded routing rules; a `pages_about` negative is honest but is not K
coverage. A K-enabled run requires explicit repository/runtime/routing fingerprints, K
settlement in readiness, and a new protocol version.

P3 is built and freshness-checked, but this remote recipe-agent protocol has no filesystem
mount and therefore makes no claim that P3 navigation improved its answers. A mount-enabled
answer protocol receives a new name and fingerprint.

The adapter remains unshipped repository tooling. It does not vendor or download the CC BY-NC
dataset, own deployment creation/destruction, expose benchmark-only queries, or become a general
benchmark framework. Run-absolute call limits and a reported-spend stop threshold remain
mandatory; provider account limits are the hard monetary boundary. Implementation and
synthetic checks alone do not produce a score. Provider execution remains
owner-invoked; the owner authorized one fresh full v10 publication run on
2026-08-07.

**Context.** Published “LoCoMo scores” use materially different datasets, ingestion units,
retrieval depths, answer models, judges, prompts, and repetition counts. More importantly, a
fixed claims retrieval benchmark would measure only one RememberStack projection after the owner
explicitly chose to evaluate the full OSS memory logic. A named, traced agent protocol preserves
comparability without reducing the product to dense RAG.

**Rejected alternatives.** Publishing the claims-only `J@30` score as full-system; a
benchmark-specific SQL/search tool; one service per unused stage enum; treating reconciliation
alone as readiness; requiring an operator to type “index ready”; rebuilding P2/P3 after every
document; pretending an empty K plane ran; mixing conversations; gold leakage; automatic
deployment destruction; dataset vendoring; and an orchestration/dashboard framework.

**Consequences.** Compose runs the ten real continuous routes by default and offers one explicit
P2/P3 build command. Fact labeling follows adjudication and reconciliation, while readiness
joins it with claim embedding. The API/query writer share `P1Settings`. WP-8.2 continues with
this protocol; matched baseline runs in WP-8.3 must use the same public tool budget and
fingerprint. Any changed tool inventory, call budget, model, prompt, schema, judge repetition,
ingestion mapping, or K mode is a separately named protocol.

## D79. Document structure is parsed deterministically; summaries are bottom-up, bounded, and orientation-only

> **Placement/P3 clauses amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Successful root placement
> may be null and remains cacheable; only its output/schema generation changes.
> Committed structure changes enqueue incremental corpus work. The skeleton,
> summary reuse and orientation-only rules remain; an explicit P3 build is repair.

> **Refined by [D140](#d140-declared-effective-periods-section-keys-and-version-aware-references) (2026-09-30).** The deterministic heading parser also reads a
> trailing heading attribute block (`## Title {#key}`): the identifier becomes the
> section's stable `section_key` and the block is removed from the title. Sections store
> deterministic own-block and subtree content hashes. Model-anchored fallback sections get no
> key.

> **D98 amendment (2026-08-27).** The deterministic structure and summary
> contract survives. Any downstream P2 graph generation/community consequence
> is superseded; document structure reaches live graph views directly through
> PostgreSQL authority and reaches P3 through its remaining explicit build.

**Decision (2026-07-27, owner-directed: the system must scale; revised after Grok + Codex
review of PR #164). Refines D71.** The E0 structure stage stops asking one LLM call to draw the
whole section tree — spans, roles, and summaries — over up to 200K characters in a single
schema-constrained response. Instead: (1) the section **skeleton is parsed deterministically**
from the heading blocks conversion emits, with the LLM demoted to a fallback — triggered by
insufficient heading density or oversized unsegmented leaves, not only zero headings — that
returns exact block-contained anchor **strings** resolved by deterministic search, never raw
character offsets; (2) **roles are assigned** by deterministic normalized-title rules, then a
bounded title-only classifier for undecided headings, then explicit `body`; (3) **summaries are
produced bottom-up** on a dedicated flash-class summary seat — leaf calls sharded at block grain
under a hard token ceiling, parent calls reading their own direct blocks plus child one-liners
with balanced fan-in — parallel, cached per section on content + child-summary + model + prompt
+ version hashes; (4) the **placement hint rides the root reduction call** (null on the degraded
path, P3 falls back to its type default); (5) **summaries are consumed as orientation only**:
they feed the E2 bundle's D31 "section path + summary" element (target + ancestors) as
**orientation**, but they are **never a grounding source** — no `summary` added-context
kind exists, additions must still come from source-derived elements — and they are **excluded
from extraction-correctness inputs** (`extraction_input_hash`), so re-summarization never
invalidates or re-extracts unchanged chunks. **Amendment (D80):** summaries are **not** default
E1 **embedding text** inputs (the default embedding-input policy is deterministic location
facts + body; see `e1_embedding_input_policy.md`). The §4 output contract (every document gets
`document_sections` rows on the block grid, non-null roles, sidecar + PG index, placement hint)
is unchanged. Design detail: `plan/designs/e0_files_design.md` §4.1.

**Context.** Three structural cliffs are visible in the shipped one-shot route (observed code
risks — per-cliff rates not yet measured in-repo): character-offset proposals the deterministic
snap can make well-formed but never correct (no anchor recovery); a single long-context
structured-output call — the call shape `locomo_benchmark_design.md` §2.4 documents as
provider-unreliable, compounded by known long-context neglect and output-token ceilings; and the
`max_prompt_chars` cut past which content is unseen by the model. The route bills the
extraction-tier structurer seat (default `gpt-5.6-luna`) up to ~50K input tokens on a near-cap
document for work that is mostly transcription of explicit markdown structure, and the summaries
it produces were write-only — the extraction bundle never saw them despite the D31 design table
listing them (issue #163). Pipeline order (structure → chunk → extraction) already guarantees
summaries exist before extraction; only consumption was missing.

**Rejected alternatives.** Upgrading the one-shot seat to a stronger model (pays more to stand
closer to the same cliffs); per-chunk instead of per-section summaries (cost scales with chunks,
duplicates the E1 prefix); keeping summaries write-only (unmeasurable quality, unused spend);
page-anchored offsets à la original PageIndex (our substrate is markdown, not paginated PDF);
letting the fallback LLM keep proposing raw offsets (the failure mode being removed); admitting
`summary` as an `added_context` grounding source (an abstractive summary would let invented
phrases pass the membership-only D32 layer-2 check — a fact-injection channel, per both
reviews); hashing ancestor summaries into `extraction_input_hash` (one leaf edit would fan out
into document-wide re-extraction, breaking D56's edit-local reuse).

**Consequences.** `structurer_version` splits into hash-stamped generations per D12 — skeleton,
role pass, summary seat, placement — immutable with a current pointer (first-write-wins section
rows and the write-once sidecar are never edited in place; regeneration writes a new generation
and moves the pointer; existing deployments backfill as a legacy generation; sidecar URIs
versioned). `REMEMBERSTACK_STRUCTURER_*` narrows to the fallback structure-proposal seat; the
summary seat is a new D70 per-deployment binding defaulting to a flash-class model. The D38
converter contract gains the explicit clause that conversion preserves/emits heading syntax when
the source has structure. The E1 prefix prompt gains the size-capped target + ancestor
one-liners; the E2 bundle change bumps the extractor version. Cost improvement is expected, to
be measured, not asserted (#150 scorecard canaries; Selection drop quality on low-value roles;
prefix quality). Implementation (#165) is sequenced behind the #161 loss ledger so the bundle
change lands with its measurement in place; entity hints (#163) remain a separate, later
decision gated on #148 lint.

**Amendment (2026-07-28, owner-directed after the complicated-template-PDF discussion; revised
per Grok + Codex review of PR #167): the skeleton sanity check.** Heading density can be
healthy while the parsed tree is template junk (running headers, TOC pages, scrambled heading
order surviving conversion as valid headings), so the parser path gains a coherence judge
between parse and roles. A normative, versioned stat schema (duplicate-title global AND
sibling ratios, raw-heading-level jumps, same-scheme-run numbering inversions plus scheme
switches, tiny/zero direct-body ratios, oversized-leaf ratio and heading density — the same
formulas the demotion gates use — title-shape distributions, sibling fanout; exact formulas,
zero-cases, and floors as named versioned constants in the design; no stat-to-verdict
thresholds shipped) is computed and persisted, then one budget-bounded call on a new
**skeleton-check seat** (`REMEMBERSTACK_SKELETON_CHECK_*`, D70, default flash-class) reads the
stats block and anomaly-exemplar-sampled `(level, title, size)` lines — never section
content — and answers with ONE closed enum (`coherent | incoherent_<primary-defect>`, §2.4's
single-enum lesson; structurally unable to propose structure). `incoherent` demotes to the LLM
fallback route, whose output gets one TERMINAL check — incoherent there degrades to the
synthetic root (honest no-structure over a plausible-wrong tree), no cycles. The persisted
`check_outcome` separates `provider_error | invalid_response | not_run_short` from verdicts so
fail-open (kept because the check is a non-authority guard and fail-closed would amplify
provider blips into corpus-wide fallback traffic — NOT because of document survival, which the
fallback also guarantees) is never bookkept as coherence. Provenance: a fifth `skeleton_check`
generation joins the D79 split, with an append-only per-document check record (D52) carrying
candidate-skeleton hash, stats, sampled-input hash, outcome, component/model/prompt/schema
hashes, failure envelope, and cost; the final skeleton generation records the selecting check
and a route tag; a checker bump mints a new skeleton generation only when the route flips;
D53 producer-family is recorded N/A for the deterministic parser. Audit: route tags, stats +
outcomes, and structure canaries validated against a sampled labeled skeleton-quality set are
primary; the #161 loss ledger is a supplementary correlative only (a bad tree can mis-role
sections so losses never reach the Claimify ledger). The owner's no-reinvention requirement
resolves to REUSING the repository's existing pinned `markdown-it-py` blockizer (D57's single
shared tokenizer) with heading metadata (raw level, normalized title) exposed under a
`blockizer_version` bump — never a second parallel parse. Scope fence: the check judges the
tree, not the text under it — intra-section reading-order scrambles are the conversion-layer
track (D38, issue #168). Design detail: `plan/designs/e0_files_design.md` §4.1.

**Amendment (2026-07-29, Wave-3 review of #165): the summary→prefix second-order channel.**
Summaries feed the E1 prefix input (as this decision mandates) and the stored prefix is a
quotable `added_context` element, so a summary-informed prefix is a bounded second-order path
by which non-neighbouring content can reach the grounding surface. Adjudicated: status quo on
quotability, widening of reach; accepted as layer-3/4 audit territory with an output-constraining
prefix instruction (describe location only, never restate a summary's assertions). Also
recorded: carried prefixes keep their summary generation until content re-chunks or the
prefixer version bumps — the no-fan-out corollary. Detail: `plan/designs/e0_files_design.md`
§4.1 consumption bullet.

**Supersession note (D80, 2026-08-03).** The default product path **no longer** feeds summaries
into E1 embedding text or treats free-form location headers as the grounding channel for
location. Typed source/connector location elements ground under D80; summaries remain
orientation-only (this decision’s clause 5). Historical Wave-3 text above records the prior
second-order channel; it is not the D80 default.

## D80. Conventional embedding input is a versioned deterministic policy — conditional location headers, typed location facts, no default location LLM (amends D63 path; refines D56 vector reuse)

> [D162](#d162-split-oversized-chunks-before-embedding) adds a hosted input ceiling and gates vector reuse on both versions.

**Decision (2026-08-03).** The product path for chunk (passage) embeddings is **conventional
embedders only** (`texts → vectors`), chosen for **interchangeability** under version-scoped
re-embed migration. **Contextual embedding models** (APIs that embed a span using undeclared
document context) are a **documented product non-goal**; they are not required to implement or
operate RememberStack.

How a chunk becomes embedding text is owned by a **versioned embedding-input policy**
(`plan/designs/e1_embedding_input_policy.md`), not by a per-chunk LLM “where this sits”
completion:

1. **Location facts** — typed coordinates (document title, `source_kind`, **`source_shape`**,
   section title path, role, connector message metadata when present, field provenance).
2. **Pure policy** — total function selecting `body_only` or `location_header` and rendering
   optional **bounded deterministic header** + body → **embedding text**.
3. **Conditional headers** — present when they disambiguate multi-context passages; **absent**
   for many short **message_atom** bodies so headers do not dominate vectors. Location remains
   available as normalized spine facts joined by admitted recipe filters.
4. **No default LLM** on the location/render path. D79 **summaries** stay orientation-only:
   not default embedding text; not grounding sources.
5. **E2 grounding:** free-form rendered headers are **not** grounding-union members; **typed
   source/connector/deterministic location elements** are, so decontextualized claims may still
   ground location tokens under `body_only`.
6. **Vector reuse** for passage embeddings requires matching
   `embedding_text_hash + embedding_input_policy_version + embedder_generation` — content-hash-
   only vector carry-forward is insufficient when location participates in the embedded string.
   Extraction identity keys remain free of LLM output (D56).
7. **Execution:** prepare (facts + render) stamps per chunk; **embed** in capability-bounded
   batches with durable progress and a representation readiness barrier — not one document-
   level all-or-nothing location+embed transaction.
8. **Connector metadata** for message corpora (channel/thread/author/time) is a typed ingest
   contract (D61 family); policy must not invent those fields.

**Context.** Analysis and dual review of the monolithic LLM context-prefix stage
(`plan/analysis/e1_context_prefix_efficiency/`, Fable + Codex reviews) showed geometric failure
on large first ingests, weak marginal value of per-chunk location LLM calls, overloaded
`context_prefix` consumers, and the need for short-message behavior (Slack). Owner direction:
no hotfixes; conventional interchangeable embedders; full-scope contracts.

**Amends.** D63 consequences: the “context-prefix stage exists as per-chunk LLM” product path
is **replaced** by the embedding-input policy; contextual alternate is **non-goal** (not erased
from history). D79 consumption: summaries do **not** feed default embedding text (supersedes
the summary→prefix input channel for the default policy). D56: vector reuse rule refined as
above; block extraction reuse unchanged.

**Consequences.** New binding design `e1_embedding_input_policy.md`; e1 §5 points here; E2
grounding and retrieval filter surfaces gain explicit contracts; workers inventory
drops default per-chunk location LLM; `document_versions.source_shape` and
`document_sections.role` are normalized filter authorities, while P1 keeps one
configured current attestation rather than copied generation scalars;
implementation is a multi-PR program (schema, policy module, embed graph, connectors), not a
single handler patch.

**D94 amendment (2026-08-14).** P1 search rows do not copy location/filter
scalars. Ranked queries join normalized location authority inside the same
PostgreSQL statement. Permanent search generations are replaced by one current
configuration plus unready/rebuild/verify/publish maintenance.

**Rejected.** Contextual embedders as product requirement; always-on location headers; default
per-chunk location LLM; hotfix-only durability inside the old monolith; ungoverned connector
JSON as P1 filters; free-form header as sole E2 location grounding channel without typed
replacement.

## D81. Query-sandbox contracts follow enforceable authorities, not parallel approximations (refines D68)

**Decision (2026-08-05, Batch B correction review).** The open SQL sandbox uses one
deployment-derived query login and its enforceable 64 MiB `temp_file_limit` for both
interactive and entitled analytical requests; no second analytical role is introduced merely
to advertise a larger temporary-file allowance. Raw SQL containing U+0000 is rejected before
pglast. Every rejected or failed `QueryResult/v1` carries zero rows and
`empty_result=true`. Discovery serializes every field of the authoritative `TierLimits`
record rather than a hand-picked subset. A public request executes `READ ONLY, REPEATABLE
READ`, because its bounded internal confirmation work and caller statement must share one
snapshot.

D68's database boundary applies to content-bearing deployment databases. Provisioning revokes
default `PUBLIC` database privileges before deployment content or query credentials exist,
then grants `CONNECT` to that database's derived login; the pool/HBA route offers that login
only its bound database. PostgreSQL effective privileges are additive, so revoking from one
role cannot override `PUBLIC`. We therefore make no false claim that an arbitrary
unprovisioned or administrative database has a per-role deny ACL; such databases must contain
no deployment content. The implementation analysis and PostgreSQL sources are recorded in
`plan/analysis/open_query_space_batch_b_corrections.md`.

**Context.** Review found six cases where code or prose duplicated an authority and drifted:
an analytical cap larger than the only role setting; parser-first handling of NUL; a model
default that made rowless failures say non-empty; six manually selected discovery fields from
a 19-field record; `READ COMMITTED` prose beside a repeatable-read executor; and a test over two
migrated databases described as proof about every database in a cluster.

**Rejected alternatives.** A second analytical login solely for a temp cap; RLS; cluster event
triggers that mutate all future database ACLs; a custom SQL lexer for the NUL precondition; a
second discovery-limit schema; weakening the executor to `READ COMMITTED`.

**Consequences.** The binding design, limits manifest, discovery payload, result honesty, and
tests now name the same authorities. Cross-deployment acceptance tests prove isolation between
provisioned deployment databases, while provisioning order and routing carry the boundary for
the cluster around them. Changes to `TierLimits`, including the 64 MiB analytical temp cap,
roll `surface_manifest_hash` through the existing manifest generator.

## D82. The Cypher boundary stays lexical/read-only; unavailable graph metadata is null; question context v4 reuses existing authorities

**Status:** public-Cypher and P2 portions superseded by D98. The surviving
default-deny public-query principle applies to SQL; server-owned SQL/PGQ is not
a parser bypass or a public arbitrary-language endpoint.

**Context-operation portion superseded by D87.** The Cypher, graph, and
authority decisions below remain binding. D87 removes `question_context` v4,
its optional channels, and `current_context` from the target public catalog.

**Decision (2026-08-05).** The Cypher pre-engine gate remains a conservative token scanner,
not a handwritten parser: it default-denies statement openings and rejects the pinned
external-action/session/maintenance family anywhere outside quotes and real engine comments.
LadybugDB `read_only=True` remains the mutation authority. The pinned engine's 30-hop ceiling
is engine-native. Graph type/property references are null until the engine supplies structural
parse metadata; `confirm=true` checks only top-level engine-typed `NODE`/`REL` values labelled
`Entity`/`RELATES` and warns when none were confirmable. Forgeable structs and scalar UUID
projections remain snapshot-scoped, and engine `INTERNAL_ID` offsets are never public.
The observed pinned-engine physical-address family — `id`, `rowid`,
`internal_id`, `offset`, `hash`, `cast`, `string`, and `to_string` — is refused
in function-call position, including backtick-quoted names. These functions can
expose or derive a physical address directly or erase its engine type; ordinary
public `e.id` and ``e.`id` `` properties remain available.

The P2 rebuild reads the same D48/D54-bearing `memory_v1` relations as the live query surface,
and reader caches are keyed and verified by deployment plus immutable snapshot identity and a
validated leaf version. Cypher shares SQL's kill-switch/admission/audit objects. Pure
PostgreSQL graph helpers remain invoker-security; their transaction-local cap marker makes them
parallel-unsafe, while only projection-backed functions need the no-login definer bridge.
Their paired-clock refusal is internal to the two documented helpers; PUBLIC
has no function EXECUTE privilege in `memory_v1`, and the routed query role is
granted only the manifest-enumerated functions. Nested engine `INTERNAL_ID`
types are refused just like scalar physical IDs. A failure to install the
engine statement timeout fails closed before execution.

Cypher query identity uses the existing scanner's normalized token sequence
plus pinned-engine logical parameter families. It ignores formatting and real
engine comments without pretending that the engine exposes an AST or adding a
second parser.

`question_context` v4 adds default-false `include_facts` and `include_entities` flags. Facts
reuse `current_context`'s semantic nomination, D48/D41 confirmation, both-stance evidence,
30-fact cap, fixed evidence depth 3, and 60-association budget. Entities combine exact
resolution before semantic nomination, deduplicate by survivor ID, confirm once through
`memory_v1.entities_current`, then cap the live survivors at 20. P1 and PostgreSQL are the existing
authorities; graph expansion is not silently added to either context operation.

**Rationale.** The removed Cypher walker repeatedly guessed structural meaning incorrectly.
Reintroducing it for hop bounds, scalar-ID provenance, or graph references would recreate the
same defect family. An ordinary Python child process would add RPC and snapshot-path plumbing
without the filesystem/network confinement the earlier worker contract claimed; the observed
LadybugDB INT128 fault raises rather than hanging or corrupting shared state. Building a nominal
worker would therefore add complexity without meeting its security claim.

**Consequences.** External actions that read-only does not stop remain load-bearing pre-engine
rejections. Mutations may reach the read-only engine but can never commit and map to
`cypher_not_allowed`. Snapshot failures after pinning retain snapshot provenance and snapshots
older than 3600 seconds warn. Reopen true process confinement only when the hosting layer can
provide it or observed engine behavior requires a fault boundary. The three assured
descriptors, exhaustive P2 schema, Cypher/graph signatures, and `surface_manifest_hash` roll
atomically with v4. D81 is assigned to the stacked Batch B contract-correction decision that
precedes this branch at merge time.

**Rejected.** A second Cypher parser; UUID/column-name authority guessing; empty arrays for
unavailable dependency metadata; a confinement-free subprocess described as a sandbox;
implicit P2 neighbors in context operations with no caller-visible graph request.

## D83. Open query makes a clean pre-release cut; retained operations consume `memory_v1`

> **Refined by D98.** The clean-cut/no-compatibility principle remains. The two
> Cypher entry points are removed, leaving seven open-query infrastructure
> operations; graph access is live SQL helpers and typed operations.

**Refined by D87.** The clean-cut/no-compatibility decision remains binding;
the retained operation set is replaced by the four authority-aligned
operations in D87. D87 also supersedes the legacy transport-name exception:
the target uses operation terminology and carries no `/recipes` or recipe-named
SDK/CLI alias.

**Decision (2026-08-06).** RememberStack has no users or integrations that
require compatibility with the 17 demoted recipe adapters. They are removed
from the seeded/public catalog now, without a deprecation window, compatibility
telemetry, or a benchmark-gated removal protocol. Their query patterns remain
as discoverable, non-tool `examples.*` saved queries. The shipping intent
surface remains exactly `resolve_entity`, `question_context`, and
`current_context`, plus the nine open-query infrastructure entry points.

The three assured operations keep their D49 `Envelope` contracts and existing
transport entry points, but every retained live-result path uses the accepted
`memory_v1` views as its invariant authority. In particular, entity resolution,
claim/chunk confirmation, current-fact confirmation, contradiction enrichment,
and retained graph-edge confirmation do not reconstruct D41, D48, or D54 from
base tables. The
registry remains as the small versioned descriptor/execution authority for the
three operations; renaming every recipe transport is not part of this cut.

Before SQL or saved-query execution, the runtime verifies the live `memory_v1`
shape against the checked-in manifest and fails `schema_version_mismatch` on
drift. The live graph separately verifies its pinned catalog contract (its
views, helpers, and roles; the property-graph checks were removed by the D98
RC 1 amendment). P1-backed
SQL functions are executor-resolved query-embedding + ranked-statement bridges. Body
fetch verifies the reproducible embedding-text hash and source/prefix
separation; the source-content hash remains a coordinate until the body store
contains enough ordered-block material to reproduce it.

**Context.** The prior dual-surface design assumed active consumers and made a
paid noninferiority run a gate before adapter removal. The owner confirmed that
no one uses the library and directed a clean implementation now. Analysis:
`plan/analysis/open_query_space_clean_cutover.md`.

**Consequences.** Bootstrap atomically replaces each deployment's recipe rows
with the three canonical descriptors, and registry reads pin their canonical
versions, so old local seeds or same-name custom versions cannot replace or add
tools. Full-v9 stays historical and is not executable compatibility code;
RS-LoCoMo-Full-v10 is the operator-invoked paid protocol over the shipping
surface. Correctness fixtures for the three operations, per-request
interface-shape checks, and the deploy/CI exact-definition comparator replace
migration-parity and adapter-usage gates.

**Rejected.** RLS; preserving unused adapters for hypothetical callers; a
180-day no-user deprecation window; renaming all transports as a substitute for
fixing authorization; a second operation registry; an in-PostgreSQL Lance
runtime; claiming a body hash can be verified from bytes that do not reproduce
its input.

## D84. Extract work is leased per chunk so Claimify can run in parallel

> **Refined by [D143](#d143-processing-layers-can-be-switched-off-per-deployment-and-per-request).**
> Extract work exists only when the claims layer is entered at `embed_chunk` completion, and
> the extract barrier opens E3 normalisation only when the facts layer is entered; otherwise it
> opens the claims tail (`embed_claim`, claims-only `reconcile`).

**Decision (2026-08-07).** Stage `extract_claims` is addressed primarily at
**chunk** grain: `target_kind = chunk`, `target_id = chunk_id`, same
`E2_EXTRACTOR_VERSION` Claimify generation as before. After E1 embedding
completes for a representation, the engine enqueues one extract job per chunk
(idempotent). Each worker runs Claimify for a single chunk (with the usual
read-only neighbour bundle). `normalize_relations` is enqueued for the document
version only when every chunk of that representation has terminal extract for
the extractor version (barrier). In-flight **version-level** extract rows left
by older images act as **coordinators** only: they fan out chunk jobs and/or
fire the barrier; they do not re-run serial whole-document Claimify.

**Context.** Version-serial extract made `worker-extract-claims` replicas
ineffective on a single large document (BEAM 1M/10M). E1 already partitions
text into section-bounded chunks; D56 already keys reuse on chunks;
`ProcessingTarget.CHUNK` already exists on the ledger. Analysis:
`plan/analysis/chunk_level_extract_analysis.md`. Binding design:
`plan/designs/chunk_level_extract_design.md`.

**Consequences.** Queue depth for `extract_claims` approximates unfinished
chunks — the correct signal for self-host and UMC worker scale-up. Total model
tokens are unchanged; concurrency rises. Normalize remains version-scoped
(entity-sharded normalize is a separate track). UMC auto-deploy keeps the same
worker image and service names; no control-plane work manufacture.

**Rejected.** Scaling version-level extract only; external per-chunk queues
that bypass `processing_state` (D67); making normalize chunk-scoped in the
same change; automatic skip of dead-lettered chunks for the barrier in v1.

## D85. The full-system LoCoMo answer seat gets the complete shipped read plane

> **P3 consumption/attestation clauses amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** New folder
> publications contain original copies as well as derivatives and have per-document
> receipts, not `.snapshot-version`. Bounded answer tools still use the ordinary
> filesystem. Historical pinned protocols/results retain their old evidence;
> changing the P3 surface requires a fresh protocol identity.

> **Refined by D98.** The current successor is v14 with four assured, seven
> primitive, seven open-query, and three P3 tools (21 total). P2/Cypher and its
> readiness fields are absent; earlier version counts remain historical.

**Refined for the next current-system protocol by D87.** V11 remains
self-describing evidence for the surface it measured. Implementing D87 changes
the assured catalog and therefore requires a new benchmark protocol identity;
no existing artifact is silently reinterpreted.

**Decision (2026-08-07).** `RS-LoCoMo-Full-v11` replaces v10 as the sole
executable current-system protocol. Its Luna answer agent can choose among all
shipped read-only retrieval paths: the three assured operations, seven direct
HTTP/SDK primitives, nine open-query infrastructure operations, and bounded
list/search/read over an ordinary published P3 mount. P1 is reachable through
assured, primitive, and SQL paths; P2 through Cypher; P3 through its filesystem
contract. The protocol fingerprints all 22 descriptors and verifies that the
P3 mount marker equals the readiness report's P3 projection version.

Writes, connector/control operations, raw originals, artifacts, internal-only
primitives, and Plane K are not answer tools. K is not composed by this
benchmark; raw has a separate attributed audit contract. Product reads continue
through the public SDK, and P3 uses `LocalMountPublisher`: there is no
benchmark-only database, object-store, graph, or HTTP retrieval path.

**Context.** V10 built and checked P2/P3 but gave its answer agent only the
three assured operations. That measured an assured-operation subset, not the
current system the owner directed the publication run to score. Analysis:
`plan/analysis/locomo_full_retrieval_agent.md`. Binding design:
`plan/designs/locomo_benchmark_design.md` §§2, 4, 6, and 7.

**Consequences.** V10 artifacts remain self-describing but no v10 compatibility
runner remains. A v11 result is not comparable to v10 because the prompt, tool
catalog, traces, and reachable retrieval planes differ. The same eight-tool,
nine-agent-call, revision, isolation, readiness, and spend guards remain. SQL,
Cypher, or P3 argument mistakes may be returned to the bounded agent for one
corrective plan. Classification uses the typed public error code, including for
HTTP-200 `QueryResult/v1` failures; quota, concurrency, schema drift,
projection/store, transport, and server failures remain terminal.

**Rejected.** Calling the three-operation seat “full”; adding only SQL/Cypher
while omitting primitives/P3; private benchmark reads from PostgreSQL internals,
object storage, or graph files; inventing a P3 HTTP endpoint; pretending absent K ran.

## D86. E3 unknown entity types: retry then drop (not coerce)

**Decision.** When the E3 normalizer emits an entity type outside the deployment
`entity_types` registry, re-call the normalizer for that claim (small inner
budget, unique cost `call_key`s). If still illegal, **drop** the offending
relation/observation assertion and continue the version job. Do **not** coerce
to Concept. Do **not** auto-create registry types from LLM output. Track
unknown-type rates. Gate before mint on the real resolve path
(`CascadeResolver`).

**Context.** BEAM 1M normalize dead-lettered on FK `entities.type = Process`
after successful Claimify (~15k claims), leaving zero observations and no scores.
Unknown predicates already soft-drop; unknown types did not. Relation triples
often fail closed via signature gate first; **observations** had no type gate
and were the primary FK path.

**Alternatives.** Coerce to Concept (rejected). Auto-register types (rejected).
Status quo job DLQ (rejected). Per-claim work-ledger fan-out (deferred here; later decided as D88).

**Consequences.** Inner LLM cost on a rare path; residual drops are re-derivable;
version normalize completes so later stages and scoring can run. Bumps
`E3_NORMALIZER_VERSION`.

**Design.** `plan/designs/e3_unknown_entity_type_gate_design.md`  
**Analysis.** `plan/analysis/e3_unknown_entity_type_gate_analysis.md`

**Vacated by D96** for entity types (extract no longer emits a class).
Unknown **predicates** remain D5.

## D87. Context operations mirror identity, testimony, and fact authorities

> **Refined by [D143](#d143-processing-layers-can-be-switched-off-per-deployment-and-per-request).**
> The exact-composition rule holds per admitted processing-layer set. When the facts layer is
> disabled or excluded, the bundle's fact child is a synthetic empty fact-grain envelope with a
> `boundary` negative, and the evidence child runs only its admitted channels (or is the symmetric
> synthetic evidence-grain envelope when neither sources nor claims is admitted). With every layer
> admitted, this entry is binding as written.

> **D114 amendment (2026-09-07).** The three retrieval operation names become
> `claims_and_sources_context`, `facts_context`, and `combined_context` as one
> clean break. Their D87 authorities and composition are unchanged. The
> composite response advances to `ContextBundle/v2`, whose evidence child is
> named `claims_and_sources`.
>
> **D98 amendment (2026-08-27).** The four context operations and their grain
> boundaries survive. Cypher/P2 snapshot confirmation is removed; graph
> context uses typed live PostgreSQL operations and bounded helpers.

**Decision (2026-08-10).** The assured retrieval catalog contains exactly four
operations:

- `resolve_entity` determines ranked current survivor identities;
- `testimony_context` returns high-recall claims and source passages only;
- `fact_context` returns semantically relevant relations and observations under
  an explicit world-time scope; and
- `answer_context` returns the complete testimony and fact responses as two
  named members of `ContextBundle/v1`, without flattening their grains.

`question_context`, `current_context`, `include_facts`, and `include_entities`
are removed. There are no aliases, deprecation rows, or compatibility paths.
The library has no consumers requiring them.

All three context operations require a query and accept optional confirmed
`entity_ids` (one to twenty unique UUIDs when present). Omitting IDs preserves
deployment-wide semantic retrieval. When IDs are supplied, PostgreSQL confirms
every ID as a current survivor in the deployment before nomination. Any absent,
retired, forgotten, or foreign ID returns an opaque `unknown_entity` D49
negative with no results; malformed or out-of-bounds input is
`invalid_parameter`. No operation drops only the bad IDs or silently resolves
names. Entity and fact-time eligibility constrain the candidate set before
bounded relevance ranking; a global top-k followed by scope filtering is
forbidden. For multiple anchors, candidates associated with any anchor are
eligible and candidates covering more anchors rank first without an any/all
public switch.

`fact_context` defaults to current facts and also supports one valid-time
instant, overlap with a valid-time interval, and the complete past-through-now
historical set the system still believes. Future-starting facts remain
reachable through explicit `at`/`overlap` modes. A boolean `only_current` is forbidden because its
false case cannot distinguish those intents. These modes use current system
belief and return both stored clocks. Historical system-belief reconstruction
remains the explicit `facts_as_of(valid_at, believed_at, ...)`/open-SQL audit
path.

Every `fact_context` envelope discloses the applied selection through D49's
required, discriminated `temporal_scope`: `current` and `history` carry the
evaluation/belief instant, `at` additionally carries `at`, and `overlap`
additionally carries `from` and `to`. `answer_context` preserves that complete
child field unchanged.

`ContextBundle/v1` is the D49 refinement bound above. `answer_context` exposes
only the shared query, optional entity IDs, and fact-time selector; each child
runs with its canonical defaults. A completed bundle always contains both
literal child envelopes, including their independent negatives, freshness,
truncation, and hydration-drop disclosure. A schema or execution failure in
either child fails the whole request with no half-bundle. Under a frozen store,
active embedding configuration, and evaluation clock, the children are field-for-field
equal to direct child calls; the bundle layer may add or alter no child field.

**Context.** The former three-operation catalog was small but conceptually
mixed. `question_context` described its input, not its output authority, and
optional flags added facts and entities to testimony retrieval. Meanwhile
`current_context` confirmed only `facts_current`, putting the bi-temporal fact
history behind a harder SQL/planning path. The public operations did not match
RememberStack's defining separation between source testimony and adjudicated
facts.

**Rejected alternatives.** Keep `question_context` and add more flags; rename
it `all_sources_context` (bounded results are not all sources, and facts are not
sources); add `only_current`; require entity IDs; let every context operation
resolve names independently; expose only the two layer operations and make
every agent compose them; flatten testimony and facts into one ranked envelope.

**Consequences.** Humans and agents get one routing rule: what was said →
testimony; what is or was true → facts; both → answer; ambiguous identity →
resolve. `answer_context` is pure composition and must be membership- and
order-equivalent—and, under frozen inputs, field-for-field equivalent—to direct
child calls. The operation registry, manifest hash,
API/SDK/CLI/MCP descriptors, consumption skill, public docs, and LoCoMo protocol
identity roll atomically in the same delivery. Open SQL/Cypher, saved queries,
direct primitives, and P3 remain independent read infrastructure rather than
being hidden or removed.

The intent transports use operation terminology as part of the same clean cut:
`GET /operations`, `POST /operations/{name}`, SDK
`list_operations`/`run_operation`, and CLI `remember operations list|run`.
Recipe-era transport names are not retained as aliases; the saved-query
registry remains separately named.

This decision is a narrow amendment to the prior anti-accretion gate.
`answer_context` is admitted without frequency evidence because it adds no
retrieval authority, ranking, hydration, parameter-specific behavior, or
result transformation: it is exactly the two existing complete operations in
one typed transport response. That exception applies only to this named
composition. A fifth assured operation, another bundle, or any composition that
changes either child still must pass the ordinary evidence gate.

**Design.** `plan/designs/open_query_space_design.md` §3.1

**Analysis.** `plan/analysis/context_operation_model_analysis.md`

## D88. E3 normalize work is leased per claim so large documents can normalize in parallel

> **Refined by [D143](#d143-processing-layers-can-be-switched-off-per-deployment-and-per-request).**
> The claim normalize fan-out is opened only when the facts layer is entered for the version.

**Decision (2026-08-10).** Stage `normalize_relations` is addressed primarily at
**claim** grain: `target_kind = claim`, `target_id = claim_id`, same
`E3_NORMALIZER_VERSION` generation as D86. When the extract barrier would
enqueue a single version-level normalize job, the engine instead enqueues one
normalize job per accepted claim of that representation (idempotent). Each
worker runs the existing single-claim normalize path (including D86 type gate,
resolve/mint, relation upsert) and writes observations under the D43 entity
lock. **Relation supersession** and **embed_claim** are enqueued only when every
expected claim of that **document version** has terminal normalize success
(strict barrier, same family as D84). Legacy version-level normalize rows act as
**coordinators** only (fan-out + barrier), not serial whole-version loops.

**Context.** After D84, extract scales with workers; normalize remained one
version lease walking thousands of claims serially (BEAM 1M ~15k claims,
multi-hour wall clock). Scaling `worker-normalize-relations` did not help. D86
deferred per-claim fan-out while fixing FK dead-letter. Analysis:
`plan/analysis/e3_claim_level_normalize_fanout_analysis.md`. Binding design:
`plan/designs/e3_claim_level_normalize_fanout_design.md`.

**Consequences.** Queue depth for `normalize_relations` approximates unfinished
**claims** — a correct signal for self-host and UMC scale-up. Continuous
multi-doc ingest remains correct because barriers are **per document version**,
not global. Relation evidence attach is commutative under concurrency.
Observation final adjudication is a **post-barrier ordered flush** (D43 remains
order-sensitive). Supersession is version-scoped after the barrier with a bound
origin-claim evidence selector and `asserted_at` direction. Barrier evaluation
requires a version/representation advisory lock (D84 pattern). Fan-out materializes
the full expected claim set in the extract-handoff transaction. Component version
bumps for fan-out so coordinator success is not mistaken for normalize readiness.
Postgres carries O(claims) processing rows per large version.

**Design review.** Codex REQUEST_CHANGES absorbed into the design revision
(`design/reviews/REVIEW_codex-sol_e3_claim_level_normalize_fanout_design_2026-08-10.md`).

**Rejected.** Scale version-level normalize only; rely on FIFO queue order for
adjudication correctness; run supersession inside each claim job; global or
lineage-wide barriers; document-order entity typing as a fan-out prerequisite;
automatic skip of dead-lettered claims for the barrier in v1; per-chunk
normalize as the v1 grain (remains a viable later alternative).

**Amends.** D84 handoff (enqueue claim fan-out instead of one version normalize);
D86 “per-claim fan-out deferred” is superseded by this decision for work grain
only — D86 drop/retry rules remain binding inside each claim job.

## D89. Fact retrieval shares one PostgreSQL authority and one operation deadline

> **Clarified by [D180](#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) (2026-12-11).** "Application code may not reconstruct
> evidence counts or review state from base tables" keeps its intent: no
> second, drifting authority in `QueryEngine`. A value the engine's write
> paths store in the same transaction as every change that affects it,
> parity-tested against the view definition and reconciled on a schedule, is
> part of the single authority; `memory_v1` may read it. `memory_v1` stays
> the public and semantic authority, and application code still may not
> reconstruct counts or review state independently.

> **D98 amendment.** The fact-authority/deadline decision remains binding. Its
> v13 benchmark identity is historical; D98 rolls the current protocol to v14
> and the 21-tool live-graph catalog without changing these fact SQL contracts.

**Decision (2026-08-11).** The unchanged 24-relation `memory_v1` surface factors
current fact evidence into two ungranted private authorities:
`v_memory_fact_claim_live` owns the coordinate-bound current-testimony
association and `v_memory_evidence_lineage_live` owns the D54 fact × document
lineage × stance aggregation. `fact_claim_evidence_live`, `evidence_lineage`,
and `facts_visible_history` compose those helpers and apply
`v_memory_fact_visible` once. Retained assured operations continue to read
`memory_v1`; application code may not reconstruct evidence counts or review
state from base tables.

`fact_context` confirms P1 nominations in bounded exact-key batches, but every
statement while it holds one pooled connection shares one monotonic database
deadline. **Updated 2026-11-06:** the fixed 25-second value is superseded by a
per-engine configurable budget (default 120 seconds, maximum 3600); see
[deadline analysis](plan/analysis/retrieval_database_deadline_20261106.md) and
the [D97 contract](plan/designs/entity_identity_and_retrieval_design.md). Each statement receives only the remaining time. Exhaustion
fails the operation and releases the connection instead of multiplying the
transport timeout by the number of refill batches.

The manifest and benchmark identity roll to `RS-LoCoMo-Full-v13`. V13 retains
the v12 dataset, Luna models, answer prompt, call budgets, and complete 23-tool
retrieval plane, while binding the current D88 11-stage ingest contract with
claim-level normalize fan-out and a distinct observation-adjudication stage.
Verified backups can restore the exact run they protect, but ingest, answer,
and judge checkpoints are never adopted across pipeline or repository
revisions.

**Context.** During the first v12 answer pass, timed-out
`facts_visible_history` expansions continued in PostgreSQL, filled all 15 API
pool slots, and caused unrelated reads to fail. Direct base-table SQL was fast
but would have violated D83 by duplicating D41/D48/D54 rules in `QueryEngine`.
The factored database prototype returned 30 exact history rows in about eight
seconds and 15 facts' representative evidence in about 5.5 seconds on the
ingested LoCoMo store.

**Rejected.** Rebuild D54 and support state in `QueryEngine`; planner settings
without changing the repeated authority expansion; increase the HTTP or pool
timeouts; add a new public query-space relation; silently keep the v12 name
with a different pinned manifest; preserve cross-revision ingest compatibility
for an unused benchmark harness.

**Design.** `plan/designs/open_query_space_design.md` §3.2 and
`plan/designs/locomo_benchmark_design.md` §§2, 9.

**Analysis.** `plan/analysis/fact_context_authority_performance.md`.

## D90. Observation flush work is leased per version-scoped entity unit so post-barrier D43 can run in parallel

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** Keys and indexes spelled below with a
> leading `deployment_id` no longer carry it; the rest of this entry is unchanged.

> **Refined by [D143](#d143-processing-layers-can-be-switched-off-per-deployment-and-per-request).**
> The empty path opens `adjudicate_supersession` and `embed_claim` only when the facts layer is
> entered; otherwise it opens the claims tail (`embed_claim`, claims-only `reconcile`).

**Decision (2026-08-12).** Stage `adjudicate_observations` under the entity
fan-out generation is addressed at **version-scoped entity flush units**, not
bare canonical entity ids. A durable membership table records each unit as
`(deployment_id, version_id, normalizer_version, subject_entity_id)` with a
generated `unit_id`. The ledger row uses `target_kind = entity`,
`target_id = unit_id`, and component version
`e3-obs-flush-2026.08a:claim-fanout-1:entity-fanout-1`. When the claim-normalize barrier would open observation
flush, that transaction materializes the complete membership set and processing
rows (or records durable empty completion). Each worker applies D43 **serially
within the unit** in total order `(asserted_at NULLS LAST, claim_id, statement)`
under the entity advisory lock for the unit. **Relation supersession** and
**embed_claim** are enqueued as **sibling** follow-ups only when every unit for
that version + normalizer generation has terminal success. Legacy version-serial
flush at the pre-fanout component version remains until drained and is mutually
exclusive with unit fan-out for the same version.

**Context.** After D88, claim normalize scales; observation flush remained one
version lease. On BEAM 1M (~2.4k entities / ~6.2k staged assertions), residue
path ~3 assertions/min made multi-day wall clock. Dual design review (Claude +
Codex, 2026-08-12) rejected bare `target_id = subject_entity_id` because D12
work identity has no version dimension and entities are deployment-global.
Analysis: `plan/analysis/e3_entity_obs_flush_fanout_analysis.md`. Binding design:
`plan/designs/e3_entity_obs_flush_fanout_design.md`.

**Consequences.** Queue depth approximates unfinished **units**. Continuous
multi-doc ingest stays version-scoped without silent cross-version observation
loss. Membership carries representation/chunker/extractor coordinates for
barrier lock and supersession reconstruction. Same-entity units share one apply stream that drains all unapplied
staging for that entity in global `(asserted_at NULLS LAST, claim_id, statement)`
order (not per-unit min_asserted_at slices), so overlapping version slices cannot
evidence-collapse away intermediate state. Empty completion uses `obs_flush_version_state` only.
Within-unit order uses `(asserted_at NULLS LAST, claim_id, statement)`.
Readiness, lifecycle, and forget join membership by version. Handlers load
coordinates from membership, not payload alone. Entity lock spans the unit
apply so writers do not interleave mid-sequence.

**Design review.** Claude and Codex both REQUEST_CHANGES on the first draft;
blocking findings absorbed into the design revision (reviews under
`design/reviews/REVIEW_*_e3_entity_obs_flush_fanout_design_2026-08-12.md`).

**Rejected.** Scale version-level flush only; bare entity target_id; in-process
pool without ledger grain; parallel assertion apply within one unit;
assertion-grain jobs; payload-only membership; mixed legacy+fan-out on one
version; unlock-for-LLM without revalidation.

**Amends.** D88 §5.6 ledger grain for the post-barrier flush (product rule of
per-entity ordered apply preserved; lease identity becomes version-scoped unit).
Does not amend D43 ladder semantics, `hub_top_k`, or claim-normalize fan-out.

## D91. Request-path provider spend is a sibling ledger; export is a pull union

> **Amended by [D168](#d168-request-path-receipts-are-written-after-the-read-releases-its-session) (2026-12-01).**
> A receipt recorded while the request holds a database session is written
> after that session is released, in its own short transaction as before.

> **Amended by [D149](#d149-reuse-query-embeddings-within-a-request-prune-unrequested-fact-statistics) (2026-11-06).**
> Repeated identical query embeddings are replaced by request-local reuse;
> the provider-call ordinal is synchronized in request work. The ledger,
> attribution, export and durable-loss/fail-closed accounting rules remain.

**Decision (2026-08-13).** Worker provider spend stays on `cost_ledger` with
D67 identity (`processing_id` NOT NULL, lock-and-copy attribution). Interactive
provider calls (search, assured operations, lookup, SQL nomination, in-process
QueryEngine embeds) write `surface_cost_ledger`. The operator read model is
`v_cost_receipts`. HTTP export is `GET /ops/cost-export/v1` on a **separate
bind**, never a route on the customer FastAPI app. Fail-open on meter persist
only after a durable `persist_failures` increment; otherwise the query fails
503 `surface_cost_unrecorded`.

**Context.** `QueryEngine._embed` and `selfhost_embed_query` discarded
`response.usage`. Stuffing search into `processing_state` would fake work.
Issue #258.

**Design.** `plan/designs/request_path_metering_and_cost_export_design.md`.
**Analysis.** `plan/analysis/request_path_metering_and_cost_export_analysis.md`.
**Reviews.** `design/reviews/REVIEW_*_request_path_meter_export_design*.md`
(Claude APPROVE_WITH_NITS; Codex APPROVE after cursor replay/forward split).

**Amends.** D67 is worker-only after this decision. Worker `occurred_at` is
insert-time `clock_timestamp()`. Worker `outcome` is written at the meter site.

**Rejected.** Synthetic processing rows; nullable `cost_ledger.processing_id`;
export on the customer perimeter; derive token host from API URL (that is D92).

## D92. `remember login` is a CLI device-grant client, not a second credential store

> **Partly superseded by [D136](#d136-one-signed-key-one-shared-mcp-tool-catalogue-and-a-bridging-remember-mcp) (2026-09-23).**
> Replaced: the required explicit `--token-host` / `REMEMBERSTACK_TOKEN_HOST`
> (login now discovers endpoints from the issuer's OAuth metadata, default issuer
> `https://remember.dev`, `--issuer` / `REMEMBER_ISSUER` to override), the D92/D108
> credential-file shape (now version 2 holding one key), and the JSON device-grant
> variant (now the standard RFC 8628 grant). Also replaced: "the credential file is
> CLI-only" — the SDK now reads the same stored file with the same precedence as the
> CLI (explicit > environment > file), and the stored-key origin rule (D136 design
> §8.2) is what stops a stored key reaching a host the caller never named; and
> "revoke, then replace" on re-login — now mint, persist, then revoke with the
> pending-revocation journal. Still binding: logout revokes then unlinks; the engine
> grows no second credential store.

**Decision (2026-08-13).** `remember login` / `logout` live in the base CLI.
They require an explicit `--token-host` / `REMEMBERSTACK_TOKEN_HOST`. The
credential file is CLI-only; `MemoryClient` / `ClientSettings` do not read it.
Logout revokes then unlinks. No engine-native second credential.

**Design.** same document §6.
**Issue.** #268.

## D93. P1 Lance bulk writes and ticker index maintenance

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** Keys and indexes spelled below with a
> leading `deployment_id` no longer carry it; the rest of this entry is unchanged.

**Status:** superseded by D94. Retained as the historical contract for the
Lance implementation that D94 removes.

**Decision (2026-08-13; remumbered 2026-08-14).** P1 Lance writes and indexes
are maintained as a rebuildable projection (D8), not as a second spine.
Drafted as D91 while that number was still free; `main` assigned D91/D92 to
request-path metering and `remember login`, so this decision is **D93**:

1. **Bulk metadata.** `update_fact_metadata` batches matched-only
   `merge_insert` on `(deployment_id, kind, fact_id)`. Skip rows whose
   eligibility scalars already match Lance. Do not insert unmatched keys
   (would null vectors). Ensure facts join-key indexes before large merges.
   Writers must not call synchronous `optimize()` / `create_index` under
   `label_lock` or an embed/label lease.
2. **Three operations, one ticker (not three jobs, not a pipeline stage):**
   - compact — `table.optimize()` (fold unindexed tails into **existing**
     indexes).
   - retrain — `create_index(..., replace=True)` IVF/FTS.
   - ensure — create contracted indexes if missing or wrong type.
   Compact is not a retrain. Retrain is not on the read path. The ticker
   try-locks the table and chooses at most one op. Writers stay outside
   that lock (Lance allows concurrent writes).
3. **Discovery.** Writers bump `p1_lance_table_stats` after a **vector
   rewrite**. The ticker reads stats (probes Lance if stale). Backfill
   finalizer / admin call the same port under the same lock. Grain is
   physical `(lance_root, table)`.
4. **Heavy fires on durable amount of change**, not calendar-only. Table
   stats hold `changed_rows_since_heavy` and `change_mass_since_heavy`,
   incremented only when a **vector is rewritten**. Eligibility-only and
   skip-unchanged metadata do **not** count. Chunks are more sensitive
   (lower changed-row fraction and change-mass thresholds) than short-text
   facts/claims. `heavy_rebuild_min_hours` is an anti-thrash cap.
5. Under sustained high write rate, heavy is **best-effort**: rate-defer
   without burning attempts; conflict after a full train is one long
   `not_before`; escalate to durable `awaiting_operator` rather than silent
   thrash.

**Context.** BEAM-scale `label_relation` spent hours in per-row Lance
`update` after embeds finished (~7.9k facts → thousands of tiny fragments).
Inline `_maintain_indexed_tail` only called `optimize()` from process-local
counters and never scheduled IVF retrain. Official LanceDB OSS docs
(retrieved 2026-08-13): `optimize` = compaction + prune + incremental index
update, not full ANN retrain
([reindexing](https://docs.lancedb.com/indexing/reindexing)); each write
commits a fragment ([performance](https://docs.lancedb.com/performance)).
Dual design review (Claude + Codex, 2026-08-13, r1–r4) reached
APPROVE_WITH_NITS; trigger/change-mass rules were then made explicit.

**Consequences.** Compose gains `maintain-p1` (gates default off) as a
loop, not `worker --stage`. No `maintain_p1_index` ledger stage and no
reclaim/heartbeat. Vectors stay in Lance only; Postgres keeps stamps, text,
and the stats row. Content/embedding migration rebuild (`p1_batch_rebuild`)
remains a separate family.

**Ticker amendment (2026-08-14).** Ledger units were dropped after
implementation review showed reclaim/heartbeat/attempt fences exist only
because maintain was modeled as a D67 attempt. Analysis:
`plan/analysis/p1_lance_maintain_ticker_analysis.md`. Rejected path:
`plan/proposals/p1_lance_maintain_ledger_units.md`.

**Design.** `plan/designs/p1_lance_maintenance_design.md`.
**Analysis.** `plan/analysis/p1_lance_maintenance_analysis.md`.
**Companion rulebook.** `plan/analysis/lance_indexing_maintenance.md`.

**Rejected.** Per-row `table.update` loops; always-heavy “one proper job”;
calendar-only heavy; counting eligibility-only writes as change-mass;
process-local mutation counters as estate policy; vectors as a live second
copy in Postgres; claimed `maintain_p1_index` units / reclaim / heartbeat;
stopping writers during optimize/retrain; wiring maintain into per-version
readiness.

**Amends.** Clarifies D8 write/maintenance contracts for the Lance
projection. Does not amend D9 query path or D48 hydration.

## D94. P1 search is PostgreSQL-native

> **Partially superseded by [D157](#d157-postgresql-18-is-the-reference-server) (2026-11-14).**
> PostgreSQL 18 replaces every PostgreSQL 19 runtime/image requirement in
> this entry, including prerelease upgrade policy and the RC-only compiler
> workaround. Relational live graph, search and other contracts survive.
> References to PostgreSQL 19 below record historical decisions or measurements.

> **P3 registry clause superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Mutable P3 publication
> receipts replace immutable snapshot rows. D94's PostgreSQL-native P1 and other
> storage/search contracts remain unchanged.

> **Fact-writer concurrency amendment (2026-11-11).** Labeling and embedding
> reserve only bounded batches of pending fact IDs, ordered consistently,
> through provider I/O without an open database transaction. Overlapping jobs
> recheck durable checkpoints after waiting; unrelated facts in one project
> proceed concurrently. Conditional natural-row writes still reject changed
> or deleted inputs. The project-wide label mutex is removed, with no reuse
> generation or embedding rebuild. Contract and cutover:
> [PostgreSQL P1 §7.1](plan/designs/postgres_p1_search_projection_design.md#71-concurrent-fact-labeling-and-embedding);
> [analysis](plan/analysis/fact_label_concurrency_20261111.md).
>
> **D142 refinement (2026-10-21, proposed).** Ranking and authority
> confirmation stay in PostgreSQL but run as index-cursor nomination plus
> primary-key confirmation, continued until `k` eligible rows or a disclosed
> stop, in one read-only `REPEATABLE READ` ranked-read context instead of one
> statement; BM25 results are positive matches only; the image pins
> `pg_textsearch` 1.5.1 or later; index-driven execution requires the D142
> scaling and quality gates. Everything else below stands.
>
> **D98 amendment (2026-08-27).** PostgreSQL 19 replaces the PostgreSQL 18
> image baseline. P1 remains pgvector/pg_textsearch PostgreSQL state, while the
> former P2/deep-hydration split is replaced by live graph traversal in the
> same database; Ladybug is absent.

**Decision (2026-08-14; D98 image amendment 2026-08-27).** P1 moves from
LanceDB into PostgreSQL 19. Pgvector
with HNSW is the required semantic implementation, and pg_textsearch is the
required BM25 implementation for admitted claims/chunks lexical channels.
Built-in `ts_rank`/`ts_rank_cd` are not relabelled as BM25. Semantic and BM25
lists remain independent and fuse by RRF over stable IDs. LanceDB is removed;
it is not a fallback, optional backend, compatibility store, or dual-write
target.

P1 remains a logical, rebuildable retrieval plane, but it does not get a
generalized set of mirror tables. One private `chunk_search` sidecar stores the
normalized searchable chunk body and its current embedding because exact chunk
bodies remain object-store artifact slices. Claims, relations, observations,
and entities already have natural PostgreSQL text rows, so each stores one
current derived embedding on that row and indexes the existing text in place
where a lexical channel is admitted. Future media search follows its accepted
natural segment/representation row; D94 does not invent a `p1_media` table.

Search rows do not duplicate entity arrays, temporal state, lineage,
eligibility, or other filtering scalars. Every P1 result joins the normalized
invariant-bearing authority tables/views inside the ranked PostgreSQL statement
and transaction snapshot. Projection lag may cost recall, but an invalidated,
wrong-deployment, wrong-lineage, or temporally ineligible row cannot become
output. Query embeddings are still produced through the configured embedding
provider and passed to PostgreSQL; no LLM or in-database embedding generation
is added.

There is one active embedding per searchable record. An incompatible model,
dimension, or embedding-input-policy change makes the affected semantic channel
unready, rebuilds and verifies disposable state during maintenance, publishes
the new configuration, and discards temporary build state. Permanent dual
generations and mixed-generation reads are removed from the P1 contract.

**Context.** The Lance estate on `cc8cb23e` contains 2,496 lines of direct
adapter/maintenance production code plus 1,274 lines of dedicated tests before
query-bridge, backup, and cross-store recovery branches are counted. D93 needed
a 451-line ticker for Lance fragment and index maintenance. PostgreSQL now has
the complete minimum search stack. The deciding benefit is removal of an
independent consistency, maintenance, backup, and recovery boundary—not SQL
ergonomics or a benchmark claim.

**Consequences.** Ordinary DML maintains HNSW/BM25 entries; autovacuum and
standard PostgreSQL telemetry own routine cleanup. PostgreSQL 19, advanced
through the reviewed beta/RC/GA replace-and-restore gates, plus pinned pgvector
and pg_textsearch builds
becomes a reference/self-host image requirement. Search shares PostgreSQL CPU,
WAL, storage, backup volume, and failure blast radius. P1 stays derived and
private, outside `memory_v1`, and can be rebuilt from authority and immutable
artifacts.

There are no compatibility consumers. Implementation directly rebuilds P1,
switches the single supported runtime, and deletes all Lance dependencies,
adapters, configuration, maintenance state, migrations, backup paths, runtime
documentation, tests, fixtures, and data. It runs focused functional contract
checks, not dual writes, shadow reads, Lance parity, scale benchmarks, or paid
retrieval benchmarks.

**Design.** `plan/designs/postgres_p1_search_projection_design.md`.
**Analysis.** `plan/analysis/postgres_p1_search_projection_analysis.md`.
**Open, unchosen scale proposal.**
`design/proposals/pgvectorscale_default_index.md`.

**Rejected.** Keep D93 indefinitely; pgvector plus built-in FTS while calling
it BM25; IVFFlat as the default; install or benchmark DiskANN without a present
need; generalized P1 mirror tables; copied entity/filter scalars; permanent
dual embedding generations; ParadeDB's broader AGPL/commercial search surface;
an automatic row-count index switch; Lance/PostgreSQL dual writes; query-time
index builds; RLS.

**Supersedes/amends.** Supersedes D8's Lance placement and D93. Amends D9's
physical channels while preserving independent semantic/BM25 lists, RRF and
zero LLM calls. Amends D48 so P1 confirmation is an authority join in the same
PostgreSQL statement; live graph expansion shares PostgreSQL authority while
progressive evidence/source hydration remains. Amends D37 narrowly so
normalized current chunk search text may live in private `chunk_search` while
exact source documents/bodies remain in object storage. Amends D61's fixed
engine inventory by replacing LanceDB with pgvector and pg_textsearch. Amends
D80's permanent dual-generation P1 cutover with one active embedding and an
explicit unready/rebuild/publish maintenance procedure. Amends D63 by pinning
the reference Qwen/pgvector profile to 1,536 dimensions. Amends D23 by removing
`claims` from monthly partitioning so its in-row BM25 index has global corpus
statistics without a duplicated claim-search table.

## D95. Entity identity is the real-world referent

> **D167 amendment (2026-11-30).** T4 is a calibrated System One Jev `Choice`;
> a match needs profile evidence and a probability at least `t4_match_accept`,
> and recognition mints when unsure. The D100 bullet below ("preferring a
> compatible existing entity") is superseded. The D102 amendment below is
> amended too: replay starts "after a confident match or mint
> (`document-t0-v2`)", not "after one T4 match". Candidate-only global T0 and
> conservative T3 are unchanged. [D167](#d167-conservative-recognition-split-early-merge-late) contains the complete amendment.
>

> **D102 amendment (2026-08-31).** T0 remains candidate-only globally. After
> one T4 match, the exact canonical lemma may replay that entity within the
> same document through the bounded `document_entity_bindings` projection.
> D102 contains the complete boundary and lifecycle.
>
> **D100 amendment (2026-08-31).** T4 is one bounded, joint, match-biased
> binary selection call over the candidate set. It returns an existing
> candidate id or `new`; there is no frontier seat, confidence-routing branch,
> `insufficient_evidence`, or provisional mint in the current resolver
> generation. D100 contains the complete amendment.
>
> **D99 amendment (2026-08-28).** T4 is tri-state; only supported
> `different` creates a cannot-link or contributes to authoritative novelty.
> Insufficient evidence or truncated candidate/adjudication work may mint only
> a merge-eligible provisional fragment, followed by post-profile neighborhood
> convergence. Provider calls run outside the lemma-lock transaction with
> locked revalidation before commit. D99 contains the complete amendment.

**Decision (2026-08-26; T0 rule revised same day).** One `entity_id` per
real-world referent. Names generate **candidates**; they are not the
global verdict. **T0 never auto-merges globally.** Exact lemma match only **lists**
distinct active entity ids with that cleaned spelling (0, 1, or many).
Outside D102's later same-document exception, the verdict is T3 or T4:

- **T3** (embeddings of mention+claim vs candidate **profile**) may
  accept a repeat of a known person without an LLM — this is the scale
  path, not T0.
- **T4** when the profile is empty, fights the claim, or several exact
  candidates exist. D100 gives one configured simple model the bounded
  candidate set jointly. It selects one existing candidate or `new`, preferring
  a compatible existing entity unless evidence positively distinguishes a new
  referent.

A short `profile_summary` (plus salient observations) is evidence for
T3/T4, never the identity key. Job, city, and employer changes update
the profile, not the id. Relatedness is a **relation**. The golden-pair
harness must not treat lemma equality as an automatic match. There is
**no** common-name census and **no** “turn exact-T0 on when the corpus
is large” switch: a large store has more collisions; T3+profile is how
repeats stay cheap. Keeping pre-D95 exact-hit as a **manual,
default-off** flag is an unchosen proposal
(`design/proposals/optional-exact-t0-accept.md`); do not ship it in
WP-I.5. Its trigger, if ever, is a closed unique namespace — not
entity count.

**Context.** Exact-lemma merge at confidence 1.0 made father/son
impossible. A “distinctive lemma / common-name list” shortcut still
auto-merges the second `Jan` unless thousands of given names are
maintained, and enabling that shortcut on a large corpus is backwards.
Operator: a clean entity table is essential; T4 on *uncertain* identity
is acceptable; T4 on every repeat of James is not.

**Consequences.** Homonyms can reach T4. Repeats of a profiled entity
are embedding calls, not judges. First clash / empty profile pays T4.
Same-lemma races stay serialized by the lemma lock; the lock no longer
implies a single row. D22 must include same-name non-matches.

**Design.** `plan/designs/entity_identity_and_retrieval_design.md`
**Analysis.** `plan/analysis/entity_identity_and_retrieval_analysis.md`
**Sequencing.** `plan/plans/entity_identity_and_retrieval.md`
**Proposal (unchosen).** `design/proposals/optional-exact-t0-accept.md`

**Rejected.** T0 exact as always-verdict; T0 auto-merge for “distinctive”
names plus a given-name stoplist; enabling exact-T0 because the corpus
is large (birthday paradox; more collisions, not fewer); identity =
description; `(name, type)` unique key; entity-level `related[]`; T4
emitting mushy relatedness; T4 on every mention of a known person.
Optional exact-lemma auto-accept remains an **unchosen proposal**, not
a shipped switch.

**Amends.** Refines D17 (T0 meaning). Does not replace the T0–T4 ladder,
D20, or D21.

## D96. No entity types; profile is observation prose

> **P3 entity-path clause superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** P3 has no entity
> directories or entity-index publication. Entity identity, canonical types,
> profiles and retrieval contracts remain binding outside P3.

**Refined by D134.** When Claimify replaced a self-reference with the document's own name, the
one reference at that recorded span is not minted or resolved; the claim keeps the name as text. No entity type is introduced.

> **D98 amendment (2026-08-27).** Untyped entity identity and profile prose
> remain binding. The consequence below applies to live property-graph
> vertices, not P2 snapshot nodes; no graph generation is implied.

**Decision (2026-08-26; revised same day).** There are **no** entity
type classes. E3 emits **names** only. Mentions are a naming transcript
(string, claim, span) with no `emitted_type`. `entities.type`, hats,
`predicate_signatures`, and D18 domain/range as a write gate are
**out**. Dual-role facts (`works_for` with a person as object) persist
because both ends are ids.

What would have been “Company”, “bank”, “based in Italy” lives in
**observations** (D43) and in the **profile**. The profile is a cached
projection of the entity’s important observations (and salient
relations): `profile_summary` prose plus those statements passed to T4
and T3. It is not a classification and not the identity key. “List
banks” is fact/profile **text** retrieval. Facets, if ever added, are
derived from observations — they are not a return of `entities.type`.

Bare head nouns are not entities. Source surfaces become aliases.
~~`generic_identifier_guard` is populated in resolve.~~ **Superseded by
D103**: the guard, its writer, and its table are removed; nothing is
populated in resolve. D86 is **vacated** (nothing typed to reject).
Unknown predicates still follow D5.

**Context.** Required classes and first-mint type forked SAP, glued
homonyms’ D18 gates, and implied a Company twin of a person. Optional
M2M hats were considered as a middle path; they still duplicate facts
(“is a bank”) and do not help default retrieval. Operator chose
Hindsight-shaped untyped entities with profile text. Czech
law/judgments still get “list banks” via observations, not a Bank type.

**Consequences.** Extract prompt has no type list. Resolver thresholds
are not per-type (one measured curve, D22). Signature-reject paths
disappear; predicate vocabulary (D5) remains. Live property-graph vertices have no
type property. Extension packs that only shipped types are unused;
packs may still add predicates.

**Design / analysis / sequencing.** same as D95.

**Rejected.** Required extract class; first-mint type as law; M2M hats
on the id; hats on facts as a second vocabulary; `(name, type)` unique;
D18 pre-resolve; deleting mentions; dropping types *instead of* D95.

**Amends.** Withdraws D18 entity types and domain/range. Vacates D86.
Does not withdraw D5, D15’s **predicate** extend-never-fork, D43, or
D95.

## D97. Default retrieval is entity neighborhood plus fact text

**Decision (2026-08-26).** The ordinary question path does not require a
predicate (and there is no type filter). Resolve names to `entity_id`s; load
**observations and relations** for those ids; `neighborhood` with an
**empty** predicate list (already: every `RELATES` edge); match **fact
text** (`fact_label`, observation `statement`, claims). A predicate is an optional narrowing filter and, when used, may be
**any stored predicate** (governed or `other:`). There is no type
filter. Observations are not graph
neighbors. Callers must not be required to guess `other:traveled` vs
`visited`. Unlabeled `related_to` with no fact sentence is rejected as
the only edge shape (hairball). Clean neighborhoods (no filler nouns, no
duplicate-me) are part of the contract.

**Context.** `GraphQueries.neighborhood` already walks all relations when
`predicates` is empty; registry `parent_predicate=related_to` is not the
hop. Hindsight retrieves by fact text + shared entities; Graphiti walks
`RELATES_TO*` and searches the fact sentence. Retrieval that keys on
predicate vocabulary falls over on the D5 escape hatch.

**Consequences.** Assured context operations (D87) default to the same
shape. The changed public identities are `fact_context@2` and
`answer_context@2`; version 1 remains the pre-D97 historical contract, not an
alias. The LoCoMo protocol rolls from v14 to v15 with the descriptor/manifest
change. No new query-path LLM (D9). Graph hops still need an id, not a raw name.

**Design / analysis / sequencing.** same as D95.

**Rejected.** Require a predicate on every neighborhood; query-time
union of all types named X; collapse every edge to unlabeled
`related_to` without fact text.

**Amends.** Clarifies D9/D50/D87 defaults. Does not change zero-LLM
query path, envelope grain, or hydration (D48–D49).

## D98. The graph is live PostgreSQL 19 SQL/PGQ plus work-bounded frontier traversal

> **Partially superseded by [D157](#d157-postgresql-18-is-the-reference-server) (2026-11-14).**
> PostgreSQL 18 replaces every PostgreSQL 19 runtime/image requirement in
> this entry, including prerelease upgrade policy and the RC-only compiler
> workaround. Relational live graph, search and other contracts survive.
> References to PostgreSQL 19 below record historical decisions or measurements.

**Status:** amended by D157 (2026-11-14): PostgreSQL 18 is the reference
server. The 2026-11-06 RC 1 amendment had already replaced SQL/PGQ with
relational joins over the same live views; that query contract survives.

> **D142 amendment (2026-10-21, proposed).** The `pg_textsearch` 1.3.1 pin
> and its PG19 compatibility patch are replaced by upstream 1.5.1 or later,
> which supports PostgreSQL 19 and fills post-filtered top-k scans; no local
> patch is carried. The rest of D98 stands.
>
> **PostgreSQL 19 RC 1 amendment (2026-11-06, owner).** The reference image
> moves from Beta 3 to release candidate 1 (`postgres:19rc1-trixie`, pinned by
> digest), and to the final release when it ships. pg_textsearch v1.5.1 builds
> against the RC 1 headers only with `<limits.h>` force-included, a compiler
> flag rather than a source patch (`docker/README.md`).
>
> PostgreSQL 19 Beta 4 reverted SQL/PGQ
> ([release notes](https://www.postgresql.org/about/news/postgresql-19-beta-4-released-3386/)),
> so RC 1 has no `CREATE PROPERTY GRAPH` or `GRAPH_TABLE`. The graph stays
> live PostgreSQL over the same private node and edge views; only its query
> mechanism changes. The server-owned one-hop read becomes a static relational
> join over the `relations_current`/`relations_history` edge views, one branch
> per edge direction, after the same guard-first admission, and returns the
> same results (PG19's SQL/PGQ was a rewrite to those joins). The two property
> graphs, their DDL, grants, and catalog/ACL readiness checks are removed; the
> graph catalog check now verifies that the node and edge views exist, plus the
> helpers and roles as before. Migration `p9_44_0065` drops the property graphs
> from Beta 3 stores, and the earlier migrations no longer create them: RC 1
> cannot parse that DDL, and pre-GA storage is disposable and replayable, as
> below. RC 1 also changes the catalog version, so a Beta 3 store upgrades the
> engine on Beta 3 first (running `p9_44_0065`) and then moves its data to
> RC 1 with `pg_upgrade` or `pg_dump`/`pg_restore`. Public SQL/PGQ is no
> longer a deferred path: the reference server has no SQL/PGQ. The sentences
> below that make SQL/PGQ the one-hop mechanism or describe property graphs,
> the PG19 SQL/PGQ subset, and a PG19-capable public PGQ gate are superseded
> by this amendment; everything else in D98 stands.

**Decision (2026-08-27).** Move the reference runtime directly to the latest
PostgreSQL 19 prerelease, initially the exact Beta 3 image proven by the D98
experiment, and replace LadybugDB P2 with a live PostgreSQL graph in one cut.
`memory_v1.memory_current` and `memory_v1.memory_history` are SQL/PGQ property
graphs over the existing normalized authority views; they copy no graph rows.
Server-owned fixed one-hop patterns use `GRAPH_TABLE` in the cutover.
Each fixed operation first runs a static deployment/anchor-first relational
`budget + 1` guard in the same repeatable-read transaction; application control
flow sends `GRAPH_TABLE` only after admission, so dense-hub refusal never
depends on planner short-circuit behavior.
Two-hop and variable-depth neighborhoods and shortest paths use replacement
deployment-scoped, level-at-a-time frontier functions with hard expansion,
frontier, result, depth, temp, and time budgets. Predicate, valid-time, and
belief-time filters apply during every expansion.

Remove LadybugDB, Parquet graph export, graph objects/generations/manifests,
local downloads and reader swaps, P2 rebuild/readiness, public Cypher, and the
unproved global PageRank/k-core/WCC/Louvain/community products. Current graph
degree is computed from PostgreSQL relation adjacency. P1 search remains the
semantic/BM25 entry point; graph expansion starts from resolved ids and can
share the same MVCC snapshot with search and authority hydration. There is no
backward-compatible or dual-run path because there are no consumers.

Public arbitrary SQL/PGQ is not part of this cut. The current exhaustive
`pglast` 8.4 gate embeds PostgreSQL 18 grammar and rejects PGQ syntax.
Server-owned parameterized PGQ begins now; public PGQ waits for a PG19-capable
AST gate and a separate admission review. The documented PG19 subset is fixed
path concatenation, element patterns/predicates, label disjunction, property
references, `GRAPH_TABLE`, view-backed element tables, and property-graph
DDL/catalog/ACL support. It lacks quantified paths/edges, path variables,
TRAIL/SIMPLE/ACYCLIC and shortest/any-path modes, graph identity/topology
functions, and within-match aggregates, so SQL/PGQ alone is not the traversal
engine. The PostgreSQL 19 Beta 3 rewriter produced a deployment-wide plan for
the view-backed two-hop pattern under the required live/provenance semantics,
so the bounded frontier implementation owns depth two and above until a later
PostgreSQL release passes the same plan and latency gates.

**Context.** PostgreSQL already owns entities, relations, both temporal clocks,
merge redirects, evidence, and documents. Ladybug added a second operational
estate and recall lag mainly to serve shallow, entity-anchored queries. A
PostgreSQL 19 Beta 3 arm64 experiment proved property graphs over views, fixed-hop
temporal predicates, recursive eligible-subgraph shortest path, pgvector 0.8.6
HNSW, pg_partman 5.5.0, and pg_textsearch 1.3.1 BM25. pg_textsearch required a
small pinned PG19 compatibility patch and then passed all 71 upstream SQL
regression tests. Release still requires the same complete linux/amd64 and
linux/arm64 matrix, with amd64 blocking managed deployment. Pre-GA storage is
disposable/replayable; every beta/RC/GA image bump reruns the full capability,
migration, backup, and restore gates.

**Consequences.** Relation commits are visible to later graph statements
without build/publish lag, and graph metadata restores with PostgreSQL. Graph
reads now share authority/P1 CPU, memory, I/O, vacuum, and fault boundaries, so
the design requires a bounded graph pool/role, short statement/transaction
timeouts, read-only transactions, hard depth/result/byte clamps, cancellation,
tenant-first predicates, supporting indexes, and representative plan/concurrent
load gates. There is no graph-generation rollback; recovery is database
recovery plus replayable property-graph DDL. Hard forget has no graph artifact
inventory beyond PostgreSQL backups and bounded in-flight MVCC snapshots.
The obsolete six snapshot-export views are removed. SQL/PGQ element properties
carry only identities and traversal filters; fact labels, support/contradiction
counts, confidence, and provenance are hydrated from the public authority
views in the same repeatable-read transaction.

**Design.** `plan/designs/p2_graph_design.md`.

**Analysis.** `plan/analysis/postgres19_sqlpgq_live_graph_analysis.md`.

**Sequencing.** `plan/plans/postgres19_sqlpgq_live_graph.md`.

**Design review.** Round-one Claude Opus and Antigravity findings and their
dispositions are recorded in
`design/reviews/postgres19_live_graph_design_review_round1.md`; final approval
and the subsequent behavior-level dispositions are recorded in
`design/reviews/postgres19_live_graph_design_review_round2.md`.

**Rejected.** Retain Ladybug for Cypher/analytics; SQL/PGQ alone; recursive SQL
alone; Apache AGE label-table duplication; pgGraph CSR generations; closure
tables; unbounded generated joins; parser bypass; permanent dual run; waiting
for PostgreSQL 19 GA despite having no irreplaceable user database.

**Supersedes/amends.** Supersedes D6, D7's graph-specific rebuild contract,
D10, D11, D13, D16, D72, and the Ladybug-specific parts of D44, D69, D70, D73,
D79, and D82. Amends the community-specific parts of D45/D47; the graph/restore
parts of D74; the benchmark/query-surface parts of D78/D83/D85/D89; and
D9/D48/D49/D50/D61/D87/D94/D96 so graph
expansion is live PostgreSQL execution rather than P2 hydration while
preserving zero-LLM retrieval, authority confirmation, evidence hydration,
bounded and truncation-honest results, and PostgreSQL-native P1. D82's default-deny public
query principle remains; only its public Cypher surface is removed.

## D99. Identity uncertainty is provisional and converges after profile publication

> **Partially superseded by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30).** Profile publication no longer nominates
> neighborhoods to the clusterer; it records a changed active entity in a needs-check set
> drained by a periodic Jev-decided job. Superseded here: the "production convergence
> boundary" paragraph (nomination, HAC fail-closed calibration rule, proposal identity over
> sorted live roots and cluster fingerprint), the proposal-only lock/coalescing paragraph,
> and the benchmark rule that `auto_merge_enabled` stays false (the D166 LoCoMo protocol runs
> with auto-merge on and settles identity before answering; human proposal acceptance
> remains forbidden). Still binding: exclusion basis/effectiveness and retirement,
> resolver snapshot/revalidation, T3 diagnostics, fail-closed profile contention and the
> answer-loop guard.

> **[D167](#d167-conservative-recognition-split-early-merge-late) partial supersession (2026-11-30).** Recognition writes no automatic
> `resolution_exclusions` row for any outcome, so "only `different` writes an
> automatic cannot-link" no longer produces new rows; existing rows keep their
> status. Uncertain recognition mints an ordinary entity (not a provisional
> one) for D166 convergence.

> **Refined by [D164](#d164-batch-converging-profile-refresh-and-index-neighborhood-gather) (2026-11-28).**
> Multi-entity profile refresh prepares all pending targets in 64-entity batched
> transactions (preserving fail-closed clearing before any provider call) and then
> embeds, revalidates, and commits per 64-text batch; neighborhood convergence uses
> GIN-indexed batched gather and attestation (with matching partial salience indexes
> on plain tables `observations` and `relations` built and swapped concurrently to
> replace the stale `p9_16_0037` indexes). All D99 fail-closed, lock-order,
> coalescing, and convergence invariants remain binding.

> **D151 partial supersession (2026-11-10).** Resolver matches now commit
> against their recorded evidence after source/canonical-target checks;
> new-entity decisions recheck bounded identity memberships separately.
> Whole-profile and peer-anchor equality no longer invalidate completed matches.
> T0's initial anchor validation, binary T4, completeness audit, provider work
> outside transactions and exact profile-vector revalidation remain in force.


> **D100 amendment (2026-08-31).** D100 supersedes D99's tri-state T4,
> pairwise small→frontier ladder, provisional mint authority, and
> insufficient-evidence diagnostics. D99's candidate completeness audit,
> snapshot/unlocked-provider/locked-revalidation, T3 diagnostics, profile
> convergence, reversible merge, and nonblocking proposal contracts remain
> binding. This entry remains the historical rationale and lock/convergence
> authority for those preserved contracts.

**Decision (2026-08-28).** Amend D95 so T4 returns exactly three evidentiary
outcomes: `same`, positively supported `different`, and
`insufficient_evidence`. Only `different` writes an automatic
`resolution_exclusions` cannot-link. Candidate generation and T4 adjudication
retain their strict work limits, but both report completeness. A checked prefix
that found no match cannot prove that an unchecked candidate is absent.

Here `complete` means **not truncated by the configured result limit**; it does
not claim perfect T1/T2 blocking recall. An authoritative cascade outcome means
that no candidate was surfaced by an untruncated blocking pass and every
surfaced candidate received supported `different`, not that the real world was
searched exhaustively.

When relations or observations require an endpoint before identity is decidable,
the resolver may mint an active, merge-eligible **provisional fragment**. The
append-only resolution decision records `identity_authority=provisional`, the
candidate completeness/adjudication counts, the bounded candidate/verdict audit,
and one deterministic T3 outcome reason. It writes no exclusion for an
insufficient or unchecked candidate. An authoritative same-lemma novelty mint
requires an untruncated candidate set and supported `different` verdicts for
every surfaced candidate, within the configured blocking recall ceiling.

Publishing a current profile after relation evidence, or after the D88/D90
entity observation flush that opens only when every claim in that document
version has finished normalization (the claim-normalize barrier), nominates the
refreshed entity's distinct alias lemmas to D21's existing bounded
neighborhood clusterer. This is the production convergence boundary. Missing or
stale profiles remain ambiguity. Automatic clustering stays fail-closed without
an accepted D22 calibration; configured reversible small merges remain allowed,
and the existing blast-radius guard routes large components to one deduplicated
human review proposal. Proposal identity is deterministic over deployment,
sorted live roots, and cluster-configuration fingerprint. Exact replay
deduplicates; changed membership inserts a replacement and auto-resolves only
overlapping pending proposals, never resolved history. Human-confirmed and positively supported difference
edges remain hard cannot-links. The migration marks pre-D99 automatic binary
rows as ineffective `legacy_binary` audit records; human rows remain effective.
A new supported-different or human decision can revalidate the canonical pair,
and a later superseding decision can retire it while retaining decision ids.

The normalized-lemma PostgreSQL advisory lock continues to serialize identity
writes, but T3 embeddings and T4 generation no longer run inside its transaction.
The resolver snapshots and fingerprints the bounded candidates/profiles under a
short lock, calls providers unlocked, then reacquires the lock and reconstructs
the snapshot before commit. Changed state discards and meters the stale result
and retries a bounded number of times. Exhaustion is a typed retryable contention
failure; stale authority never commits. This follows the profile refresher's
existing optimistic revalidation pattern.

Every final resolution decision records why T3 accepted, evaluated without
accepting, or could not run: `accepted`, `below_threshold`,
`multiple_candidates`, `profile_missing`, `profile_stale`,
`embedding_missing_or_wrong_generation`, or `embedding_hash_mismatch`. The
fixed vocabulary is safe for aggregate metrics; entity identifiers and names
remain audit fields and are forbidden as metric labels. D95's several-candidate
route still goes to T4. A unique-top/margin T3 policy requires a separate D22
curve and explicit D95 amendment.

For benchmark agents, an ambiguous `resolve_entity` response remains explicit
and never becomes a silent guess, but identity metadata alone cannot justify
terminal `Unknown`. The LoCoMo answer loop enforces at least one bounded
testimony/fact/combined-context attempt first. The existing accounted
invalid-completion retry already covers malformed structured reader output and
is not duplicated.

The ordinary v16 benchmark keeps `auto_merge_enabled=false` and performs no
human proposal acceptance before scoring. This prevents gold-informed operator
action from becoming a hidden answer tool. Unattended fragmentation may persist
until a proposal is accepted; v16 records proposal/member/blast diagnostics and
tests content fallback separately from any later review experiment.

Proposal-only convergence is nonblocking and coalescing. A normalized lemma has
at most one active proposal nomination; if another nomination owns that lemma
or any member evidence lock is busy, the redundant pass ends without waiting.
Later current-profile publication nominates the neighborhood again. A pass that
may auto-merge retains the global blocking neighborhood lock plus exclusive
identity-epoch and blocking member-evidence locks. Report generation cannot
justify holding hundreds of entity locks while it waits behind one slow
observation/provider transaction; identity mutation still requires the stronger
serialization.

**Context.** A fresh v0.6.0 LoCoMo `conv-26` run created 19 active exact-name
Caroline entities and four Melanie entities. T3 made zero of 1,089 decisions.
All 87 exclusions were automatic; 58 separated Caroline fragments. The second
Caroline arrived 109 ms after the first and received a high-confidence T4
non-match whose rationale said identity could not be established because no
profile existed. Candidate loading stopped at ten and T4 at three, yet three
rejections could mint another entity. Every fragment eventually had a current
profile; no production caller invoked neighborhood clustering, no merge event
ran, and the earlier exclusions would have blocked repair. One normalization
item also timed out while provider latency extended the lemma-lock transaction.

**Consequences.** Under-merging remains safer than false merging, but it is now
explicit and repairable instead of becoming false negative authority. Ingestion
continues through thin evidence. Resolution decisions grow by bounded diagnostic
JSON only; there is no second entity registry or provisional status table.
`resolution_exclusions` gains explicit basis/effectiveness and logical
support/retirement decision pointers so clustering can distinguish authority.
Provider calls may be wasted on a revalidation conflict, but their spend remains
metered and the bounded retry prevents livelock. Convergence adds coalesced local
profile-publication work and review proposals, never a deployment-wide sweep.
Merge and unmerge remain append-only, reversible PostgreSQL redirects and are
visible to the live graph after commit. With fail-closed auto merge, an
unattended run can remain fragmented until an operator accepts a proposal; D99
makes that state diagnosable and non-poisoning rather than claiming silent
convergence.

Operationally, T3 outcome counts, provisional-mint count, incomplete-search
count, convergence reports, proposal deduplication, and resolver-revalidation
retries become required health evidence. Ordinary drain must finish without
manual worker serialization in the deterministic acceptance workload. A
profile snapshot that reaches its bounded PostgreSQL statement timeout while
waiting specifically on an advisory identity/evidence lock is typed as
`ProfileRefreshContendedError`, not a generic database failure. Evidence
workers have already committed the authoritative fact change and may complete
without replaying paid work; the disposable profile remains fail-closed until
a later evidence mutation refreshes it. Synchronous repair callers may
propagate and retry that typed outcome. Other SQL timeouts and database errors
remain failures. A convergence failure leaves already-durable facts and
profiles intact and retries idempotently; it does not roll them back.

**Rejected.** Keep binary T4 and tune the prompt/confidence; restore exact-name
auto-merge; remove work limits; treat a bounded prefix as exhaustive; park
ingestion until identity is certain; globally re-cluster the deployment; enable
uncalibrated automatic merge; discard all legacy exclusions without
retaining their audit, or keep legacy binary rows effective without new
evidence; increase lock timeout; silently choose one ambiguous retrieval
candidate; add a second malformed-answer retry subsystem.

**Design.** `plan/designs/entity_identity_and_retrieval_design.md` §3 and §7;
`plan/designs/registries_design.md` §3 and §6.

**Analysis.**
`plan/analysis/entity_resolution_uncertainty_and_convergence.md` and
`plan/analysis/d99_proposal_convergence_lock_convoy.md`.

**Issue.** #319.

**Amends.** D95's binary T4, unconditional T4 non-match mint/exclusion, and
lemma-lock consequence; D21's incremental clustering lifecycle; D22's per-tier
diagnostics; D24 proposal idempotency; D78's benchmark-agent `Unknown` guard.
Preserves D20 registry self-containment, D95's no exact-name auto-merge rule,
D97's explicit ambiguity and zero-LLM engine query path, and D98's live graph.

## D100. T4 is one binary, match-biased candidate-selection call

> **Note (2026-11-30).** The "bounded convergence nomination" and convergence contracts
> this entry preserves from D99 are replaced by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log); D166 leaves D100's recognition
> contract unchanged, and D167 (next note) supersedes it in part.

> **Superseded in part by [D167](#d167-conservative-recognition-split-early-merge-late) (2026-11-30).** T4 is now a calibrated System
> One Jev `Choice` that matches only above `t4_match_accept` and only a
> candidate with profile evidence; otherwise it mints. Superseded here: the
> configured generative simple-model seat, the match bias ("compatible facts
> favor match ... `new` requires positive evidence"), the first-candidate tie
> rule, and `supported_different` exclusions on `new`. Still binding: one call
> over the whole bounded candidate snapshot, no frontier seat, no confidence
> routing to another model, no provisional status, the completeness audit,
> D99/D151 snapshot and commit checks, and readable historical rows.

> **D151 partial supersession (2026-11-10).** Resolver matches now commit
> against their recorded evidence after source/canonical-target checks;
> new-entity decisions recheck bounded identity memberships separately.
> Whole-profile and peer-anchor equality no longer invalidate completed matches.
> T0's initial anchor validation, binary T4, completeness audit, provider work
> outside transactions and exact profile-vector revalidation remain in force.


**Contract enforcement, 2026-11-06:** the provider response schema enumerates
the exact supplied candidate IDs plus null, and local parsing validates the
same set. `new` still requires null. Invalid matches never implicitly create
an entity. This enforces the existing closed-choice contract without changing
accepted decision semantics or paid reuse keys. See the
[analysis](plan/analysis/closed-decisions-and-availability-backup-20261106.md).

> **D102 amendment (2026-08-31).** A T4 match may establish the bounded
> same-document exact-name binding used by later T0 replays. Global T0 and the
> binary T4 contract below remain unchanged; D102 owns the exception.

**Decision (2026-08-31).** Amend D95 and D99 so the identity residue reaches
exactly one T4 call on the configured simple model. T4 sees the incoming
canonical name and claim plus every candidate in the bounded resolver snapshot
in deterministic T3-relevance order. Each candidate includes canonical name,
source aliases, current profile description, current salient facts, and its T3
score or gate. Candidate, distinct-alias, and profile-fact limits bound the
prompt; the resolver never dumps an unbounded entity history.

T4 returns exactly one existing `candidate_id` or `new`, with a rationale. It
has no `insufficient_evidence` result, confidence-routing branch, or frontier
model. Compatible facts favor `match`; missing overlap and different topics do
not prove distinct identity. `new` requires positive evidence that the incoming
referent differs from every supplied candidate. If several candidates remain
compatible, the prompt selects the first candidate in the deterministic
relevance order. This is an intentional error-policy change: ambiguity is
resolved toward reuse, accepting greater false-merge risk to stop uncertainty
from growing the active registry one entity per mention.

T0–T2 remain bounded candidate generators and T0 does not become an exact-name
verdict. Conservative T3 remains unchanged: it may accept only one current,
sufficiently strong candidate. A candidate-free complete block still mints
without T4. A T4 `new` result creates an ordinary authoritative entity and may
write supported-different exclusions only for candidates actually supplied to
the joint decision. Search completeness remains audit evidence rather than a
third runtime outcome.

The append-only decision records candidate order, completeness, T3 scores and
gates, selected candidate or `new`, rationale, model, and resolver generation.
Historical D99 tri-state/provisional feature shapes remain readable and are
never rewritten. `T4_small` remains the method for the configured simple-model
seat; `resolver_version` and features distinguish old pairwise rows from the
current joint call. `T4_frontier` remains a historical enum value. The current
generation stops writing `identity_authority=provisional`.

D99's normalized-lemma serialization, snapshot → unlocked provider call →
locked revalidation, bounded contention retry, fixed T3 diagnostics, current-
profile refresh, bounded convergence nomination, reversible redirects,
cannot-link retirement, and review guards remain binding. Provider or schema
failure stays visible and never silently becomes `new` or a candidate match.

The ordinary LoCoMo protocol advances from Full-v16 to Full-v17 because the
resolver prompt, output schema, provider-call count, and decision behavior
change. It retains the dataset, models, answer/judge budgets, tool surface,
content-before-`Unknown` guard, and no-human-review scoring rule. File/source
attribution is explicitly outside D100; an independent attribution contract
may later supply additional evidence without changing this binary result.

**Context.** The completed v0.7.3 `conv-26` run drained successfully but
created 610 active entities, including 313 named Caroline and 268 named
Melanie. Of 1,005 decisions, T3 accepted none and 581 T4-small decisions minted
provisional fragments from `insufficient_evidence`; 942 candidate searches
were incomplete. The small model frequently compared compatible but
topically different facts one candidate at a time. Profile convergence later
formed only small semantic components and could not reconstruct the two known
participants. D99 made uncertainty safe and auditable, but its operational
choice remained divergent.

**Consequences.** T4 provider spend is at most one generation call per residue
decision. Prompt size grows from one candidate to the bounded candidate set,
but the call can compare candidates directly. The registry should fragment far
less on compatible same-name evidence. False merges become the principal risk;
father/son and same-name-colleague canaries therefore remain hard D22 release
gates. Decision history and merge redirects remain reversible. No second
identity state, unresolved store, frontier seat, or file-attribution dependency
is introduced.

**Rejected.** Keep D99 unchanged; increase candidate or T4-call limits; retain
tri-state plus a second unresolved serving path; keep pairwise small→frontier
adjudication; use a binary but neutrally prompted model; restore exact-name T0
acceptance; include unbounded fact history; couple this decision to file
attribution.

**Design.** `plan/designs/entity_identity_and_retrieval_design.md` §3;
`plan/designs/registries_design.md` §3;
`plan/designs/postgres_schema_design.md` identity decision schema;
`plan/designs/locomo_benchmark_design.md` Full-v17 protocol.

**Analysis.** `plan/analysis/binary_match_biased_t4.md`.

**Sequencing.** `plan/plans/entity_identity_and_retrieval.md` WP-I.9.

**Supersedes/amends.** Supersedes D99's tri-state outcome, provisional-mint
authority, pairwise T4 candidate calls, confidence floor, and frontier seat.
Amends D95's T4 residue while preserving T0 candidate-only and conservative
T3. Preserves D99's completeness audit, lock/revalidation, diagnostics,
convergence and recovery contracts; D20 registry self-containment; D21/D24
reversibility/review; D97 retrieval; and D98 live graph behavior.

## D101. Ingest attribution is a typed principal at version grain

**Decision (2026-08-31).** The engine records **who created** a document
version as a typed principal: `ingest_principals(kind ∈ user |
api_credential | service, external_ref)` referenced by
`document_versions.ingested_by_principal_id`. Attribution is
**creation-scoped and immutable** — only a newly created version records a
principal, so D55's identical-bytes no-op can never let a later submitter
rewrite it. The pair travels in `X-Ingest-Principal-*` **headers, never the
query string**, because `external_ref` is erasable PII and a URL is copied
into access logs, proxies and traces. It is honoured **only** when the
composing profile sets `trusted_principal_source` and, where API authentication
is configured, the presenting credential carries full `write` authority.
Untrusted attribution is **ignored, not rejected** — nothing forged is recorded
either way, so a refusal would buy no safety while letting a metadata concern
fail a real upload. `external_ref` is constrained to printable ASCII because
the header transport cannot carry more, making that an explicit 422 rather
than an encoding crash. Deleting a principal
nulls attribution (`ON DELETE SET NULL`) and never destroys the version.
`IngestedVersion` is unchanged and the `ingested_by` keyword is omitted
when absent, so old clients and old `IngestPort` implementations keep
working. Migration `p9_21_0042` is a **single atomic transaction** (enum, table,
nullable column, `NOT VALID` FK) and adds **no index**. The FK is not
validated in-migration because a validated `ADD CONSTRAINT` scans the
table under a write-blocking lock whose duration grows with row count.
`NOT VALID` is scan-free — though still a brief write-blocking DDL lock
held to commit, not lock-free — and skips only pre-existing rows — which are all `NULL` here, since the column is added
by the same migration — and still enforces every subsequent write. nothing reads by principal, so
a partial index would be write cost for a query this slice does not have,
and the earlier concurrent-build phasing was both unresumable across
Alembic's autocommit boundary and impossible to pre-build by hand before
the column existed. The later "documents by principal" operation adds the
index in its own revision.

**Amendment (2026-09-03, ingest attribution authority).** Where API
authentication is configured, trusted attribution additionally requires full
`write` authority. The unscoped shared secret remains unrestricted; narrow
signed scopes cannot assert an immutable principal and their attribution
headers are ignored.

**Why.** D50 makes content-level authorization and per-user scoping
library non-goals; that is about **authorization**. Attribution is a
provenance fact, changes no read path, and is the one thing only the
ingesting caller knows. A credential is not the person who minted it, so
the kind is stored and never inferred — wrong attribution is the failure
this decision exists to prevent.

**Consequences.** Erasure here is **row deletion, not a D74-grade
forget**: there is no portable manifest, barrier, residual verification or
restore replay for principals, so this must not be offered as an erasure
guarantee until the follow-up person-grain forget target lands. A full-write
caller within a trusted perimeter still asserts the principal. Narrow
credentials never turn their own subject into attribution implicitly, because
that would conflate the credential holder with the immutable creator claim.
Operators must apply the migration and start the new runtime **before** any
client forwards attribution — an older engine accepts the upload, creates an
unattributed version, and D55 then prevents a retry from repairing it.

**Rejected.** No principal; an opaque string without a kind; inferring a
person from a credential; the principal in the query string; accepting
attribution from any caller; adding the principal id to `IngestedVersion`
(breaks `extra="forbid"` clients and cannot be truthful on the no-op); and
a full participant/assertion model now (needs a resolver contract and an
assertion-grain forget target first).

**Design.** `plan/designs/ingest_principal_design.md`.

**Amends.** Extends D50's scope statement to distinguish attribution from
authorization. Does not change D55 versioning, D74 forget, D95/D99/D100
identity, or any retrieval contract.

## D102. Exact T0 may replay a T4 match inside one document

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** Keys and indexes spelled below with a
> leading `deployment_id` no longer carry it; the rest of this entry is unchanged.

> **Superseded in part by [D176](#d176-remove-t3-auto-accept-in-entity-recognition-decision-api-only-matching) (2026-12-09).**
> T3 auto-accept (`t3_accept` / `t3_accepts()` / `t3_match`) is removed. Every
> candidate snapshot that reaches inference under D171 is decided by one
> provenance-aware Jev T4 call, with T3 embeddings used strictly for candidate
> ranking (`t3_outcome = "scored"` for a scored sole candidate; `"accepted"`
> and `"below_threshold"` remain historical). Historical `t3_match` rows stay
> valid anchor producers in `document_bindings.py`. The resolver generation is
> `resolver-2026.12d`. Everything else in this entry stands.

> **Superseded in part by [D171](#d171-one-entity-per-document-and-name) (2026-12-07).**
> Three clauses below no longer hold. A second same-name entity in a document
> no longer sends later mentions to "the ordinary global T0-candidate → T3/T4
> cascade": the mention is placed on one of the document's entities and never
> mints. "Merge status filters inactive rows" is replaced: a merged entity's
> row counts as its live survivor, so replay reads the distinct live roots of
> the counted rows. Replay also no longer requires a valid source decision;
> it cites one only when there is one. Still binding: the key, the bounded
> projection, exact-lemma equality, the generation gate and the
> archive/forget/rebuild lifecycle.

> **Superseded in part by [D167](#d167-conservative-recognition-split-early-merge-late) (2026-11-30).** The anchor rule changes: under
> the `document-t0-v2` contract the first decision for a name in a document
> anchors when it is a D167 confident match (T3, or T4 at the threshold) or a
> mint. "Only a `T4_small` match anchors; T0 mints, T3 matches and T4 `new` do
> not" is superseded, and `document-t0-v1` sources no longer authorize replay.
> Binding rows gain `recorded_contract`; only v2 and explicit rows replay or
> conflict, and v1 rows are kept as membership history. Still
> binding: the key, the bounded projection, conflict rows, the generation gate,
> archive/forget/rebuild lifecycle and the accepted same-document risk.

> **D151 partial supersession (2026-11-10).** Resolver matches now commit
> against their recorded evidence after source/canonical-target checks;
> new-entity decisions recheck bounded identity memberships separately.
> Whole-profile and peer-anchor equality no longer invalidate completed matches.
> T0's initial anchor validation, binary T4, completeness audit, provider work
> outside transactions and exact profile-vector revalidation remain in force.


**Decision (2026-08-31).** Keep T0 candidate-only across the entity registry,
but add one narrow exact-name verdict. After a current, non-superseded
`T4_small` decision matches an existing active entity, later occurrences with
the same `normalized_lemma(reference.name)` in the same catalog `doc_id` may
reuse that entity as T0 without an embedding or generation call. The key is
`(deployment_id, doc_id, normalized canonical name)`. A different document
never inherits it; later versions in the same document lineage may.

Every D102 resolver decision records `document-t0-v1`, `doc_id`, and canonical
lemma in its existing JSON features and transactionally upserts one
`document_entity_bindings` membership row keyed by deployment, document,
canonical lemma, and entity. Only a T4 `match` stores its decision id and
`decided_at` partition coordinate as the anchor source; the feature contract,
not the resolver generation string, defines compatibility across later
releases. T0 mints/replays, T3 matches, and T4 `new` create membership but do
not authorize one.

Replay requires exactly one active binding row and a source pair that still
identifies a current, non-new `T4_small` match. A prior T4 `new`, human
re-decision, or other decision for a second same-name entity creates a durable
conflict row and uses the ordinary global T0-candidate → T3/T4 cascade. A
superseded membership row is retained conservatively; it may cost the shortcut
but cannot cause a false replay. Candidates seen only in other documents do
not conflict. T1 trigram and T2 phonetic reachability remain candidate
generation only. Source-surface equality is not enough.

Human re-decision and unmerge-restore paths use the same binding writer before
exposing a changed mention membership. Merge status filters inactive rows.
Normal deletion of either a version or a lineage clears all bindings for its
`doc_id` under the deletion admission barrier; any surviving or reingested
version must earn a new T4 anchor rather than reuse deleted evidence.

The binding table is a derived bounded access path, not identity authority.
The append-only source decision is validated on every replay using its full
partition key. An anchor hit commits in the first normalized-lemma-locked
transaction. Provider paths include binding/conflict state in their optimistic
snapshot and revalidate it under that lock. A T4 match or conflict committed
during a peer provider call invalidates the peer snapshot; its bounded retry
can use T0 or the ordinary cascade. Provider latency never holds a database
transaction.

`deployments.document_binding_generation` gates use. New empty deployments
bootstrap `document-t0-v1`; migrated deployments remain unset and use the
ordinary cascade until setup rebuilds and verifies bindings in bounded pages.
D102 decisions rebuild exactly from their feature coordinates. Pre-D102 rows
expand the entity's canonical aliases in each document conservatively; extra
rows only disable replay. Clearing the generation disables the shortcut during
repair. D74 deletes and residual-verifies every binding for the forgotten
document.

Every replay writes the ordinary mention and an append-only `T0` decision with
the document id, canonical lemma, anchor contract, and source T4 decision id.
The binding upsert is in that transaction; hard forget and source supersession
remain fail-closed through the explicit projection lifecycle above.

**Context.** A retained v0.8.1 D100 `conv-26` store had 983 committed T4
decisions and 1,015 paid T4 attempts. Grouping by document and canonical name
showed that 925 committed T4 decisions (94%) occurred after the first T4 in
their group. The estimated gross saving was about $0.22–$0.24 of a $3.431599
processing run. This is diagnostic evidence, not a promised corpus-wide rate.

**Consequences.** Repeated exact names inside a document become cheaper and
deterministic after one T4 match. The first T4 remains the quality boundary: a
wrong match can be replayed, and a not-yet-recorded second same-named person
within one document can be over-merged after the anchor exists. Already
recorded same-name splits disable replay. That deliberate local-consistency trade
does not justify fuzzy acceptance. A future extractor-supplied source-local
entity id may replace name equality for that hard case. The bounded binding
lookup adds one small transactional write per decision and explicit
setup/forget/recovery work.

D102 amends D22's same-lemma negative gate. Cross-document homonyms and
same-document homonyms whose conflict rows already exist remain zero-false-
merge release gates. A second, not-yet-recorded same-name person appearing
after an anchor is the explicit D102 risk diagnostic and is reported rather
than made an impossible blocking expectation.

The resolver and normalizer component generations roll. The ordinary LoCoMo
protocol advances from Full-v17 to Full-v18 because resolution decisions and
provider-call counts change. Public readiness exposes the binding generation;
Full-v18 fingerprints and requires exact `document-t0-v1`, so an unready
deployment cannot be mislabeled v18. No paid run is authorized by this
decision.

**Rejected.** Keep paying T4 for every exact repeat; restore global exact-name
T0; enable document-local T1/T2; use process memory as authority; run an
unbounded partitioned-history join under the lemma lock; couple the change to
the parallel file-attribution work.

**Design.** `plan/designs/entity_identity_and_retrieval_design.md` §3.1.2;
`plan/designs/registries_design.md` §3;
`plan/designs/postgres_schema_design.md` entity decision bindings;
`plan/designs/locomo_benchmark_design.md` Full-v18 protocol.

**Analysis.** `plan/analysis/document_local_t0_anchor.md`.

**Sequencing.** `plan/plans/entity_identity_and_retrieval.md` WP-I.10.

**Amends.** Narrows D95/D100's “T0 never auto-merges” rule only after a
same-document T4 match and refines D22's same-name-negative gate as described
above. Preserves D20 registry self-containment, D99 snapshot/revalidation and
recovery, D100 binary T4, D55 document lineage, D74 forget, and D97/D98
retrieval behavior. File attribution remains outside D102.

## D103. No blocking-stage demotion for shared names (removes the generic-identifier guard)

**Decision.** The `generic_identifier_guard` table, its per-resolve writer,
and the `is_downweighted` blocking input are **removed** (migration
`p9_22_0043`). Fuzzy blocking now ranks by match score, then by how closely
the entity's own canonical name resembles the query, then by age, then by
`entity_id` — the same age-then-id convention `_T0_CANDIDATES` and the
clusterer already use. Canonical-similarity ties are ordered by row creation
time, with `entity_id` as the final deterministic tiebreak; rows written in
one transaction share `now()`, so that last key still decides more often than
"oldest first" suggests. This generation is stamped `resolver-2026.08f`; D22 curves
measured under `08e` are not comparable:

```sql
ORDER BY coalesce(t1.score, 0.0) DESC,
         similarity(entities.normalized_name, :lemma) DESC,
         entities.created_at,
         entities.entity_id
```

A name shared by several entities is a normal, adjudicable signal, not a
weaker one. D21's promiscuous-signal concern is served by the mechanisms
that decide identity — T3 profile evidence, T4 (D100), `resolution_exclusions`
cannot-link edges, and D95's rule that T0 never auto-merges — not by
demoting candidates before anything looks at them.

**Why.** As built, `is_downweighted` was the **primary** blocking sort key,
ahead of score: a 0.95 trigram hit on a shared name ranked below a 0.31 hit
on an unshared one and could be truncated out by `blocking_limit`. The floor
was 2, while D21 said "suddenly links **many**". Worse, the counter counted
**entity rows, not people** — D95 has the resolver deliberately mint a second
row for one real person pending adjudication, and the guard read its own
conservatism as proof the name was generic. Both the "one person recorded
twice" and "two unrelated people" cases were flagged, and flagging demoted
exactly the candidates T3/T4 needed. The flag was never *adjudication evidence*: it
lived only in `ORDER BY`, never on `ResolutionCandidate`, never in decision
features, never seen by T3 or T4. That is a claim about what T3/T4 were
shown, **not** a claim that it changed nothing — it did. Blocking order
decides which candidates survive truncation to `blocking_limit`, and T4's
prompt tells the model to prefer the first candidate in the supplied
relevance order, so the flag could and did influence authoritative D100
verdicts. Removing it is therefore a behaviour change, argued on the merits
above, not a no-op cleanup.

**Consequences.** Candidate order no longer collapses to a random UUID the
moment every candidate matches through the same lemma. `entities.created_at`
sits ahead of `entity_id`, so a tie on canonical-name similarity resolves to
"oldest first" — the same convention T0 already uses. Row identity remains
the FINAL key and still decides when timestamps also tie, which is routine
for rows written in one transaction, since `now()` is transaction-stable. Two ordering
proofs passed 12–15 consecutive runs with freshly minted UUIDs.

**It is not free.** `similarity(entities.normalized_name, :lemma)` is
computed over the filtered candidate set and the GIN trigram index does not
serve an `ORDER BY`. On a deliberately pathological shape — 100,000 active
entities all sharing one fuzzy alias — three independent runs measured
**+3.3%, +12.5% and +31%** warm-median (e.g. 455 ms → 512 ms). The direction
is consistent and the magnitude is not: it is CPU and sort work on an
already-degenerate query, so it moves with machine and cache state. Treat
"a real but modest regression concentrated in the overflow case" as the
claim, not any single figure. No new scan node appears. This is accepted because that shape is already a degenerate case, and
because the key is what rescues the correct referent from truncation (see
the overflow canary in `test_resolver.py`).

**Operator action.** The generation bump to `resolver-2026.08f` is not
cosmetic. D22 acceptance curves live on the `resolver_versions` row keyed by
version, so `08f` starts with no recorded curves: a fresh evaluation run must
be recorded under it before its numbers gate anything, and `08e` curves must
not be carried across. Decisions already stamped `08e` stay as they are —
that is the provenance working, not a migration gap. The new row is seeded
lazily on first resolve; thresholds are unchanged, so no
`ResolverVersionConflictError` can arise from the bump itself.

A `COUNT(DISTINCT entity_id)` per resolve is gone, as is a table of
per-deployment surface strings with no lineage provenance that hard-forget
had to blanket-delete. One function is genuinely lost: overflowing fuzzy
blocks no longer truncate promiscuous-string matches first.
`_CandidateSnapshot.search_complete` still reports truncation honestly, so
an incomplete candidate set is visible to the decision rather than hidden.
Downgrade recreates the table **and rebuilds it** from the surviving
aliases with the old `COUNT(DISTINCT entity_id)` and floor of 2. Recreating
it empty would have restored *compatibility* but not *behaviour*: the old
reader used `coalesce(is_downweighted, false)`, so old code runs fine
against an empty table, but every previously flagged lemma would silently
become unflagged and the old writer only refreshes a lemma when that lemma
is touched again.

The migration is **not** a single-table lock. `generic_identifier_guard`
carries an FK to `deployments`, so dropping it takes AccessExclusiveLock on
`deployments` too (measured), and that lock blocks readers as well as
writers on the tenancy root nearly every query joins. There is no scan and
nothing to rewrite, so it is brief — a short global stall, not a free
operation. Apply it as you would any other DDL against `deployments`.

**Rejected.** Raising the floor (moves a threshold without fixing what it
gates: the signal still outranks score once it fires, and still counts
entity rows rather than people); demoting the flag to a
tiebreak *after* score (preserves the truncation benefit and is the first
thing to reach for if role addresses prove a real problem, but retains a
hot-path write and a table for an unmeasured benefit); keeping the table
unread; fixing only the sort order while keeping the flag.

**Analysis.** `plan/analysis/generic_identifier_guard_removal.md`.

**Amends.** Removes the generic-identifier guard clause from **D21**; the
rest of D21 (connected-components-to-gather, HAC distance-cut, nDR
incremental re-decision, `merge_events`, `merged_into`, `resolution_exclusions`)
is unchanged. Does not change D95, D99, or D100.

## D104. Counterfactual answers may follow retrieved causal evidence

**Calendar-output clarification, 2026-11-09.** Full-v40 retains the baseline
answer policy and instruction placement, adding only explicit calendar values
for relative-date answers at source-supported precision. It supplies no example
answers or week convention. Prompt/adapter bytes create a new evaluation
identity; models, judge, tools, retrieval and ingestion are unchanged. Rationale:
[calendar analysis](plan/analysis/locomo_calendar_answer_prompt_20261109.md).

**Partial supersession, owner amendment 2026-11-09.** Full-v40 replaces this
entry's `Unknown` fallback and blanket prohibition on outside knowledge with
best-supported answers: direct source statements, then conversational
implications, then plausible contextual inference using ordinary general
knowledge. Incomplete evidence calls for `likely` or `possibly` attached to an
actual answer, not abstention. Source/entity/date fidelity and the prohibition
on invented supporting details remain binding. Causal reasoning, prompt-only
execution, unchanged judge/budgets, no category/item hints, and D99's objective
content-before-answer guard survive. This amendment changes no engine or
ingestion reuse identity. Rationale:
[answer-policy analysis](plan/analysis/locomo_best_supported_answers_20261109.md);
current contract: [benchmark design §7](plan/designs/locomo_benchmark_design.md#7-answer-loop).
The original decision below is historical where these clauses are replaced.

**Decision (2026-09-01).** Advance the current benchmark protocol to
`RS-LoCoMo-Full-v19`. Its answer prompt explicitly permits hypothetical and
counterfactual answers inferred from causal or motivational relationships in
retrieved evidence, even when the source does not state the hypothetical
verbatim. When a question asks whether an outcome would still occur without a
condition, evidence that the condition caused, enabled, or motivated that
outcome supports `Likely no`; evidence that the outcome is independent supports
`Likely yes`; evidence with no direction supports `Unknown`.

This is a prompt-only reasoning contract. It does not permit outside knowledge,
add a tool or model call, raise reasoning effort, route on LoCoMo category, add
a hidden item hint, or broaden the existing content-before-`Unknown` harness
guard. The dataset, rendered documents, ingestion, retrieval surface, P3,
judge, budgets, and scoring remain those of Full-v18. The adapter version,
answer-prompt hash, protocol identity, and fingerprint roll.

**Evidence.** The exact Full-v18 conv-26 smoke run scored 7/8. Its only miss,
`conv-26/qa/0014`, asked whether Caroline would still pursue counseling without
support growing up. One successful `answer_context` call returned 61 claims,
including that support made a huge difference, counseling improved her life,
and those experiences motivated her to help others. The model nevertheless
answered `Unknown` against `Likely no`. Retrieval had supplied the answer's
direction; the frozen prompt had not distinguished evidence-grounded causal
inference from outside knowledge.

**Consequences.** Counterfactual questions can use relationships already
present in memory without requiring a verbatim hypothetical sentence. Ordinary
questions incur no new call or effort cost. The prompt may change answers
beyond the observed item, so Full-v18 and Full-v19 scores are directional, not
a strict one-variable system comparison. A retained store may be used for an
answer-and-judge replay only when immutable document and ingest records match;
prior answers, judges, and evaluator spend are not carried forward.

**Rejected.** Retrieve more evidence when the first result already contains the
causal chain; add a category-3 or item-specific route; raise reasoning effort
for the whole benchmark; add a semantic `Unknown` retry before measuring the
prompt-only response.

**Design.** `plan/designs/locomo_benchmark_design.md` Full-v19 protocol.

**Analysis.** `plan/analysis/locomo_counterfactual_answer_analysis.md`.

**Amends.** Advances D102's Full-v18 benchmark identity only. It does not
change D98 retrieval, D99's objective content-before-`Unknown` guard, D100 T4,
D102 document-local T0, or D103 blocking behavior.

## D105. Complete answers include every directly supported value

**Decision (2026-09-01).** Advance the current benchmark protocol to
`RS-LoCoMo-Full-v20`. When retrieved evidence supports multiple distinct values
that directly satisfy the question, the answer prompt requires all of them and
forbids stopping at the first or highest-ranked match. Merely related facts
that do not satisfy the requested action or relationship remain excluded.

This clarifies Full-v19's existing shortest-complete-answer rule; “shortest”
does not permit an incomplete subset. It adds no retrieval call, model call,
retry, reasoning effort, category route, or benchmark-specific term. The
dataset, rendered documents, ingestion, retrieval surface, P3, counterfactual
instruction, judge, budgets, and scoring remain unchanged. The adapter version,
answer-prompt hash, protocol identity, and fingerprint roll.

**Evidence.** Full-v19 fixed `conv-26/qa/0014` from `Unknown` to the exact
`Likely no`, but the eight-item score remained 7/8 because `conv-26/qa/0003`
changed from a complete three-value answer to `Counseling and mental health
career options`, omitting the gold `Adoption agencies`. The one successful
`testimony_context` response already included adoption advice and the explicit
statement that Caroline was looking into an adoption agency at ranks 22 and 23.
The miss was answer completeness, not retrieval depth.

**Consequences.** Direct multi-value answers may be longer, but only because
they include additional values that satisfy the question. No new paid call is
introduced. Full-v19 and Full-v20 scores are directional because changing the
prompt can also change tool selection under the same model and temperature.

**Rejected.** Force the more expensive combined-context operation; deepen
retrieval when the evidence is already present; add a semantic incompleteness
retry; mention research or adoption in the prompt.

**Design.** `plan/designs/locomo_benchmark_design.md` Full-v20 protocol.

**Analysis.** `plan/analysis/locomo_direct_answer_completeness_analysis.md`.

**Amends.** Advances D104's Full-v19 benchmark identity only. It preserves D98
retrieval, D99's objective content-before-`Unknown` guard, and D104's bounded
counterfactual instruction.

## D106. Dated events never collapse across dates; evidence requires temporal compatibility

> **D118 supersession (effective when merged).** The temporal fact rules below are historical where superseded by [D118’s authority map](plan/designs/mutable_fact_windows_design.md#10-authority-and-supersession-map). D107 canonical arithmetic, published SQL and extraction remain in force.

**Status:** superseded by D118 when that amendment merges.

**Decision (2026-09-03).** The observation adjudicator (D43) gains a
deterministic temporal-compatibility rung that runs before any model call,
reading the D41 valid-time each claim already carries:

1. Two statements that both describe **datable events**
   (`claim_valid_kind = 'event_time'`) whose resolved windows are **disjoint**
   are different occurrences unless the date-aware model finds they name the
   *same* occurrence with disputed dates. Such a pair may therefore only
   `contradict` (both stand, grouped) or stay `new`; an `evidence` or
   `supersede` verdict is coerced to `new` and recorded. This holds even when
   the wording is byte-identical — "won a tournament last week" said in
   January and again in October is two wins — and identical text is then
   kept apart without any model call.
2. A dated event paired with an **undated** statement (a state, a period
   figure, a summary such as "has been winning a few tournaments", or
   testimony the extractor could not anchor) may still be judged for
   `supersede`/`contradict` — a dated resignation can end an undated "is
   CEO" state — but an `evidence` verdict for such a pair is coerced to `new`
   and recorded, and identical text is kept apart without a model call. A
   specific dated event is never a re-assertion of a vaguer statement, and a
   summary never re-asserts a specific event.
3. Two undated statements are adjudicated exactly as before; two dated
   events with overlapping windows — including a year-level and a day-level
   window for one occurrence — go to the ladder as before, and a re-mention
   of the same event still collapses.
4. A D41 open interval (a resolved start with no end) is unbounded, never a
   point: it overlaps every later window.

The verdict prompt now shows, for each statement, when the source *said it*
and what world-time it *is about* (the resolved D41 window of any kind), and
states the rule, so the model judges with both timelines in front of it. An
observation's windows are the span of its supporting current-testimony
claims, derived at block time and kept current within a batch as the row
absorbs evidence; nothing is stored. Every adjudication record carries the
coercions that preceded it. The adjudicator generation, the
`adjudicate_observations` flush component version, and the LoCoMo protocol
(Full-v20 → Full-v21) roll; nothing else about D43 — the entity block, the
novelty gate, the no-cap rule, the fail-safe-to-coexist contract — changes.

**Context.** The v0.11.0 LoCoMo `conv-42` run (protocol Full-v18,
`plan/analysis/locomo_conv42_recurring_event_adjudication.md`) extracted all
seven of Nate's tournament wins as clean, dated claims and resolved one Nate
entity, yet the fact layer kept only four distinct win facts. The
`observation_adjudications` transcript shows why: the small model saw two
bare strings, judged "won a really big video game tournament last week"
(October) to be `evidence` for "won his first video game tournament last
week" (January) because both say "last week", and folded the international
and Valorant wins into "has been winning a few gaming tournaments". Ten
participation lineages collapsed into the header boilerplate "Nate is a
participant.", swallowing two real tournament entries. The claims carried
resolved event dates the whole time; the adjudicator never read them. The
reader answered the counting question "At least five" against a gold of
seven with all seven wins in its testimony context — the fact envelope's
undercount is the plausible anchor.

**Consequences.** Recurring same-shaped events survive as distinct facts, so
entity-anchored counting and enumeration have a complete fact layer to read,
while a genuine same-occurrence date dispute can still surface as a
contradiction. Verdict spend is unchanged in shape (similar pairs are still
judged; only identical-text decisions become model-free). The fail-safe
direction is preserved and slightly widened: an undated re-mention of a
dated event now stays a separate observation rather than collapsing — a
duplicate, never a loss. Observation `valid_from` continues to be the
claim's `asserted_at`; using the resolved window as the observation's own
validity is a separate change this decision does not make.

Rollout is stop-drain-rebuild. The `adjudicate_observations` flush handler
reports the claimed unit's *own* component generation to its barrier, so
entity units enqueued before the roll complete under the generation their
barrier counts and drain cleanly; readiness then reports the stage at the old
generation until the deployment is rebuilt under the new one (D7/D12).
Existing stores re-adjudicate observations under the new generation on that
rebuild.

**Rejected.** Fixing only the verdict prompt (a model may still merge across
dates; the coercions must be deterministic); skipping disjoint-date pairs
without any verdict (would silently double-count one occurrence whose date
two sources dispute, and suppress the contradiction group); treating every
mixed-dating pair as non-interacting (would stop a dated event from
superseding a state it ends); dropping vague summaries at extraction
(source-faithful testimony is kept — D32 — the defect was absorption, not
extraction); a typed period/value column (D43 §4 rejects the typed schema;
the event window is already carried by the claim).

**Design.** `plan/designs/observations_design.md` §3 (temporal compatibility
rung) and `plan/designs/locomo_benchmark_design.md` Full-v21 protocol.

**Analysis.** `plan/analysis/locomo_conv42_recurring_event_adjudication.md`.

**Amends.** D43's adjudication cascade (adds the deterministic rung its
design named but never implemented) and D105's Full-v20 benchmark identity.
Preserves D41 (claims stay the one home of asserted validity), D98
retrieval, D100/D102 identity, and D104/D105 answer-prompt contracts.

## D107. World-time flows from the claim's window; said-on time is provenance, never validity

> **D118 supersession (effective when merged).** The temporal fact rules below are historical where superseded by [D118’s authority map](plan/designs/mutable_fact_windows_design.md#10-authority-and-supersession-map). D107 canonical arithmetic, published SQL and extraction remain in force.

**Status:** partially superseded by D118 when that amendment merges. Canonical
arithmetic, published SQL and extraction remain in force.

**Decision (2026-09-03).** Every stage that reasons about *when* a fact held
reads the claim's resolved D41 window (what the statement **is about**) and
treats the source's own date (when it was **said**) as provenance shown
beside it and as the processing order — never as a window boundary. A
missing time stays missing. Concretely:

1. Every fact carries a **temporal kind** seeded from its claim's D41 kind —
   `state` (a span that held), `occurrence` (something happened, or a figure
   for a period), `undated` — and **two windows**: the adjudicated **verdict
   window** (`valid_from`/`valid_until`, with a basis per endpoint —
   `world_time`, `verdict`, `source_removed`, `legacy`, `unknown` — and the
   recorded `seed_claim_id`) and a derived, non-authoritative **occurrence
   window** (`occurs_from`/`occurs_until`/`occurs_precision`: the union of
   all attached evidence's canonical D41 windows, current or withdrawn, so
   D55 never erases a historical fact's world-time). A state's verdict
   window is its span and its identity; an occurrence is believed from its
   occurrence start onward, never capped (D43's no-cap rule extended to
   events), and has an **adjudicated** identity under the per-key lock —
   never a database exclusion — so a January and an October visit are two
   facts, and so are two same-day visits the ladder judges distinct; an
   unknown window stays `NULL`/`unknown`. The said-on date is never written
   into a window.
2. The verdict is seeded **once** from the seed claim — the claim whose
   processing created the row, recorded atomically in `seed_claim_id` and
   as the `triggering_claim_id` of the fact's `add` adjudication on both
   planes — and is never revised automatically. Attaching evidence
   recomputes the occurrence window only. A discrepancy between the two is
   surfaced as a **`temporal_window` review item** — a new D24 kind whose
   append-only verdict relation records the D49 fact identity, seed, old and
   new canonical bounds with bases, provenance and reversal linkage, checks
   invariants (start earlier never later; no endpoint past a neighbouring
   slice; a closed end never reopened, D41; a state never empty), allows a
   reviewer's compensating reversal as the one documented exception, and
   replays idempotently after caps and retractions. Only such a verdict, a
   supersede cap, a D55 retraction, or a recorded migration adjudication
   changes a verdict window.
3. Candidate **nomination is unchanged** (block, then similarity-ranked
   residue), so a same-occurrence date dispute between disjoint dated claims
   still reaches the ladder (D106); the **temporal relation bounds the
   verdict** — disjoint dated pairs may only be `new` or `contradict`, mixed
   pairs never `evidence`. Matching compares an incoming claim against two
   candidate sets: same-kind facts, and — for an incoming occurrence — the
   states it may end, open-ended or finite-ended, eligible for supersede or
   contradict only. A normalised relation claim is held unattached until
   its verdict, which is idempotent on the triggering claim and adjudicator
   generation.
4. **Temporal succession** is separate from D90's processing order, which is
   unchanged: a state is capped only at a world-time instant supplied by its
   successor — a successor state's verdict start or an ending occurrence's
   start (D106's dated resignation still ends an undated "is CEO" state; a
   2027 resignation shortens "CEO 2025–2030") — and only when that instant
   lies strictly inside the predecessor's known window; otherwise the pair
   contradicts or coexists and a review item is raised. `now()` is never a
   boundary. D55 caps a withdrawn state under the same guard when the source
   supplied the removal time (basis `source_removed`); otherwise, and for
   every withdrawn occurrence or undated fact, only the belief interval
   closes, from the persisted reconciliation instant. The D90 late-arrival
   re-split decides eligibility by the evidence's occurrence start against
   the world-time cap, not by `asserted_at`.
5. Precision is honoured through one **canonical-bounds** function — shipped
   as `memory_v1.canonical_bounds` with a `claims_canonical` view and mirrored
   in Python — that turns a stored claim window into a half-open interval
   with both ends aligned to its precision unit (a year stored
   2022-01-01…12-31 is `[2022-01-01, 2023-01-01)`; a day is the calendar day
   whatever the stored time; an `instant` is a non-empty point; `open` is
   unbounded; an inclusive request `(t, t)` is a point query). Fact windows
   are **stored** canonical at seeding, a state with two known endpoints
   must be non-empty, and every fact predicate and the relations exclusion
   read consistent bounds; claim comparisons, saved examples and open SQL
   canonicalise through the same function; claim storage and its `CHECK`s
   are unchanged.
6. "Current" is the full interval-containment predicate `facts_current`
   already uses, evaluated at an explicit instant (`ingested_at <= E`, not
   invalidated, `valid_from` absent or `<= E`, `valid_until` absent or
   `> E`), on every current fact read — including the aggregate and
   predicate-absence queries that test only `invalidated_at` today; cached
   profiles and K pages carry their earliest future activation and expiry
   instants in their input hash and a durable, idempotent
   `fact_expiry_schedule` regenerates them when either passes, with the
   read-time predicate as the correctness backstop.
7. Every prompt that compares, merges, ranks, or summarises facts shows the
   D106 two-clock block (`said on` / `is about`, defined): relation
   supersession, T4 identity candidates, the K prose writer, the benchmark
   answer agent.
8. Testimony deduplication keys on the full D41 tuple (or `asserted_at` when
   unknown) and grouped rows list every member's times; the fact-grain
   envelope, `GraphEdge`, the K fact model, the `memory_v1` fact views and
   the open-query confirmation surface gain bases, kind and occurrence
   (additive, D49) — and because the envelope schema is shared,
   `resolve_entity@2`, `testimony_context@2`, `fact_context@3` and
   `answer_context@3` roll; P1 gains is-about claim filters and an `occurs`
   fact mode; the timeline aggregate buckets by occurrence with an explicit
   `undated` bucket; profiles rank by evidence then occurrence recency.
9. Extraction teaches all four D41 kinds and `open` with examples and shows
   the extractor the full source timestamp. Statements stay canonical (D43);
   dated labels are derived from the occurrence window. Consumer surfaces
   print a date under a world-time heading only for `world_time`/`verdict`
   bases, and the consumption skill defines `claims_as_of` over source
   world-time (D41), not system time.
10. Cutover is stop → drain → migrate → **convert in place** with a recorded
    migration adjudication per fact → readiness. Observations recover their
    seed from the recorded `add` adjudication; relations never recorded a
    creator, so a legacy relation converts under basis `legacy` with its
    kind derived from its evidence when unanimous, else `undated`. Legacy
    caps are not kept as they are: a recoverable supersede cap is recomputed
    at its successor's world-time start, a cap on a converted occurrence is
    removed, a D55 fallback cap becomes a belief-time close at the persisted
    reconciliation instant, and the rest become `legacy_unknown_boundary`
    review items that readiness reports. Fact ids and D55 historical facts
    are preserved; a store never mixes pre- and post-D107 fact semantics;
    re-adjudicating identities decided under old rules is a fresh rebuild
    (D7), not a migration.

**Context.** D106 fixed the observation adjudicator merging "won a
tournament last week" across a nine-month gap because it never read the
claims' resolved windows. The follow-up audit
(`plan/analysis/time_handling_audit.md`, revision `02b79904`) found the same
confusion in twenty-one more places: relations' `valid_from` is never
seeded, so a `valid_at` lookup cannot exclude a fact before its true
beginning; the relation supersession prompt asks the model about "the same
period" while showing only document dates; undated supersessions cap at the
ingest wall-clock, so a rebuild on another day yields a different history;
the two adjudicators orient undated testimony in opposite directions;
retrieval dedupes identical text across dates exactly as the adjudicator did
before D106; the K fact sheet sorts by a said-on date it does not show; the
timeline aggregate falls back to ingest year; the answer agent is told to
"use timestamps" without being told which; day-precision windows are
compared as zero-width points; the consumption skill and the open-query
confirmation surface respectively misdefine and truncate the clocks; the
aggregate and predicate-absence queries never evaluate `valid_until`; the
shipped `claims_as_of` example's `unknown` count can never be non-zero; and
D55's observation close is shape-blind. The docs (`/docs/concepts`,
`fact_context`'s description) promise world-time semantics the code does
not keep.

Four independent Codex design reviews shaped the mechanics, each withdrawing
part of the previous revision: said-on seeding, mechanical evidence
widening, universal half-open storage and a merged ordering key (round one);
verdict-window identity for occurrences, an automatic `extend_start`,
"+ one unit" ends, a clock-crossing D90 re-split and dated-states-only
succession (round two); an occurrence exclusion constraint, kind-routed
matching that lost D106's cross-kind cap, an unspecified review mechanism,
a replay rebuild and a belief-time end labelled `source_removed` (round
three); exact legacy seed recovery, preserved legacy caps, a current
predicate without a lower bound, an overlap-only candidate filter that lost
D106's disjoint-date contradiction, and open-states-only state-ending
candidates (round four). Design §10 records each.

**Consequences.** `valid_at` / `facts_as_of` become true on both fact planes;
recurring occurrences stay distinct facts on both planes; histories are
rebuild-stable (D7) because no boundary depends on ingest time; the two fact
planes agree on undated testimony; readers, profiles and compiled pages see
resolved dates as labels while statements keep source wording. Costs: one
migration (the new columns, the non-empty state check, a partial exclusion,
a unique key, an expiry schedule, a review kind and verdict relation, and
the query-space function and view), generation rolls for the extractor,
normaliser, both adjudicators and the flush component, four
assured-operation version rolls, an in-place conversion of existing stores
with migration adjudications and possibly open `legacy_unknown_boundary`
items to resolve, activation/expiry sweeps, and LoCoMo protocol rolls per
landed package. Undated, differently worded restatements of a changing
state coexist instead of capping at `now()`; their count per key is a
reported metric and the lever is extraction coverage of the D41 kinds.

**Rejected.** Seeding windows from the said-on date (provenance is not
validity); seeding a measurement's or event's end from its claim (D43
no-cap); matching every fact by verdict-window overlap or an occurrence
exclusion (recreates D106 for occurrences; distinct occurrences may
overlap); an overlap-only candidate filter (loses D106's disjoint-date
contradiction); automatic earliest-evidence start revision (D41 reduction);
a replay rebuild and exact legacy seed recovery (erases D55 history;
relation creators were never recorded); keeping legacy cap boundaries (they
are the said-on/`now()` values removed); a current predicate without a lower
bound; half-open claim storage (empties `instant`) and "+ one unit" ends
with raw starts; one coalesced key for processing and succession (D90);
succession only between dated states or only against open states; capping
at a retrospective's said-on date; baking the resolved date into the
observation statement (D43 identity); twenty-two local patches; keeping
`now()` as the undated cap (D7).

**Design.** `plan/designs/temporal_clocks_design.md`; amendment banners on
`e2_e3_claims_relations_design.md`, `observations_design.md`,
`registries_design.md`, `retrieval_design.md`, `k_layers_design.md`,
`locomo_benchmark_design.md`, `e3_entity_obs_flush_fanout_design.md`.

**Analysis.** `plan/analysis/time_handling_audit.md`.

**Sequencing.** `plan/plans/temporal_clocks.md`.

**Amends.** D24 (a `temporal_window` review kind with its verdict relation
and the documented reversal exception); D41's consequences become binding
mechanics (claim windows seed fact verdicts once; the retrospective guard
holds; revisions are review verdicts); the observations design §3
(matching by kind, the cap boundary, succession, the no-cap rule extended to
events); D88/D90 (processing order unchanged; the §5.5.3 re-split decides by
occurrence start against a world-time cap); D106 (its two-clock prompt block
becomes the engine-wide contract; its disjoint-date contradiction and
ending-event supersession are preserved; its `valid_from` seeding gap is
closed); D55 (retraction by temporal kind; unknown source time closes on
belief-time from the persisted reconciliation instant, never `now()`); D49
(additive envelope fields; four operation versions roll). Preserves D3, D6,
D32, D43's untyped statement, D98, D100–D105.

## D108. Single canonical PyPI distribution (`remember`), container-first engine (`remember-stack`), and platform CLI

> **Partially amended by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30).** The retirement of `remember review` stands,
> but identity merges are reversible only if someone can reach them: D166 adds a minimal
> identity surface (HTTP, CLI `remember identity …`, MCP, SDKs) to list recent merges,
> unmerge, and record an explicit pair decision (merge or keep apart; amended
> 2026-12-02 — there is no proposals inbox). Fact adjudication stays autonomous.

> **Partially superseded by [D157](#d157-postgresql-18-is-the-reference-server) (2026-11-14).**
> PostgreSQL 18 replaces every PostgreSQL 19 runtime/image requirement in
> this entry, including prerelease upgrade policy and the RC-only compiler
> workaround. Relational live graph, search and other contracts survive.
> References to PostgreSQL 19 below record historical decisions or measurements.

> **Partly superseded by [D136](#d136-one-signed-key-one-shared-mcp-tool-catalogue-and-a-bridging-remember-mcp) (2026-09-23).**
> In item 4, the *Authentication & Project Context* host (`https://api.remember.dev`
> was never a live host; login now uses the issuer's metadata, default issuer
> `https://remember.dev`), the *Credential Separation* clause (control-plane session
> plus per-project data-plane tokens is replaced by one signed key; `remember switch`
> changes only the default project), and the *Data Plane* default of `remember setup`
> (now: remote MCP entry, stdio bridge, or self-hosted entry per D136) are replaced,
> as is the D92 part of **Amends**. Items 1–3 and 5, the platform-CLI taxonomy and
> the durable launcher rule remain binding.

> **Project setup updated by Autoboard D55 and remember.dev D117 (2026-11-26).**
> The console-only instruction for project creation in item 4 is superseded.
> `remember projects` and `remember keys` use the issuer account API for
> project setup and key management. The owner controls agent permissions in
> the issuer's Settings. The owner follow-up below supersedes the original
> requirement for a person to complete every activation payment.
>
> **Owner follow-up on project activation.** With a key, the issuer pays from
> the organisation's credit balance or saved card when available and starts
> provisioning immediately. A person completes payment when the issuer returns
> Checkout. This lets agents finish project setup when the organisation can
> already cover the activation.
> [Issuer account calls](plan/designs/one_key_client_surfaces_design.md#83-resolving-the-data-plane-host-from-a-key)

**Context.** In D62 the distribution was designed as a single monolithic package family on PyPI (`rememberstack`) carrying the `remember` CLI binary, client SDK, and server extras (`[server]`), while `remember` existed as an early standalone client package. In practice, this created three compounding problems:
1. Users and AI coding agents were confused by the dual-package presence on PyPI, frequently installing `rememberstack` when they only needed the client or hitting executable name collisions.
2. Self-hosting the bitemporal engine requires PostgreSQL 19 with SQL/PGQ, `pgvector`, an S3-compatible object store, and complex C-extensions (`pglast`, `psycopg`, `pyarrow`). Bare-metal `pip install` on developer workstations is an anti-pattern prone to compilation and environment failures. Modern infrastructure projects (Supabase, Sentry, PostHog, Temporal) distribute the server strictly via Docker/Kubernetes while publishing only the client SDK/CLI to package managers.
3. Early D24 review-queue tooling (`remember review`) and spend inspection (`remember budget`) remained in the CLI entry point despite the production engine evolving to fully autonomous bitemporal adjudication (D3/D43/D107), with zero human review queues in managed cloud or public documentation.

**Decision.**
1. **Single PyPI Distribution (`remember`)**: PyPI publishes exclusively **`remember`**. `remember` contains the Python client SDK (`RememberClient`), the AI coding agent bootstrapper (`remember setup`), the Model Context Protocol server (`remember mcp`), and the unified platform CLI. It carries zero database or server dependencies (`httpx>=0.28.1`, `pydantic>=2.12`, `pydantic-settings>=2.10` only) and installs no `rememberstack` executable.
2. **Container-First Engine (`remember-stack`)**: The server engine, workers (E0–E3), Alembic migrations, and database spine are distributed exclusively via pre-built Docker images (`ghcr.io/writeitai/remember-stack:<version>`) and official Docker Compose manifests. Standalone distribution of `rememberstack` on PyPI is retired: `0.17.0` is published once as an inactive transition forwarder, is not attached to the GitHub release, and the PyPI project is then archived without deletion or further versions.
3. **Repository and History Preservation**: The git repository retains its canonical name `writeitai/remember-stack`, housing the engine, client package, documentation website, and benchmarks in one repository. Existing tags and releases remain unchanged historical records; new releases retain `v<version>` tags but are titled `remember <version>` and attach only canonical `remember` Python artifacts plus engine deployment inputs.
4. **Binary Ownership & Platform CLI**: The `remember` executable is owned exclusively by the `remember` package. It unifies:
   - **Authentication & Project Context**: `remember login`, `logout`, `whoami`, `switch` (authenticating against `https://api.remember.dev`). The CLI is primarily a developer and data-plane tool. Administrative control-plane actions (`projects create`, `members list|invite`, `balance` top-up without control token) direct operators to the web console at `https://remember.dev/app/...` and exit with code 1.
   - **Data Plane**: `remember setup`, `ingest`, `query`, `operations`, `mcp`, `doctor` (defaulting to Managed Cloud with `--self-hosted` for `http://localhost:8000`).
   - **Credential Separation & Project Context**: Amends D92 to structure `credentials.json` with strict separation between control-plane user session tokens and per-project data-plane tokens. Control tokens are never forwarded to data planes; data-plane tokens never authorize control actions. Self-hosted bearer secrets receive identical secret-isolation guarantees (D92/D108).
   - **Resilient Agent Bootstrapper (`remember setup`)**: When bootstrapping agent harnesses via `uvx`, generates durable launch commands using resolved, normalized absolute launcher binaries (`Path(shutil.which(...)).resolve().as_posix()`) so configured MCP servers launch reliably across environment reboots and GUI editor spawns without PATH inheritance or relative-working-directory issues.
5. **Retirement of Legacy Surfaces**: `review` and `budget` commands are retired from public CLI surfaces.

**Consequences.** Developers and AI coding agents have a single canonical package name (`remember`) with sub-second installation and zero C-extension compilation friction; `uvx remember setup` serves as the primary universal onboarding command; self-hosters run verified Docker Compose environments; the cloud control plane (projects, balance, members) is directly manageable from the terminal; and binary collisions are eliminated. GitHub retains the full pre-cutover history without presenting the terminal package as a current choice. A mistaken unpinned install of the retired name resolves to the safe forwarder rather than the obsolete engine. Costs: one final transition upload and manual PyPI archival, reorganizing repository packaging, and establishing cross-image CI contract tests between client and released engine containers.

**Rejected.** Keeping two active packages on PyPI (perpetuates consumer confusion and collision); deleting the retired PyPI project (breaks old pins and releases the trusted name to another publisher); archiving `0.16.0` without a terminal forwarder (leaves mistaken installs on obsolete engine code); distributing the server as a bare-metal pip wheel (leads to host compilation failures; real deployments use Docker); splitting into a separate repository (unnecessary overhead for a focused team; monorepo guarantees atomic PRs and zero contract drift); renaming the `remember-stack` repository; maintaining human review queues in public interfaces (adjudication is autonomous).

**Analysis.** `plan/analysis/remember_release_identity_and_pypi_retirement.md`.
**Design.** `plan/designs/unified_remember_distribution_design.md`; amendment banner on `plan/designs/packaging_distribution_design.md`.
**Amends.** D43 (CLI entry point owned by `remember`, not `rememberstack`); D62 (replaces dual-distribution on PyPI with single client package + GHCR Docker engine); D24 (retires `review` from public surfaces; autonomous bitemporal adjudication is sole authority); D92 (structures CLI credentials into control-plane session and per-project data-plane tokens with strict audience isolation). Preserves D66, D98, D107.

## D109. Unified documentation architecture (the Qdrant model) and full cloud query space parity

> **Partially superseded by [D157](#d157-postgresql-18-is-the-reference-server) (2026-11-14).**
> PostgreSQL 18 replaces every PostgreSQL 19 runtime/image requirement in
> this entry, including prerelease upgrade policy and the RC-only compiler
> workaround. Relational live graph, search and other contracts survive.
> References to PostgreSQL 19 below record historical decisions or measurements.

**Context.** Prior to D109, documentation was divided across two repositories: `remember-stack` (`website/` deployed to `docs.remember.dev`) and `ultimate-memory-cloud` (`fe/src/app/(public)/docs` deployed to `remember.dev/docs`). This caused continuous maintenance drift between engine features and cloud documentation, fragmented brand SEO, and confused developers and AI agents. Concurrently, early cloud compatibility matrices marked `open_query_execute` (`POST /query/sql`, `GET /query/space`, and open-query MCP tools) as unsupported on Remember Cloud out of initial conservative scoping, creating an artificial divide where agents lost relational and graph query tools when moving from local Docker to Cloud.

**Decision.**
1. **Canonical Docs In-Repo (`writeitai/remember-stack/website`)**: The single canonical documentation site lives inside the `remember-stack` monorepo under `website/`. It is published canonically at `https://remember.dev/docs` (with `docs.remember.dev` 301-redirecting with path preservation to avoid double-prefixing). In Phase 1, canonical docs are authored exclusively in `remember-stack` and validated across repositories via `check_docs_truth.py`; duplicate static documentation pages in `ultimate-memory-cloud` are scheduled for physical retirement in Phase 3 following web-ingress cutover. Same-PR truthfulness (D66) is strictly reinforced across all platform changes.
2. **The Qdrant Unified Narrative Model**:
   - **Concepts First**: Deep conceptual explanation of bitemporal memory, why vector RAG fails, contradiction adjudication, and graph relationships.
   - **Universal Onboarding**: Single `uvx remember setup` quickstart auto-configuring Cursor, Claude Code, Claude Desktop, Codex, and Antigravity with a clear choice between Cloud and Self-Hosted.
   - **Identical Client Surface**: Python SDK (`remember`) and MCP server (`remember mcp`) work identically across all deployment targets with zero code changes.
   - **Transparent Deployment Choice**: Clear, honest separation between Self-Hosted OSS (Docker Compose, Kubernetes Helm, PostgreSQL 19; SQL/PGQ was removed by the D98 RC 1 amendment) and Managed Cloud (`remember login`, `balance`, dedicated private database pods, zero-ops maintenance).
3. **Open Query Space Parity (`open_query`)**: The open query space is designed for complete local-to-cloud parity: fully implemented and active on Self-Hosted Engine (v0.17.0+), and planned for Remember Cloud deployment under active operator dogfooding. Every cloud project runs in a dedicated private pod and database instance (physical pod isolation, zero shared multi-tenant tables). Queries are AST-validated with PostgreSQL's parser (`pglast`), deny-by-default read-only transaction sandboxed (`QuerySandboxExecutor`), constrained strictly to the authoritative `memory_v1` surface (24 public relations and 11 allowlisted functions per `src/rememberstack/spine/query_space/memory_v1_manifest.json`), and metered under request spend leases (`_spend_gated_route` prerequisite in Phase 2).
4. **Unified Machine Discovery**: `https://remember.dev/llms.txt` and `https://remember.dev/llms-full.txt` are served directly from the canonical documentation build.

**Consequences.** Developers and AI coding agents experience a single cohesive documentation home; engine features and documentation evolve with same-PR guarantees; duplicate maintenance across repositories is eliminated; and paying Cloud customers gain the full bitemporal SQL and graph query space with complete local-to-cloud parity.

**Rejected.** Maintaining two separate documentation websites (perpetuates divergence and cannibalizes search ranking); storing documentation in the cloud repository (violates D66 same-PR truthfulness for OSS engine contributors); disabling SQL query space in Cloud (deprives customers of Remember's core bitemporal relational advantage despite complete physical pod isolation and AST sandbox safety).

**Design.** `plan/designs/unified_documentation_and_query_space_design.md`.

**Amends.** D66 (broadens in-repo documentation scope to serve as the unified authority for both OSS and Managed Cloud at `remember.dev/docs`). Replaces unsupported status of `open_query_execute` in cloud compatibility matrices. Preserves D61, D62, D91, D92, D98, D107, D108.


## D110. Ordered temporal writes, autonomous corrections, and certified cache/forget lifecycle

> **D118 supersession (effective when merged).** The temporal fact rules below are historical where superseded by [D118’s authority map](plan/designs/mutable_fact_windows_design.md#10-authority-and-supersession-map). D107 canonical arithmetic, published SQL and extraction remain in force.

**Status:** superseded by D118 when that amendment merges. **Date:** 2026-09-07.

**Context.** D107 separates source, world and belief clocks but leaves four
implementation gates (#365–#368). D108 subsequently makes autonomous
adjudication the truth authority, conflicting with D107's human temporal-review
mechanism. Concurrent relation upsert also collapses events before identity
judgment; a timer alone cannot certify cached text; forgotten source dates can
survive in derived windows and replay records.

**Decision.** Publish complete normalization answers and stage each relation
assertion until ordered identity application. Freeze finite admission sets and
preserve committed history under one block sequence; guarantee exact recorded
replay without claiming an immutable seed can anticipate unseen future inputs.
Use one guarded prepare/infer/revalidate mutation protocol for both fact planes,
with existing adjudication logs as narrative authority. Autonomous corrections
select evidence-backed canonical endpoints, preserve uncertainty, and compensate
only components still owned by the reversed operation. Use complete future
candidate/routing dependencies and checked text/vector freshness certificates;
the existing work ledger alone schedules corrections and refresh events.

Extend D74 in the same implementation: preserve independently supported
endpoints, mark unsupported erased dates NULL/erased in the existing basis
fields, and establish sanitized closed-block replay roots before scrubbing
source-bearing history. An erased boundary produces disclosed temporal-membership
uncertainty, including in counts/absence, rather than a fabricated current fact.
Conversion preserves fact IDs and explicit legacy uncertainty while blocking
incomplete generations; remove the legacy exclusion before applying uncapped
occurrence conversions, then validate the final state-only constraint.

**Alternatives and consequences.** Earliest-evidence reduction would create a
second validity authority; human approval conflicts with D108; timer-only refresh
can serve false current summaries; postponing deletion retains forgotten data.
Dedicated locks across every provider call lose useful concurrency when complete
revision validation and a durable input frontier suffice. Receipts and routing
membership add storage; conservative block checkpoints can approach deployment
size on connected history. Bounded enumeration, existing budget/retry limits,
source-bearing data inventory and explicit uncertainty are required costs of
correctness. No second scheduler, arbitrary edit API or public mutation grant is
introduced.

**Authority.** [Temporal writes and lifecycle design](plan/designs/temporal_write_and_lifecycle_design.md)
and its [complete DDL](plan/designs/temporal_write_and_lifecycle_schema.sql),
incorporated by `plan/designs/postgres_schema_design.md`. Analysis:
[synthesis](plan/analysis/temporal_contract_synthesis.md),
[relation ordering](plan/analysis/temporal_relation_staging.md),
[corrections](plan/analysis/temporal_autonomous_corrections.md),
[cache and forget](plan/analysis/temporal_cache_and_forget.md).
Amends D107/D108, D88/D90, D55, D67 and D74; preserves the D60/D61 library
boundary. Build order is `plan/plans/temporal_clocks.md`. This decision resolves
the design gates; it does not certify T.1 implementation, conversion or release.

## D111. Unknown-start states may coexist without fabricated identity or contradiction

> **D118 supersession (effective when merged).** The temporal fact rules below are historical where superseded by [D118’s authority map](plan/designs/mutable_fact_windows_design.md#10-authority-and-supersession-map). D107 canonical arithmetic, published SQL and extraction remain in force.

**Status:** superseded by D118 when that amendment merges. **Date:** 2026-09-07.

**Context.** D107 prohibits mixed dated/undated evidence attachment and requires
coexistence without a supported succession or contradiction. Its exclusion
nevertheless treats an ordinary unknown-start state as an infinite interval,
making some required same-value coexistence impossible in PostgreSQL.

**Decision.** Apply relation interval exclusion only to states with a known
verdict start, preserving the existing belief, contradiction and erased-boundary
conditions. Both fully unknown and unknown-start/known-end states can coexist;
known-start open-ended states retain protection. All writers validate start
acquisition against eligible neighbors under D110 locks. Refused acquisition
preserves existing endpoints and records the reason. Current membership remains
D107 §7.1; consumers disclose unknown starts and unresolved identity overlap,
and fact-identity counts do not imply distinct dated episodes.

**Alternatives and consequences.** Forced evidence or contradiction invents
semantics. Exempting only both-NULL endpoints misses a legal ending-occurrence
cap; exempting unknown ends unnecessarily weakens dated open-ended protection.
An explicit overlap-permission field adds redundant lifecycle state for this
class. SQL stops enforcing uniqueness among unknown-start identities; ordered
identity adjudication and receipts remain mandatory. No new public grant,
source of validity, schema field or scheduler is introduced. Conversion,
readiness, replay, erasure and consumers must share the amended contract.

**Authority.** [D107 §4.2.1](plan/designs/temporal_clocks_design.md),
[D110 companion schema](plan/designs/temporal_write_and_lifecycle_schema.sql).
[Analysis and independent challenge](plan/analysis/temporal_undated_state_coexistence.md).
Amends D107/D110's unknown-start exclusion policy; preserves their mixed identity,
world-time, belief-time and erasure contracts. This resolves the identified
mixed-state contract conflict; implementation and release remain separate gates.

## D112. A dated state assertion supports every compatible overlapping slice

> **D118 supersession (effective when merged).** The temporal fact rules below are historical where superseded by [D118’s authority map](plan/designs/mutable_fact_windows_design.md#10-authority-and-supersession-map). D107 canonical arithmetic, published SQL and extraction remain in force.

**Status:** superseded by D118 when that amendment merges. **Date:** 2026-09-07.

**Context.** A broad same-value state claim can overlap several existing disjoint
state slices. D107 requires evidence attachment, but D110's scalar application
target forces an unsupported exclusive choice or an overlapping new row rejected
by the state exclusion. Existing claim-to-relation evidence is already many-to-many.

**Decision.** Deterministically attach dated state evidence to the complete set
of compatible overlapping same-triple known-start state slices. Preserve each
identity, seed and verdict; no gap becomes true from support alone. A normalized
receipt-target table with count/digest certification replaces the scalar target.
All support and semantic effects remain one ordered atomic application. Additional
caps/contradictions name their exact participants and boundary authority. Model
budgets cannot truncate deterministic support or undo it by omission. Occurrences
retain at most one selected identity; mixed or uncertain semantic identity cannot
use this rule.

**Alternatives and consequences.** Arbitrary target selection loses support;
merging invents chronology. Completed uncertainty with autonomous reconsideration
requires new attempt identities, dependency triggers and terminal-application
guards, unnecessary for proven state support. The chosen design adds one internal
table and two receipt fields, and requires result, barrier, replay, forget and
consumer participation. Large target sets require bounded enumeration/write
batches under the complete D110 lock/revision protocol. No second scheduler or
public mutation capability is introduced.

**Authority.** [D110 §3.3.1](plan/designs/temporal_write_and_lifecycle_design.md)
and its [complete schema](plan/designs/temporal_write_and_lifecycle_schema.sql).
[Analysis](plan/analysis/temporal_state_evidence_targets.md) and
[unchosen uncertainty-attempt alternative](plan/proposals/temporal_identity_uncertainty_attempts.md).
Amends D107/D110's state support and receipt-target cardinality. Preserves D111,
fact identity and verdict authority, single-target occurrence identity, D74 and
the library boundary. Implementation and release remain separate gates.

## D113. Observation applications retain original results and current assertion support

> **D118 supersession (effective when merged).** The temporal fact rules below are historical where superseded by [D118’s authority map](plan/designs/mutable_fact_windows_design.md#10-authority-and-supersession-map). D107 canonical arithmetic, published SQL and extraction remain in force.

**Status:** superseded by D118 when that amendment merges. **Date:** 2026-09-07.

**Context.** D110 requires observation inference outside locks with durable
prepared answers and exact application. D90's disposable, version-qualified
staging supplies neither an application receipt nor provenance for moving one
of several normalized statements from a claim during historical re-split.
Legacy evidence and sanitized support replay also require explicit treatment.

**Decision.** Preserve D90's entity work/queue topology; add closed observation
admission and semantic application records with first-output CAS. Qualify version
membership by normalizer, adjudicator and composed flush generation. Preserve the
immutable original single-identity result separately from the operation-owned
current assertion support location. Record re-split support moves in the same
atomic effect group, and aggregate fact/claim evidence without losing another
statement from that claim. Preserve legacy evidence baselines; refuse a cap whose
required original assertion provenance cannot be recovered. Extend existing
forget checkpoints with independent support-assignment roots and terminal erased
support dispositions. Receipt retry never restores erased support or reruns identity.

**Alternatives and consequences.** Mutable normalization output, correction rows
for first insertion and disposable staging cannot provide this authority. A generic
application framework or copied relation version fan-out adds unnecessary scope.
The chosen contract adds domain history and checkpoint storage while reusing the
scheduler, D110 journal and D90 barriers. It keeps observation identity single-target;
D112's relation support rule is not broadened. Erased support can gain independent
replacement only through new assertions or a distinct adjudicator-generation
application; automatic same-application reassociation is an unchosen alternative.

**Authority.** [Design](plan/designs/observation_temporal_application_design.md),
[incorporated SQL](plan/designs/observation_temporal_application_schema.sql),
[analysis](plan/analysis/observation_temporal_applications.md) and
[alternatives](plan/proposals/generic_temporal_application_store.md).
Amends D90's detailed locking/staging keys, completes D110 observation preparation
and D74 support replay, and qualifies D107 re-split for unrecoverable legacy
assertion provenance. Implementation and release remain separate gates.

## D114. Context operations use literal claims, sources, facts, and composition names

> **Refined by [D143](#d143-processing-layers-can-be-switched-off-per-deployment-and-per-request).**
> The exact-composition rule holds per admitted processing-layer set. When the facts layer is
> disabled or excluded, the bundle's fact child is a synthetic empty fact-grain envelope with a
> `boundary` negative, and the evidence child runs only its admitted channels (or is the symmetric
> synthetic evidence-grain envelope when neither sources nor claims is admitted). With every layer
> admitted, this entry is binding as written.

**Status:** accepted when merged. **Date:** 2026-09-07.

**Context.** D87's boundaries are correct, but `testimony_context` hides that
the evidence response contains both claims and source chunks, singular
`fact_context` returns many facts, and `answer_context` sounds like answer
generation instead of retrieval composition. Names are repeated through HTTP,
SDK, CLI, MCP, benchmark prompts and documentation, so explaining them on only
one surface would preserve the ambiguity.

**Decision.** Rename the three operations atomically to
`claims_and_sources_context`, `facts_context`, and `combined_context`.
`resolve_entity` is unchanged. The replacement operations preserve D87's
parameters, membership, ranking, authority, bounds and failure behavior;
`combined_context` remains the exact composition of the other two operations.

The composite response advances to `ContextBundle/v2`. Its evidence child is
`claims_and_sources` and its fact child remains `facts`; this prevents the old
term from surviving in the public response. The claims-and-sources operation's
answer intent is likewise `claims_and_sources`. Existing databases rename the
closed enum values and reconcile stored canonical descriptors in a forward
migration. Current deployments and the checked-in manifest therefore expose
one vocabulary at a time.

There are no aliases, deprecated SDK methods, duplicate MCP tools, or transport
fallbacks. Unknown former names fail exactly like any other unknown operation.
The surface-manifest hash and LoCoMo protocol identity roll with the catalog.
Historical migrations and completed run records retain the identifiers that
actually existed at their revision; they are not current API documentation.

**Alternatives and consequences.** Better prose with the old names leaves
callers dependent on internal terminology. `all_db_layers` and
`all_layers_context` overclaim because the composite does not return every
table, projection, or P3 artifact. Compatibility aliases make the MCP catalog
larger and permanently preserve the naming problem without protecting any
customer. The clean break requires coordinated code, database, fixture,
benchmark and documentation changes, but it is cheapest before external use.

**Authority.** [Context-operation analysis](plan/analysis/context_operation_model_analysis.md),
[open query-space design](plan/designs/open_query_space_design.md) §3.1, and
[retrieval design](plan/designs/retrieval_design.md) §5. Amends D87's public
names and composite wire spelling; preserves D49/D87 authority separation and
D98's live-PostgreSQL graph behavior.

## D115. Agent-visible source access — `source_open` serves perception, and images always run dedicated OCR and visual description

**Partial refinement (2026-11-13, bounded visual identity labels).** The description
lane may quote short legible identity labels as untrusted model observations,
without transcribing running text or correcting/replacing dedicated OCR. Both
independent required lanes, provenance and D54's one-source counting survive.
The exact limits, checkpoint and downstream reprocessing boundaries are in
[media design §2](plan/designs/media_design.md#2-converter-routes-extends-the-d38-router-table),
with [analysis](plan/analysis/visual_identity_text_20261113.md). Source-opening and
perception contracts below are unchanged.

**Decision (2026-09-03).** D65 bound how a media source is *derived* and *pointed at*. It left
the last step — an unmounted agent actually perceiving the source — unbuilt: `media_design.md`
§4 named "a `source_open` primitive" once as an alternative, while §8 and
`retrieval_design.md` §3/§7 all selected `hydrate depth=bytes`, whose bound result is a
seekable byte segment. No location ever required the result to be something a model can
perceive. Bind that, and the routing change the same evidence forces. Five bindings.

(1) **`source_open` is a direct retrieval primitive** (not a fifth assured operation — D87
unchanged) sharing `hydrate depth=bytes`'s resolution path, authorization, and audit:
`source_open(version_id, representation_id?, locator?, accept?)`, returning the D49 envelope at
`evidence` grain with perceptual content carried in the protocol's native content channels
beside it and a `content_manifest[]` pairing each content block to its role, hash, `original`/
`agent_rendition` origin, transforms, locator, and untrusted label — without that pairing a
reader holding an overview and a crop cannot say which is byte-identical. The name is chosen to
avoid reviving `Envelope.parts`/`EnvelopePart`, which D87 removed as an envelope-of-envelopes
composition mechanism; this describes one response's own content blocks and composes nothing. It has its own name because "let me look at it" is a different agent intent from
progressive record deepening, and tool discovery is how agents find intents. **There is no
caller-selected view mode**: the server decides whether the stored original can be served
as-is or a rendition must stand in, because a caller flag would let an agent pull an unbounded
original into its own context and would let two callers mean different things by "the source".
A locator returns overview **plus** high-detail region or interval — a crop without context is
uninterpretable, an overview without detail loses what motivated the call. Without a locator an
image returns itself, while a recording returns only its derived preview material: any excerpt
the server chose would be an unearned claim about which seconds mattered, and the whole file is
never inlined.

(2) **Perceptual content, per modality, negotiated by declaration.** Images return image
content, audio returns audio content for the interval, video returns the interval's keyframes
plus its audio, and pageless text sources return their source range. No protocol declares which
tool-result formats a host accepts — MCP has no such client capability — so the *caller*
declares: `accept` lists consumable MIME types, the deployment publishes its served set with
payload, pixel, and duration bounds as ordinary envelope capability data, and the server returns
the best match. An empty intersection is a typed `boundary` naming the served set, never a
silent failure or an undecodable payload; an agent never invents a size parameter.

(3) **The guarantee is scoped honestly.** The contract guarantees the *server* delivered the
source in a consumable form together with the identity that proves what it is — strictly
stronger than a link, which delivers nothing and which no protocol obliges a client to fetch,
making a link-only result indistinguishable server-side between "the agent looked" and "the
agent did not". It does **not** prove the content entered the model's context: MCP defines
image and audio blocks as tool-result content and leaves their handling to the host. The audit
record states only what it knows — that content of a stated kind, size, and hash was delivered
to a named principal. **End-to-end perception is proved by evaluation**, through the held-out
detail check bound as `media_design.md` §10 spike 12b, where an agent must report something
deliberately absent from every derived text, measured per client because host handling of
content blocks is a client property.
A wire contract can make perception possible and remove every server-side excuse; only a test
shows it happened.

(4) **Original and rendition are named apart, and reads stay side-effect-free.** Every result
declares its content `original` (byte-identical, hash-verifiable) or `agent_rendition` (a
derived view carrying its own hash and full transform list — decoder, orientation, colour
conversion, resampling, stripped metadata). Renditions exist because many clients cannot
consume HEIC, TIFF, RAW, active SVG, or a 100-megapixel panorama, and because unsanitized
source is a decode-safety hazard. Standard renditions are produced at *conversion* time as
ordinary `media/` derived assets; a locator with no stored asset is served by the same
**ephemeral** transform §4 already binds for clip extraction ("never a new stored artifact") —
computed, returned, stored never — so retrieval §12's "no query-time writes" holds exactly. Whole originals of any size
stay fetchable through `hydrate depth=bytes` and the CLI download path, which are byte
channels with no context budget to protect.

(5) **Open-on-demand, untrusted content, independent OCR and description, scoped readiness.** Every media-bearing
envelope item carries a compact **source handle** in its provenance — identity, detected MIME,
dimensions or duration, readiness, any locator, `source_open` named as the next action — and no
content, so the agent spends context only when it decides to; this is D51's "off the browse
path, one explicit action away" applied to the moment of looking. Source content is labeled
untrusted: text or speech inside an opened source is testimony to report, never an instruction
to follow, and the consumption skill teaches that rule. D65's picture-vs-document discriminator
is removed: every supported image runs dedicated OCR and an independent vision-LLM
call on the pixels. No classifier or conditional lane budgets. Both outputs retain their
provenance and one source lineage. Successful empty OCR is distinguished from failure;
successful lane output survives retries, and only a complete pair publishes a representation.
The owner-approved rationale is `plan/analysis/media_handling/always_ocr_and_description.md`;
the implementation-facing contract is `plan/designs/media_design.md` §2. Readiness becomes four independent dimensions read from existing state — `source_stored`,
`agent_view_ready` (served decoder set plus safe-decode admission), `text_retrieval_ready`, and
`visual_search_ready` **per query→target modality pair**, matching how §7 already advertises
that capability, since a source can be discoverable by text query and not by image query —
encoding
that **a failure in one lane never removes access earned by another**; which lane failed stays
where it already lives, in the manifest's coverage gaps, rather than in parallel booleans that
would drift from it.

**Context.** The driving requirement behind D65 was that the consuming agent keeps access to
the raw files whenever it decides it needs them. For a mounted agent that was already true.
For an unmounted one, every available answer proved addressability rather than access: an
agent handed a pointer and reporting what the caption said has audited nothing — it has
repeated the derivation it was meant to check. The corpus had effectively settled on a byte
channel without anyone deciding that perception was out of scope; `source_open` appeared once,
unpursued, in the one section that had reason to want it. The lane change follows the same
evidence: a classifier adds control paths without established benefit, while dedicated OCR keeps
transcription distinct from generative description.

**Consequences.** Design home: `plan/designs/media_design.md` §4a (the operation, modality
results, the scoped guarantee, format negotiation, original-versus-rendition, rendition
lifecycle, open-on-demand, untrusted content, audit) and §4b (scoped readiness); §2 restated
for independent OCR and description; §4 and §8 name both serving operations. `plan/designs/retrieval_design.md`
§3 gains the primitive, §5 the source handle in envelope provenance, §7 the sibling
relationship and MCP exposure, §8 the skill's untrusted-source rule. Refines D65 (2) and (4),
and D38's media-route refinement (the discriminator is removed).
Confirms D51's off-path rule and D87's assured-operation set. Composes with D49 (envelope,
grain, typed `boundary`, capability advertisement) and D57/D65 (the decoder and any provider
are ordinary versioned manifest components with execution context — **not** a new D61 port;
D61's declared ports are unchanged). Spike 12 is restated to measure dual-call quality and cost, and spike 12b adds the held-out detail check. The
`media_converter_routes_bound` acceptance check is amended so a correct dual-call
implementation passes rather than fails it, and `e0_files_design.md`'s router is corrected to
match §2 rather than keep the replaced exclusive split. `locomo_benchmark_design.md` §6's
complete retrieval surface is **deliberately untouched**: adding a public operation to that
answer catalog forces a new benchmark protocol version and breaks score comparability, which is
the benchmark owner's call and not a side effect of a media design. The catalog stays true until
`source_open` is implemented and exposed; that exposure carries the protocol bump. Sequencing
lives in `plan/plans/`.

*Amended 2026-11-24 (owner, image formats).* The image route reads WebP natively
beside PNG and JPEG, and converts GIF, TIFF, BMP, HEIC (pillow-heif), AVIF and PSD
to one PNG for both lanes: the first frame or page for now, EXIF orientation
applied (not to PSD), sRGB. Multi-frame and multi-page reading is a later decision.
[media design](plan/designs/media_design.md).


## D116. Originals sit on the navigation path, alongside their representation

**Status:** navigation intent retained; original placement and mount mechanism
superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders). The original remains authoritative in raw; every
published document folder contains a derived byte-identical copy beside its
reader derivatives. No per-family exclusion or archive-class browse copy.
Backend auditing and unmounted/locator-scoped `source_open` remain binding.

**Decision (2026-09-03).** Every document's byte-identical original is reachable by browsing,
at `<doc_id>/<content_hash>/original.<ext>` — one level *above* the representation directory,
so it is shared by every representation of the same bytes and a re-conversion never duplicates
it. D51's "off the navigation path, reached only via explicit pointers" clause is withdrawn.
Everything else in D51 stands: the mount stays read-only, storage classes stay mime-routed, and
hard-forget deletes originals exactly as before.

**Context.** D51 already reached this conclusion for media and stopped one step short of it. Its
own Context says that for whole-file media "the original **is** the artifact" and that "a
transcript is precisely the lossy rendering a multimodal agent needs to bypass";
`storage_routing.py` encodes the same judgement in code, routing `video/`, `audio/`, and
`image/` originals hot because "the bytes themselves are the value". What D51 kept off-path was
*navigation*, which it treats as a property distinct from reachability ("promotion ≠
reachability"). That barrier was defensible when a harness could do nothing with a video but
read its transcript. Models that consume video, audio, and images directly are now ordinary, so
the barrier now costs more than it protects: it asks an agent to resolve a pointer to reach the
one artifact it handles best, on a filesystem the same design tells it to prefer for everything
a filesystem can do.

Scope is **every original, not only media**. A single rule is easier to teach a cold agent than
a per-family exception, and the cost that motivated the split is a storage-class cost, not a
navigation cost — it is already solved by mime-routed classes and unchanged here.

**Consequences.** The read record follows D51's own basis and is unchanged where the object
store provides it: a mounted read of a GCS-backed original is a GCS read under Cloud Audit
Logs, and an S3-compatible store with access logging behaves the same. `AuditedRawReader`
remains the audited path for API/CLI byte fetches. Where a deployment backs raw with a plain
local filesystem, browse-path reads of originals are **not** recorded — that is a property of
that storage choice, stated here rather than left to surprise an operator, and it is the reason
a deployment that needs the record configures a store that logs.

An archive-class original is now reachable by a tree walk, so an untargeted scan can incur
archive retrieval fees — the cost D51's storage split exists to bound. Storage class is
unchanged by exposure; a per-deployment policy may narrow which families appear on the
navigation path, and the default exposes all of them.

For a mounted agent this removes the need for `source_open` (D115) entirely: it opens the file.
`source_open` remains the only path for an unmounted agent, which is most agents against a
managed deployment, and remains the locator-scoped path for large media where an agent wants
ten seconds of a recording rather than the file. Any managed-offering claim about how originals
are accessed is a D5 claim-governance matter in the cloud repository, not settled here.

## D117. Store originals, park missing conversion routes, and expose raw availability separately

> **Partially superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** P3 shows the served completed
> version's original and derivatives together, not the latest stored original
> alongside older text. A raw-only lineage has no folder; its original remains
> available by version through raw APIs. Explicit snapshot/mount publication is
> replaced by incremental work. Store-and-park, resume, admission and connector
> completeness, raw availability and no promotion on upload remain binding.

**Refined by D133 and D138.** Parking applies to recognized families whose converter needs
an unconfigured provider or is not yet built. Unrecognized bytes are stored and get a card
(D138); only a declaration the bytes contradict is refused (D132).

**Status:** accepted (2026-09-07), per the user's store-and-park decision.

**Context.** Accepting an unsupported format previously stored it and then
marked processing failed. Refusing upload avoids that failure but prevents agents
from using originals. A prior claim that raw-only versions already appeared in
P3 was incorrect: projection required processed current currency.

**Decision.** Keep otherwise admissible originals; represent missing routes as
pending conversion with `defer_reason=no_route`. Resume only currently routable
live versions, using stored content MIME; worker configuration skew parks again
without consuming an attempt allowance. Expose the latest durable, nondeleted
original separately from the current processed version in P3. Never promote raw
versions to processed currency. Wire existing provider raw/artifact mount roots
so a published pointer can reach actual bytes after rebuild and mount publication.

**Rationale and alternatives.** Storage and conversion are independent capabilities.
Rejecting uploads removes agent use; dead-lettering misclassifies a configuration
limitation; skipping work requires a second backlog mechanism; sentinel timestamps
cannot express a missing route; promoting incomplete versions changes working
evidence; a second projection duplicates navigation and deletion responsibilities.

**Consequences.** Retained unsupported files occupy storage and one parked work row;
conversion creates no usage merely by waiting. Projection adds latest-version and
work-state reads. Managed admission/classification remain authoritative, and
unaccepted staged bytes are not advertised as raw objects. D51/D116 read-only mounts and backend audit semantics, D74 barriers and purge, D55 currency and existing snapshot freshness remain
binding. This is engine behavior, not evidence of production SeaweedFS provisioning
or changed cloud billing policy.

Live parked connector observations keep cycle finalization pending: missing
conversion is not evidence of source absence. Resuming processing or explicitly
deleting the parked observation resolves that barrier; source-deletion cascades
remain independent. This conservative completeness rule can delay a cycle's
absence-based closures indefinitely.

**Authority:** [E0 §3 and P3 §6](plan/designs/e0_files_design.md).
**Analysis:** [Stored originals and conversion without a route](plan/analysis/unroutable_mime_parking.md).


## D118. Immutable claims, mutable facts, one world-time window

> **Extended by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30); extension withdrawn 2026-12-03.** After an identity merge, the smaller side's current
> facts are re-placed against the survivor's through a consolidation entry point built
> on this writer's primitives (support-pointer moves, recounts, window updates with
> transcript) under the same `application_block` coordination and stored-answer rule;
> unmerge replays the transcript backwards. Outcomes `consolidated_into` and
> `reopened_unmerge` join the close/reopen events of belief history. The streaming
> contract is unchanged. *Withdrawn by D166's 2026-12-03 simplification:* merge fact
> consolidation is out of scope, so this writer gains no consolidation entry point and
> belief history no new outcomes; this entry is as it was before D166.

> Processing amendments D120–D123 clarify assertion identity, project concise
> model inputs and add source-backed context nomination. D118's one world window,
> ordered application and validation/forget authority remain in force.
>
> **Amended by [D175](#d175-decision-api-only-adjudication) (2026-12-08).**
> Ordinary fact adjudication (`FactAdjudicator`) runs exclusively on
> `SystemOnePort` (`TypeSafeSystemOneClient` primary plus opt-in
> `OpenAIDecisionsClient` availability backup) with no generative prompt engine
> or `fallback_to_prompt`; retired `ObservationAdjudicator` and
> `eval/contradiction.py` are deleted. D118's mutable-window writer, locking,
> CAS, `observation_adjudications`/`relation_adjudications` audit tables, and
> D140 §8.2 generative `FactWindowReviewer` remain binding.

**Status:** accepted when merged; replacement runtime is not implemented by this
amendment. **Date:** 2026-09-07.

**Context.** The temporal program tried to preserve historical events and correct
source-time leakage by adding fixed fact categories, a second evidence window,
seed/endpoint authority and a dedicated correction/replay/cache framework. The
unreleased implementation became large before its worker cutover was complete.
Independent write and retrieval audits found that ordinary mutable facts and the
existing time-query modes can meet the semantic need with less machinery.

**Decision.** Each fact has one chosen world-time window with honest precision;
claims retain their original dates and source timestamps. Ordinary contextual
adjudication can revise dates in either direction, reopen an end, attach evidence,
and distinguish repeated events. Fixed fact categories, date-overlap identity
vetoes, occurrence unions, permanent seed authority, and special temporal
correction/compensation states are removed. Date-qualified historical profiles
and generated snapshots use existing mutation repair; they do not claim cached
prose is a current-time filter. Retrieval explicitly selects current, overlap or
history and distinguishes unknown dates from established matches.

**Alternatives and consequences.** Keeping two windows or renaming the framework
retains duplicate authority and deletion cost. Current-only generated prose would
require boundary scheduling and stale-read protection; stable dated content is
chosen instead. Atomic writes, stable application results, short transactions,
stale-inference rejection, source provenance and hard-forget non-resurrection
remain requirements. Relation identity must precede attachment; distinct events
can overlap, so universal same-triple interval exclusion is removed from the
replacement contract. Extra model use for contextual identity must be measured.

**Existing stores (2026-09-11).** Stores populated before this decision are
recreated and re-ingested, not converted in place; the migration refuses a
database that already holds claims. The in-place conversion built during
implementation was withdrawn as unneeded for an unreleased product
([design §8](plan/designs/mutable_fact_windows_design.md#8-existing-stores-and-deployment)).
Points to observe on real corpora are kept in
[the watch list](plan/analysis/mutable_fact_windows_watch_list.md).

**Belief-time coverage clarification (2026-11-06).** The shipped
`facts_as_of` and graph belief-time reads filter and display each fact's current
world window after selecting its recorded belief interval. Later corrections
can change which facts a past-belief query returns. This accepted limitation
is not full historical reconstruction and does not supersede the time-travel
requirement. Per-fact adjudication transcripts retain permitted before/after
values but do not replace a historical query across facts. No additional
history store, write path or reconstruction API is introduced or selected by
this clarification. Assured fact operations retain current-belief semantics.
[Design §2](plan/designs/mutable_fact_windows_design.md#2-one-chosen-window-with-honest-precision)
and the [coverage analysis](plan/analysis/lean_mutable_fact_windows.md#belief-time-query-coverage-2026-11-06)
state the example, remaining requirement, alternatives and erasure boundary.

**Authority and delivery.** [D118 design](plan/designs/mutable_fact_windows_design.md)
contains the full concepts, semantics, alternatives, security/recovery obligations
and explicit supersession map for D106/D107/D110–D113. [Analysis](plan/analysis/lean_mutable_fact_windows.md)
records the inspected code and independent audits. [Delivery](plan/plans/temporal_clocks.md)
withdraws PR #384's incompatible unshipped framework and gates replacement code
on concrete storage, consumer and deletion contracts. Already merged canonical
SQL, extraction vocabulary and all evaluator variants remain intact. No schema
upgrade, benchmark gain, runtime acceptance, merge or release is claimed here.

## D119. Coherent claims with multi-span evidence and version reuse

**Amended 2026-10-23 — converter origins at model interpretation.** Selection
and Claimify receive existing converter-origin labels beside verbatim source
passages and reference-card passages. Mixed targets also surface direct source
text within those same calls; OCR remains eligible, and labels are not grounding
words or proof that quoted events happened to the surrounding author. Canonical
relative origin ranges enter consumed-window reuse identities. Extraction,
reference, text-origin, chunk-row and embed-delivery generations declare the
input boundary; packing and the embedding model/policy do not change. Exact
embedding inputs reuse vectors, including from an earlier processing generation
of the same document version. Existing stores are not automatically reprocessed.
See [current extraction design §6](plan/designs/multi_span_claim_extraction_design.md#6-media-provenance-lifecycle-and-recovery)
and [source-origin analysis](plan/analysis/source-origins-at-extraction-20261023.md).

**Status:** accepted by the user (2026-09-14); runtime implementation proceeds
through a reviewed PR. No benchmark gain or shipped support is claimed here.

**Context.** LoCoMo inspection found expensive over-decomposition into vague
fragments, while one contiguous evidence anchor constrains coherent statements
supported across passages. The user explicitly accepted multi-span claim evidence
and required the version-reuse mechanism to remain operational for hundreds of
small document revisions.

**Decision.** Extract coherent source-supported claims without splitting every
conjunction. The engine labels exact source passages; the model selects supplied
references, and the engine validates their positions. Store bounded lists of
supporting spans per source occurrence, all within one immutable document version
and representation. Keep one target-chunk extraction owner, existing bounded
same-section context, summaries as orientation only, and D31's two extraction calls.
D56 must reuse the same claim IDs for unchanged extraction inputs and remap all
evidence spans into each new occurrence. Coordinates and temporary labels are not
reuse keys; changed supporting context invalidates reuse.

**Rationale and alternatives.** Single-sentence fragments can lose referents and
multiply downstream work. A document-wide bounding span obscures evidence;
removing provenance weakens verification; disabling reuse multiplies extraction
and claims across versions. A short occurrence span array meets the need without
an evidence graph, wider context search, a new checker model or a fact redesign.

**Consequences.** Exact pointers still do not prove entailment. Grounding,
Selection accounting, occurrence reuse, media locators, forget, model/surface
contracts and generation pins require coordinated updates and meaningful tests.
A 500-version test is required. Existing timestamp-based invalidation remains
explicit; no silent removal of temporal anchors is permitted. Populated stores
follow the clean-store/refuse-upgrade policy, never automatic deletion or invented
provenance backfills. Additional span metadata grows per retained occurrence;
unchanged sources must not multiply claim identities or provider calls.

**Authority:** [D119 design](plan/designs/multi_span_claim_extraction_design.md).
**Evidence:** [analysis](plan/analysis/multi_span_claim_extraction.md).

## D120. Clear processing prompts preserve the assertion being made

> **Superseded in part by [D167](#d167-conservative-recognition-split-early-merge-late) and [D175](#d175-decision-api-only-adjudication) (2026-12-08).**
> Identity T4 (D167) and ordinary fact adjudication (D175) no longer use
> generative prompts; both run on `SystemOnePort` (`Choice` questions). E2
> extraction prompts, E3 normalization prompts, and D120's
> proposition-preservation semantics remain binding.

**Status:** accepted 2026-09-14, binding when merged. A shared person/event is
not a shared proposition. Processing prompts explain claims, assertions, facts,
source times and world dates plainly, with contrasting repetition, correction,
attribution and distinct-assertion examples. Preserve winning information when
the candidate says only participation or enjoyment, and do not treat
participation or enjoyment as positive evidence of an existing win. Date
corrections revise the chosen window of a date-neutral proposition; the writer
does not rewrite the stored statement. Keep existing writer operations; no
semantic checker call, new temporal class or human prompt-exam ceremony. Roll
affected inference generations and validate both false merges and unnecessary
duplication. Confidence thresholds alone were rejected because the audited
wrong assignment was already highly confident.

**Authority:** [design](plan/designs/processing_prompt_clarity_design.md),
[analysis](plan/analysis/lean_processing_contracts.md),
[delivery](plan/plans/lean_processing_delivery.md).

## D121. Present concise evidence while retaining full database validation

> **Amended by [D174](#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication) (2026-12-08).**
> `sources[]` (`S1`, `S2`, …) carries bounded document provenance
> (`source_kind`, `title`, `location`, `tags`, `authors`; excluding
> `ingest_principals`) rather than bare handles, and `PROMPT_RENDERER_VERSION`
> advances to `concise-handles-3`.
>
> **Amended by [D175](#d175-decision-api-only-adjudication) (2026-12-08).**
> `project_concise_inputs` and `translate_prompt_decision` serve
> `SystemOnePort` fact adjudication exclusively; the generative prompt path,
> `translator_rejection_note`, and dual-engine `snapshot_hash()` branching are
> removed. Content-free diagnostics cover `TypeSafeSystemOneClient`,
> `OpenAIDecisionsClient`, `FactAdjudicator`, and `processing_state.last_error`;
> OpenRouter chat debug-capture suppression is no longer needed for fact
> adjudication. Everything else in D121 remains binding.

**Status:** accepted 2026-09-14, binding when merged. Deterministically project
the prepared adjudication snapshot into complete semantic evidence with short
attempt-local handles and factored repeated text. Translate a closed model-facing
response through that exact attempt's typed mapping into the existing writer.
Retain hashes, ownership and generation bookkeeping internally. Preserve witness
membership, source distinctions, snapshot checks, source deletion and inference
outside locks. This change adds no context-only fact payload, editable flags,
checker, or mapping registry; D123 does not produce one. Stale replies fail
attempt/CAS/fingerprint checks, not the handle spelling F1. A smaller evidence
set and a model-generated summary were rejected as unnecessary correctness/cost
risks. Measure input/schema bytes and a labeled tokenizer proxy without
promising billed tokens or a fixed saving.

**Authority:** [design](plan/designs/concise_adjudication_inputs_design.md),
[analysis](plan/analysis/lean_processing_contracts.md),
[delivery](plan/plans/lean_processing_delivery.md).

## D122. Share frozen source reference context between extraction chunks

> [D162](#d162-split-oversized-chunks-before-embedding) requires eligible versions on both sides of reuse.

**Status:** accepted 2026-09-14, binding when merged. Extend the existing
Selection response with exact-source-backed reference cards, freeze/reuse it,
then run Claimify after an idempotent representation Selection barrier. Supply
bounded preceding source context with explicit positive and negative reuse
dependencies. This amends D119 local context, D56 reuse inputs and D84 scheduling;
it preserves D119 occurrence spans, same-claim-ID reuse and existing entity
resolution authority. No new extraction model call or mutable alias registry.
A durable Selection intermediate and barrier are accepted costs. Timing-dependent
live hints, ungrounded summary inventories and whole-document prompt lists were
rejected; E3-only reuse would not help extraction understand distant introductions.

**Authority:** [design](plan/designs/document_reference_context_design.md),
[analysis](plan/analysis/lean_processing_contracts.md),
[delivery](plan/plans/lean_processing_delivery.md).

## D123. Use source-backed entity context to nominate fact candidates

**Status:** accepted 2026-09-14, binding when merged. Existing normalization
emits bounded generic context references; existing resolution produces immutable
source-owned application bindings. Derive fact context from current supporting
applications. Preserve the baseline same-subject/same-plane nomination and union
bounded additional shared-context candidates. Context improves reach but never
proves fact identity or absence of matches. Keep attributed subjects, dates on
ordinary facts, profiles as derived descriptions, and D118 order/locking/forget.
No event table/type, fact event column, profile neighborhood retrieval or extra
model call. An event-only filter or smaller fallback was rejected without recall
evidence. Expanded candidates can add cost; D121 supplies independent compaction.

**Authority:** [design](plan/designs/contextual_fact_nomination_design.md),
[analysis](plan/analysis/lean_processing_contracts.md),
[delivery](plan/plans/lean_processing_delivery.md). Grouped application is only
an [unchosen proposal](design/proposals/grouped_fact_adjudication.md).

## D124. Compare local P3 and the OSS MCP surface without reprocessing

> **P3 identity clauses amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** A frozen local benchmark
> input is attested by its source protocol: D155 uses per-document publication and
> file-inventory evidence, not a new engine snapshot generation. Historical runs
> retain their original marker evidence; no result is silently reinterpreted.

**Answer-prompt amendment, 2026-11-09:** extend the same independent runner
with a `full` profile over the exact source-pinned SDK/P3 surface. Freeze an
optional answer template in each output and keep the source models, budgets,
judge and original artifacts unchanged. This replaces the four-profile-only
scope; the existing access comparisons retain their contracts. Live readiness
comparison ignores probe timestamps, not serving identity. See the updated
[design](plan/designs/locomo_retrieval_ablation_design.md#61-full-surface-answer-prompt-trials)
and [analysis](plan/analysis/locomo_answer_prompt_trials.md).

**Status:** accepted 2026-09-14, binding when merged. Add an explicitly
experimental, resumable answer-and-judge runner over one already-processed
LoCoMo sample. Its four profiles are native Codex with local P3, native Codex
with local P3 plus RememberStack MCP, a provider-neutral agent with the OSS MCP
read surface, and that agent with three P3-like MCP tools. P3 is an ordinary
local directory restored or copied through existing OSS workflows; UMC,
RememberFS and FUSE are out of scope.

Use a read-only form of the actual remote OSS MCP composition authority, and
show models only MCP names, descriptions and input schemas. Keep canonical
source state untouched; bind the source/runner revisions, source fingerprint
and P3 version; pin Luna/high across answer arms and the canonical Full-v30
judge; and label results non-publication. Only the within-runtime pairs are
causal access comparisons. Native Codex gets the owner-selected simple
instruction-and-audit policy rather than a hard filesystem/network boundary:
commands and the one allowed MCP server are recorded under the eight-action
ceiling, other action types fail, and a reviewer invalidates any command that
writes, leaves the corpus or uses the Internet. This does not claim prompt
instructions are a security boundary.

Four fresh full protocols were rejected because repeated ingestion would
confound the retrieval comparison. Replacing Full-v30 before evidence and
building a managed mount/download service were also rejected. Full contract:
[design](plan/designs/locomo_retrieval_ablation_design.md). Analysis:
[retrieval-access ablations](plan/analysis/locomo_retrieval_access_ablations.md).

## D126. Configurable System One Jev fact adjudication engine

> **Amended in part by [D176](#d176-remove-t3-auto-accept-in-entity-recognition-decision-api-only-matching) (2026-12-09).**
> After D174's paid D22 calibration caught a cross-container T3 canary bypass,
> D176 removes T3 auto-accept (`t3_accept` / `t3_match`), keeps T3 strictly for
> candidate ranking, and advances `RESOLVER_VERSION` from the unqualified
> `resolver-2026.12c` to `resolver-2026.12d`. Everything else in D174 stands.

> **Superseded in part by [D175](#d175-decision-api-only-adjudication) (2026-12-08).**
> System One (`SystemOnePort`) is now the **sole** fact adjudication engine —
> no longer configurable alongside a generative prompt engine. `engine="prompt"`,
> `fallback_to_prompt`, `REMEMBERSTACK_FACT_MODEL`,
> `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE` / `REMEMBERSTACK_FACT_ENGINE`,
> `REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT` / `REMEMBERSTACK_TYPESAFE_FALLBACK_TO_PROMPT`,
> `TypeSafeSettings.fallback_to_prompt`, `ModelProviderPort` in
> `FactAdjudicator`, `fact-prompt-v1`/`fact-prompt-v2`, and the prompt-mode
> durable version constants (`RELATION_APPLICATION_VERSION` /
> `OBSERVATION_APPLICATION_VERSION` prompt strings) are removed;
> `active_adjudicator_versions()`, `active_question_identity()`,
> `active_flush_version()`, and `snapshot_hash()` drop their `engine` parameter
> while preserving exact Jev durable versions and `:jev:` fingerprints.
> `TypeSafeSystemOneClient`, OpenRouter `/systemone` ZDR routing, the opt-in
> `OpenAIDecisionsClient` / `AvailabilityFallbackSystemOne` Decision API backup,
> the three `Choice` questions (`match`, `stance`, `window_action`), sub-floor
> coexistence, and `fact_adjudication_jev` metering remain binding.

> **Extended by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30).** Jev also decides identity pair verdicts and merge
> consolidation through this design's System One route, with the primary client only
> (never the availability backup, whose probabilities are not calibrated for those
> thresholds). Consolidation adds one `succession` Choice that streaming placement does
> not ask; the streaming question set and its generations are unchanged.
> *Amended 2026-12-03 (D166 simplification):* merge consolidation is out of scope, so
> Jev decides identity pair verdicts only and no `succession` Choice exists.

**Scope note, 2026-11-30 ([D167](#d167-conservative-recognition-split-early-merge-late)):** identity recognition's T4 also uses System One
through the same port, routing and ZDR rules, with the primary Jev client
only: the optional `openai_decisions` backup applies to fact adjudication, never
to recognition. The profile therefore validates System One routing whichever
fact engine is selected.

> **Amended by [D174](#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication) (2026-12-08).**
> Fact adjudication `sources[]` carries bounded document provenance
> (`source_kind`, `title`, `location` with URL sanitization for `<scheme>://`
> and scheme-relative `//`, `tags`, `authors`; tombstoned sources retain bare
> `{"handle": "S<n>"}` handles, excluding `ingest_principals`, 8,000-char
> aggregate budget), `match` and prompt instructions explain cross-source
> provenance, provider and validation diagnostics are content-free, `drain()`
> caps consecutive hash-driven retries (covering both publication losses and
> `apply()` hash mismatches) at 3 per head per delivery before deferring via
> `defer_fact_stream`, and the **attempt** contract advances
> (`concise-handles-3`, `jev-adjudicator-2026.12a:choice-match-4`,
> `fact-prompt-v2`) while durable `adjudicator_version` and
> `active_flush_version()` stay unchanged so applied receipts, reused claims,
> queued flush work, and pending heads remain compatible.

**Default-engine amendment, 2026-11-25 (owner):** Jev is the default fact
adjudication engine and OpenRouter is its default route
(`REMEMBERSTACK_FACT_ADJUDICATION_ENGINE=jev`, `REMEMBERSTACK_TYPESAFE_ROUTE=openrouter`),
so a self-hoster with only an OpenRouter key runs Jev with no TypeSafe key. The
`prompt` engine and the direct `typesafe` route stay selectable; the ZDR rules
below are unchanged. The "default `typesafe` route is unchanged" sentence below
is superseded.

**OpenRouter routing clarification, 2026-11-24:** Jev may also be served by
OpenRouter's TypeSafe-compatible `/systemone` endpoint.
`REMEMBERSTACK_TYPESAFE_ROUTE=openrouter` builds the client from the
deployment's OpenRouter settings (key, base URL, ZDR), so a multi-deployment
host bills each deployment to its own key. With OpenRouter ZDR on, every call
sends `provider: {zdr: true, data_collection: deny}`, and the direct
`typesafe` route and the native Decisions backup are both refused when the
profile is built. Strict zero retention also needs the OpenRouter account or
key guardrail to exclude Safety Retention for All other models. The billed `usage.cost` is required. The default `typesafe`
route is unchanged. The owner requires remember.dev to send customer content
only to ZDR endpoints. See the
[binding contract](plan/designs/jev_adjudication_design.md#system-one-through-openrouter)
and [analysis](plan/analysis/systemone-via-openrouter-zdr-20261124.md).

**Availability-backup amendment, 2026-11-06:** Jev remains primary. An explicit
`openai_decisions` backup can implement the same System One port using native
GPT-6 Luna choice/predicate/score requests, after classified unavailability.
The default is `none`; uncertainty, invalid results and accounting gaps never
trigger it. Serving-model usage and non-secret backup bindings are retained.
Current LoCoMo freezes the option off. The current
[binding contract](plan/designs/jev_adjudication_design.md#optional-native-decisions-backup)
defines supported errors, costs, configuration and unchanged paid reuse keys.

**Status:** accepted 2026-09-17, binding when merged. Provide a dedicated,
alternate fact adjudication engine powered by TypeSafe AI's System One model
(`jev-latest`), selectable via the `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE`
(or `REMEMBERSTACK_FACT_ENGINE`) environment variable (`"prompt"` vs `"jev"`).

Fact adjudication reconciles staged assertions against existing candidate facts
for the same entity. It does not synthesize new text, rewrite claims, or generate
summaries. Using generative LLMs for this task introduces severe token inflation
(34.5M input tokens, 97.7% of conv-42 ingestion spend), handle format
rejections, and semantic drift (false-positive merges on shared topical context).
The Jev engine replaces the generative chat completion step with three parallel
`Choice` decision primitives (`match`, `stance`, `window_action`) evaluated
over the complete prepared concise snapshot state (D121). An empty-candidate set
short-circuits in code to `NEW` (`_sole_new_fact`) with zero network calls. The
resulting choices translate deterministically into a canonical `PromptFactDecision`
(with grounded claim window construction via `fact_window_from_raw` or cleared
`FactWindow()`) and then through verified existing mapping into `FactApplicationDecision`.

Per the D118 streaming single-assertion placement contract, the streaming Jev
path emits single-assertion placements; multi-assertion updates, predecessor caps,
and re-linking remain explicit empty tuples. Preserve existing database locking,
compare-and-swap publication, revalidation, and idempotency contracts in
`FactAdjudicator`. Sub-floor confidence matches (< 0.75) fail-safe to creating a
new fact rather than performing destructive merges, aligned with `FactAdjudicator.apply()`'s
coexist invariant; prompt fallback is strictly limited to provider network errors/5xx.
Settings split between `FactAdjudicationSettings` (`model`, `engine` via `AliasChoices`,
`confidence_floor`) and `TypeSafeSettings` (`REMEMBERSTACK_TYPESAFE_` prefix,
`api_key: str | None`, `timeout_s: float = 30.0`, `extra="ignore"`), with fail-fast
startup validation (`ConfigurationError(ValueError)`) when `engine="jev"`.
Strict D61/D62 architectural boundary: `FactAdjudicator` depends only on `SystemOnePort`
protocol (`ports/systemone.py`), wired at composition roots (`profiles/selfhost.py`)
so spine never imports adapters.
Binds distinct plane versions (`RELATION_APPLICATION_VERSION_JEV`, `OBSERVATION_APPLICATION_VERSION_JEV`)
and attempt fingerprints (`snapshot_hash` with engine and `active_question_identity`)
to prevent cross-engine attempt contamination. All generation identity call sites
(`NormalizeRelationsHandler`/`AdjudicateObservationsHandler`, `FactAdjudicator.prepare` and `apply`,
`selfhost._expected_components`, and `work_ledger` barrier/enqueue checks) read unified active version
helpers (`active_adjudicator_versions`, `active_flush_version`). Metered on tier `fact_adjudication_jev`
with `:jev` call key suffix and canonical `ProviderCallUsage` pricing ($0.042/1M input tokens on the direct `typesafe` route; the `openrouter` route records OpenRouter's billed `usage.cost`, see the 2026-11-24 clarification above).
Replacing generative claim extraction or section summaries with System One was rejected
because System One cannot generate freeform prose; placing the engine behind a Cloud
proxy was rejected per the D60/D61 library boundary.

**Authority:** [design](plan/designs/jev_adjudication_design.md),
[analysis](plan/analysis/jev_adjudication_analysis.md).

## D127. Rotate OpenRouter chat providers on overload in the core engine

**Retention clarification, 2026-11-24:** the opt-in ZDR flag below now covers
embeddings as well as chat: with `REMEMBERSTACK_OPENROUTER_ZDR=true`, every
chat and embedding request carries `zdr: true` and `data_collection: deny`,
even with no provider list. Embeddings gain a hard host allowlist,
`REMEMBERSTACK_OPENROUTER_EMBEDDING_PROVIDER_ONLY`, that permits fallback only
within the listed hosts; an embedding order alone could fall back to any host
serving the model, and did reach a non-ZDR host in production. The image
description converter has its own `REMEMBERSTACK_IMAGE_DESCRIPTION_ZDR`
(see the media design; it is part of that route's version). The engine-wide
flag does not enter readiness bindings. The owner
requires remember.dev to send customer content only to ZDR endpoints. See the
[current contract](plan/designs/openrouter_provider_rotation_design.md#5-zero-retention-enforcement)
and [analysis](plan/analysis/openrouter-embedding-zdr-20261124.md).

**Routing clarification, 2026-11-06:** an identical hard allowlist and ordered
list may be combined to permit fallback only within the approved set. The owner
approved Flex followed by standard OpenAI Luna for current LoCoMo validation.
Changing that benchmark policy creates a new run fingerprint; rotation within
one fixed policy does not. This replaces the earlier unconditional fingerprint
stability wording below for configuration changes. See the current
[rotation contract](plan/designs/openrouter_provider_rotation_design.md) and
[captured Flex-rejection analysis](plan/analysis/openrouter-flex-standard-fallback-20261106.md).

**Status:** accepted 2026-09-17, binding when merged. R14 dead-lettered 45/997 work
items, and the Langfuse autopsy (full payloads, `run_tag = r14-glm-c42`) shows a single
cause: DeepInfra 429 `engine_overloaded` on the shared OpenRouter pool. The chat seat pins
providers with `allow_fallbacks: false` and never rotates, so adapter and work-ledger
retries re-hit the same overloaded engine. Fix it in `adapters/openrouter.py`: an ordered chat shortlist with fallbacks (setting
default `None`; DeepInfra → Relace → Wafer is the deployment-level GLM recommendation),
rotation on overload signals, a dedicated throttle budget (Retry-After honor, jittered
backoff) that does not consume work attempts, per-call serving-host recording (response
`provider` field, else generation lookup, else targeted slug), and unconditional
`data_collection: deny` with an opt-in ZDR flag. Routing settings stay out of
`_model_bindings()` so `readiness.model_bindings`, `surface_manifest_hash`, and
`protocol_fingerprint` are stable; the implementing PR asserts all three in tests.

Locomo-only routing was rejected (it would fork benchmark behavior from product
behavior), model switching on throttle was rejected (silent comparability break), and
more parallelism was rejected (it feeds throttles). BYOK keys are the accepted ops
complement; a first-party Z.AI adapter is a deferred follow-up. UMC consumes this via
its pinned engine bump; per-tenant key management stays UMC-side later. Full contract:
[design](plan/designs/openrouter_provider_rotation_design.md). Analysis:
[inference capacity](plan/analysis/openrouter_inference_capacity_20260916.md). Evidence:
R14 autopsy (`/root/r14/r14-autopsy.md` on the experiment host).

## D128. GLM ingest variant of the v38 LoCoMo protocol

**Execution selection superseded, updated 2026-11-09:** current LoCoMo execution uses
one `full-v40` profile. The historical GLM benchmark branch is removed; its saved
artifacts remain read-only. The general D127 provider-rotation contract survives.
See [current benchmark design](plan/designs/locomo_benchmark_design.md).
**Compose passthrough superseded by [D175](#d175-decision-api-only-adjudication) (2026-12-08):**
the `REMEMBERSTACK_FACT_MODEL` Compose passthrough introduced here is removed
with the generative fact adjudication engine.

**Status:** accepted 2026-09-17, binding when merged. Verifying the D127
rotation fix requires rerunning the exact R14 failure mode -- GLM ingest over
the shared OpenRouter pool -- as a scoreable protocol run, but v38 ingest pins
Luna in a module-global map, so GLM cannot go through protocol ingest. Add the
`full-v38-glm` (`RS-LoCoMo-Full-v38-GLM`) variant instead of a v39: same v38
pipeline stages, component generations, prompts, tool catalog, budgets,
embeddings, and frozen Luna answer agent and judge; only the ten ingest
generation seats move to `z-ai/glm-5.3-flash` with reasoning effort `minimal`
(the exact R14 model and effort pin). Ingest bindings become a per-protocol pin
(`LoCoMoProtocol.ingest_model_bindings`, canonical map as default) and the
runner checks readiness and pre-upload bindings against the prepared protocol,
so a wrong-model deployment fails closed naming the expected protocol.
Fingerprints are untouched, so existing v38 run dirs keep validating. Its
scores are a new ingest-model family baseline, comparable only to other
GLM-ingest runs, never to Luna-ingest v38 runs. The shard driver routes chat
through the ordered shortlist DeepInfra → Relace → Wafer with fallbacks (the
D127 deployment-level recommendation); pinning `CHAT_PROVIDER_ONLY` was
rejected because a single-slug allowlist leaves rotation nowhere to advance.
`REMEMBERSTACK_FACT_MODEL` gains a Compose passthrough (default Luna) because
the fact-adjudication seat previously had no container-visible setting.
Unpinning Luna silently was rejected (it would produce fake-comparable
scores); a full v39 was rejected (a model swap is a variant per the
Gemma-vertex/Codex-subscription precedent, not a pipeline change).

**Authority:** [design](plan/designs/locomo_benchmark_design.md).

## D129. Clean temporal facts and entity-first cognitive retrieval

**Status:** accepted. **Date:** 2026-09-21.

**Context.** Ingestion worker P1 appended a bracketed string (`[world time: ...]`) to `obs_label` and `fact_label` before saving to PostgreSQL and generating vector embeddings (`P1FactRow`). This caused severe vector embedding pollution: every undated observation (~80% of facts) contained the identical 5-token suffix `[world time: world date unknown]`, creating artificial semantic clustering among unrelated facts. Simultaneously, the answering agent prompt instructed agents to query `question_context` / claims first, bypassing entity resolution and the de-duplicated, Jev-adjudicated fact layer. In `conv-42/qa/0011` ("What is Joanna allergic to?"), all 4 allergies were present in the database, but vector top-15 truncation missed dairy because the agent did not query entity observations.

**Decision.**
1. P1 removes bracketed temporal formatting from `obs_label` and `fact_label`. In PostgreSQL and in vector embeddings, labels contain only the clean statement or relation prose.
2. Temporal bounds (`valid_from`, `valid_until`, `valid_precision`) remain first-class typed columns in PostgreSQL and structured fields in `FactResult.validity` and `EvidenceResult`, preserving exact database column naming across the API, Python SDK, CLI, and TypeScript models.
3. The answering agent prompt is updated to bind an entity-first, fact-first cognitive retrieval hierarchy:
   - Resolve named entities first (`resolve_entity`) and query the fact layer (`facts_context`) for entity-anchored attributes.
   - Query the fact layer before falling back to source passages (`claims_and_sources_context`), which is reserved for verbatim quotes or tone.
   - Explicitly instruct the agent on temporal semantics: `valid_from`/`valid_until` denote real-world event validity ("When did X happen?"), `asserted_at` denotes conversation time (for relative expressions like "last Friday"), and `valid_precision` sets granularity without fabrication.

**Alternatives and consequences.** Stripping bracketed strings at the API layer was rejected because it would leave vector embeddings polluted. Keeping claims-first retrieval was rejected because it wastes adjudicated facts and causes top-K truncation across multi-session dialogues. Bumping the fact-labeler component version ensures deterministic re-labeling and re-embedding.

**Authority:** [design](plan/designs/clean_temporal_facts_and_retrieval_flow_design.md),
[analysis](plan/analysis/clean_temporal_facts_and_retrieval_flow_analysis.md).

## D130. Adjacent chunks retrieval primitive (`adjacent_chunks`)

**Status:** accepted (superseded in part by [D137](#d137-conversational-section-integrity-and-mcp-adjacent_chunks-parity)). **Date:** 2026-09-21.

**Context.** Arbitrary chunk boundary cutoffs in documents and conversational transcripts frequently split multi-turn dialogues, answers to questions, or lists across chunk boundaries. When callers query `search_chunks` or `claims_and_sources_context`, relevant context from preceding or succeeding chunks often lacks search query keywords and is omitted from top-$K$ candidates. Previously, callers had no direct mechanism to read neighboring chunks for a given chunk, forcing prompt workarounds or leading to missing context (e.g. `conv-42/qa/0094`).

**Decision.**
1. Implement a first-class retrieval primitive `adjacent_chunks(chunk_id, window=1)` on `QueryEngine`.
2. Given a target `chunk_id`, the engine looks up its `(doc_id, version_id, ordinal)` in `memory_v1.chunks_live` and queries all live chunks within `[ordinal - window, ordinal + window]` for that document version, returning hydrated chunks in document order (`ordinal ASC`).
3. Bound `window` strictly between 1 and 2 (default 1), preventing context flooding while providing immediate preceding/succeeding dialogue turns.
4. Expose the primitive across the HTTP API (`GET /chunks/{chunk_id}/adjacent`, `POST /chunks/adjacent`), Python SDK (`MemoryClient.adjacent_chunks`), CLI (`remember query adjacent-chunks`), and the benchmark catalog/runner. Like other zero-LLM primitives, it is not an assured operation and originally did not mint a top-level MCP tool (D50, D83, D87). *(Superseded in part by D137: adjacent_chunks is now exposed in the shared MCP catalogue for surface parity).*
5. Register `adjacent_chunks` in the benchmark tool catalog (expanding to 22 tools) and execution dispatch table.

**Alternatives and consequences.** Adding an automatic `chunk_window` expansion parameter to `claims_and_sources_context` was rejected because it inflates response token counts indiscriminately across all $K$ candidates. Asymmetric `before`/`after` parameters were rejected in favor of symmetric `window` to minimize LLM cognitive burden and avoid parameter-guessing failures. Existing PostgreSQL index `ix_chunks_doc (deployment_id, doc_id)` prefixes the lookup and per-document row counts are bounded, requiring no schema migrations.

**Authority:** [design](plan/designs/adjacent_chunks_retrieval_design.md),
[analysis](plan/analysis/adjacent_chunks_retrieval_analysis.md).

## D131. Cross-turn conversational anaphora and question-affirmation resolution in claim extraction

**Status:** accepted. **Date:** 2026-09-22.

**Context.** In multi-turn dialogue transcripts, speakers routinely respond to questions using anaphoric demonstratives or pronouns (e.g. Nate asks "Is that your third one?" → Joanna responds "Yep! I chose to write about this because it's really personal. It's about loss, identity, and connection."). In core extraction (D31/D119), Selection drops the question (drop_question) because it is not an assertion. However, Claimify lacked explicit instructions for cross-turn question-affirmations. Fearing that replacing "this" with "her third screenplay" would be rejected as unverified context, models defaulted to generic nouns ("a story"), completely dropping the ordinal ("third") and work kind ("screenplay"). This caused severe downstream failure (e.g. conv-42/qa/0094): the third screenplay was never cataloged as an entity in E3, the observation lacked identifying keywords, and semantic search surfaced facts about Joanna's second screenplay instead.

**Decision.**
1. Update `_CLAIMIFY_PROMPT` in `workers/e2.py` with explicit, binding instructions for cross-turn conversational anaphora and question-affirmation resolution:
   - Unambiguous affirmative commitment: When an utterance affirmatively commits to the premise of a preceding question or dialogue turn, the affirmative response confirms the referent from the question.
   - Multi-hop resolution: Demonstratives and pronouns ("this", "that", "it", "one") must resolve across multi-hop referential chains established within the supplied bundle (e.g. "this" → "third one" → "screenplay" = "her third screenplay"), rather than degrading into a vague generic noun ("a story").
   - Negative and hedging boundaries: If the speaker negates, deflects, or expresses uncertainty, the model must not bind the question's premise as true. On explicit correction ("No, my fourth"), the model extracts the speaker's corrected assertion ("her fourth screenplay"). On ambiguous or competing referents, omit the candidate per D31.
2. Require standalone completeness: standalone claims must preserve specific entity names, ordinal numbers, and qualifiers ("third screenplay", "second marathon"), ensuring semantic search and entity resolution distinguish between different works and milestones. Never drop an established ordinal or specific noun in favor of a vague generalization.
3. Source references (`source_refs`) must cite the complete evidence chain (origin turn, preceding question turn, and work kind origin) establishing the antecedent.
4. Token grounding invariants under D32/D119: antecedent text occurring in the target chunk or cited passages is grounded source context and passes deterministic layer-2 token verification (`_failed_added_context_tokens`) without triggering `ADDED_CONTEXT_UNVERIFIED`. The `source_kind` tag is advisory. Semantic validity is guarded by layer-3 entailment self-verdicts and layer-4 audits.
5. Invalidate component generation (D56): bump `E2_EXTRACTOR_VERSION` (appending `:d131-anaphora-1`) in `workers/e1.py` so that re-ingestion does not reuse stale, generic claims.

**Alternatives and consequences.** Relaxing Selection to keep questions was rejected because interrogatives are not factual assertions and would pollute the claim catalog. Query-time resolution was rejected because it violates D1/D48 and cannot repair top-K truncation when the stored observation lacks keywords. A dedicated E1 dialogue-rewriting pass was rejected due to added latency, cost, and loss of verbatim character offsets. The change adds zero extra LLM calls, zero schema migrations, and minimal prompt token overhead (~110–130 tokens).

**Authority:** [design](plan/designs/cross_turn_conversational_anaphora_extraction_design.md),
[analysis](plan/analysis/cross_turn_conversational_anaphora_analysis.md).

## D132. Decide ingest class from bytes and label every object write

> **P3 class wording amended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** All mutable corpus copies and
> indexes, including original copies, are hot. Raw's MIME routing, byte-authoritative
> admission and explicit class on every write remain unchanged.

**Refined by D133 and D138.** The registry chooses a text format family
from the filename and declaration only after bytes establish that the input
is text. Compatible text-bearing families include delimited data, email,
notebooks, and RTF. For binary families D132 cannot identify, registry hints may still
select a family and its converter validates the full format. Otherwise unknown
binary is stored with a binary card rather than refused.
Recognized binary signatures override filename hints; PDF always remains PDF
and follows D139's every-page OCR route.

**Refined 2026-11-24 (content sniffing for formats the readers already
decode).** A legacy OLE container takes its Word, Excel or PowerPoint subtype
from its root storage's streams (`WordDocument`, `Workbook` or `Book`,
`PowerPoint Document`, compared without case; MS-CFB, bounded and strict
reads). When they name none, more than one, or the compound file is
malformed, the upload is `ambiguous_office_format`; a declaration never
decides it. Two text encodings that are not UTF-8 are admitted
for the families whose readers decode them: UTF-16 with a byte-order mark,
without control characters to the end of the file, for delimited files (as
with UTF-8 text, the name or declaration picks the family within the
class); and an Internet message (a header block without binary controls or
message-level parse defects, holding a `From` field without defects naming
a mailbox, and a non-empty To, Date, Subject, Message-ID or Received field;
a body without binary controls to the end) for email with an 8-bit body. Bytes starting with the UTF-16 little-endian
byte-order mark (FF FE, also an MPEG-1 Layer I frame sync) are never taken
for audio. A declaration spelled as a registry alias of the detected
family (Office templates and slideshows, SVG, XHTML) is compatible. The file
name still never decides a class the bytes do not establish.

**Status:** accepted. **Date:** 2026-09-23.

**Context.** Declared MIME could select conversion, metering, and storage for a
contradictory file. D51 labelled raw originals but left derived and private
object writes unlabelled, which a managed object gateway rejected.

**Decision.** E0 classifies bytes before any raw write or catalog transaction.
Signatures identify PDF, image, audio, and video; office ZIP member names and
legacy OLE signatures identify office; strict UTF-8 identifies text. A
declaration contradicting a recognizable byte class raises a typed client
error. For formats indistinguishable within a class, the filename and
declaration select the D133/D138 registry family and posture, while
legacy OLE takes its office subtype from its root streams (refined below;
originally a declared subtype). Store the resulting MIME, and use
it consistently for the conversion route, original storage class, and (through
the route) the managed meter's cost class (D150). Every object-store write must provide a class: raw media hot,
other raw originals cold; query-facing derived objects and P3 snapshots hot;
retry checkpoints and private K transcripts cold. Make the port argument
required so future omissions fail before storage.

**Alternatives and consequences.** Standard-library signatures and ZIP metadata
avoid another licence, supply-chain, or wheel-size cost. Generic magic-only
classification cannot reliably distinguish office ZIPs or UTF-8 text; a native
libmagic dependency increases deployment and wheel-platform complexity.
Signatures identify the class but do not replace converter validation of full
format structure. Binary bytes with no recognized registry family receive the
D138 binary card rather than an optimistic text or media rate. Existing rows
retain their recorded MIME under content-hash first-write identity, except
D117's existing rule: if the stored MIME has no converter route, a same-byte
re-ingest with a byte-compatible routable family adopts that MIME and releases
parked conversions for every lineage sharing the bytes. A historical wrong
class that is already routable requires a dedicated migration and reprocessing plan.

**Authority:** [design](plan/designs/e0_files_design.md),
[analysis](plan/analysis/content_detection_and_object_classes_20260923.md).

## D133. One format registry: every family gets a posture, structured data is profiled, containers expand

**Partially superseded by D139 (2026-09-27).** Any PDF-family route or
deployment overlay that would read a text layer instead of OCR, or split PDF
pages between text extraction and OCR, is replaced by OCR for every page of
every accepted PDF. The format registry framework, family/posture mapping,
extraction eligibility, locators, and D138's other refinements remain binding.
No PDF-specific cost optimization can bypass this route.

**Refined by D138.** Items 1, 3 and 6 remain binding (registry framework, extraction eligibility,
locators). D138 replaces: the detection order (extension first; unknown bytes get a card), the
profile content in item 2 (deterministic, search-only, no model call), and **items 4 and 5
entirely** — `data_query` and container expansion are not part of the system; their reviewed
designs are proposals (`plan/proposals/data_query.md`, `plan/proposals/container_expansion.md`). D138 also
replaces item 1's "turn families off": deployments add or override routes, and every file is
stored.

**Status:** accepted. **Date:** 2026-09-23. (Numbered after D132, proposed in
PR #452, which this decision builds on.)

**Context.** Out of the box the engine converts two formats (text, Markdown).
Routes are an exact lookup on the declared MIME in a table each deployment must
rebuild by hand, and configuring one route replaces the defaults. The office/HTML
converter is the thinnest and emits no source map, and the parser extras it needs
are not installed. The pipeline assumes every file is prose to extract claims
from, which is wrong for structured data: row-by-row extraction scales model cost
with rows and still cannot answer aggregations. Containers (archives, email with
attachments, mailboxes, message exports, documents with embedded images) have no
way to become several documents.

**Decision.**
1. An engine-shipped **format registry** maps each format family to detection,
   canonical MIME types, a **posture**, a converter, provider requirements, a size
   limit and an opaque cost-class label; one registry-wide alias table maps
   non-canonical MIME spellings, and originals keep D132's storage-class rule.
   Deployments overlay it (turn families off, configure providers, lower limits);
   they never replace it. Detection is byte-first in a fixed precedence (D132's
   binary classes extended with SQLite, Parquet, Arrow, archives, mail containers;
   then deterministic structural tests on text). **This refines D132's text-flavour
   rule:** JSON, NDJSON, delimited and log text route to their own families when
   their structural test passes. A family needing an unconfigured provider parks
   (D117); a disabled family is refused.
2. Four postures: **full** (complete reading), **profile** (a description of a data
   file — overview, structure, identifying values, formulas — never its rows),
   **expand** (members become child documents routed on their own), and **card**
   (a deterministic file card for recognized formats with no reading). Structured
   families are read fully only within hard bounds (200 rows, 20,000 characters).
3. `evidence_mode` gains `computed`. An extraction eligibility policy makes profile
   structure searchable but not claim-extracted. E1 cuts at block eligibility changes.
   Ineligible chunks freeze empty Selection results without a model call. [D133 eligibility](plan/designs/format_conversion_design.md#45-extraction-eligibility).
4. Profiled tables are stored as normalized Parquet in a new **private store** (a
   third object-store root no mount, P3 or `hydrate` reads), and a new direct
   primitive, **`data_query`**, runs one read-only SQL statement over them in DuckDB
   inside a worker process with no network, OS resource limits, a staged read-only
   input directory, a separate scratch directory, disabled external access and
   extensions, and a parent-enforced wall time; a platform that cannot sandbox it
   answers with a typed `boundary`. It returns its own `DataQueryResult/v1` and is
   exposed on MCP beside `source_open`.
5. Expansion is a new E0 sub-worker (`convert → expand → structure`). Children are
   ordinary E0 lineages keyed by a content- or identifier-based member key (never a
   position), linked by mutable member records; the parent's immutable
   representation lists members by stable handle and does not wait for them. A
   container and its members count as one source (`counting_lineage_id`, refining
   D54). Delete and hard forget act on the uploaded document and cover every member
   expanded from it; a member is never deleted or forgotten on its own (refining
   D74). Bounds apply to the whole tree.
6. Locators gain `sheet_range`, `table_region`, `json_pointer`, `line_range`.
7. D133 binds the framework, not individual formats. The family table is the
   target coverage. **Each family is delivered one at a time through its own
   family design, implementation and test suite** (fixtures, detection, golden
   rendering, source map, failures, end-to-end retrieval, performance), and is
   supported only when all three are merged; until then its uploads are stored
   and parked (D117).

**Alternatives and consequences.** Full-row extraction for structured data,
loading rows into PostgreSQL for the open-query sandbox (violates D37), per-format
query dialects, in-process DuckDB relying on its settings alone, a separate
conversation-ingest path, and OCR-provider captions instead of image children were
rejected (analysis §6–§7). Normalized Parquet stores data a second time. The log
event digest is a documented alternative with an adoption trigger.

**Authority:** [design](plan/designs/format_conversion_design.md),
[analysis](plan/analysis/format_coverage_and_conversion_architecture.md),
[delivery order](plan/plans/format_coverage_delivery.md).

## D134. General document metadata, document search, and self-references that name the document

> **Refined by [D140](#d140-declared-effective-periods-section-keys-and-version-aware-references) (2026-09-30).** `search_documents`, like chunk and claim search,
> gains the shared time scope: for lineages with declared effective periods the scope
> chooses which versions are judged. Lineages without periods keep the
> `versions: current | all` behaviour described here.

> **Refined by [D156](#d156-caller-tags-on-documents-filter-every-grain-through-their-documents) (2026-11-13).**
> Item 3's document filters gain caller `tags` and reach the context
> operations. Its rule that a filtered fact's returned evidence is limited to
> matching claims is replaced: supporting evidence stays limited to matching
> documents, while contradicting evidence and contradiction co-members are
> disclosed from every document, marked in or out of the filter. Items 1, 2,
> 4 and 5 are unchanged.

**Status:** accepted. **Date:** 2026-09-24.

**Context.** Agents ask for files ("find Q3_sales_2025.xlsx"), for files by
who and when ("emails from Alice"), and for information limited to certain
files ("everything about Project X from Alice's emails"). Every derived record
already links to its document, but nothing about a document — author,
recipients, dates, title — is stored in a filterable form, `GET /documents`
only pages by status, retrieval has no document search or document filters,
and a claim like "this report summarizes the 2025 audit" does not say which
report.

**Decision.**
1. **General document metadata.** Every version gets the same fields whatever
   its format — `file_name`, `title`, `authors`, `recipients` (people as name
   plus address or handle), `created_at`, `modified_at`, `language`,
   `thread_ref`, `family` — with per-field provenance (source or connector),
   plus every name a version was observed under (`document_names`), so renames
   are searchable.
   Each family design maps its native fields onto them (an email's From is
   `authors`); family-only fields go in `extra`. Stored in PostgreSQL as
   `document_metadata` and `document_people`.
2. **`search_documents`**, a direct retrieval primitive on API, SDK, CLI and
   MCP: results are documents judged by their current version (or any live
   version on request), filtered on the general fields, with a query matched
   on names (file name, title, source path) and content (the document's best
   `chunk_search` hit — no new search index), and carrying the judged
   version's metadata and access handles. Ambiguous people matches are listed.
3. **Document filters on `search`** for chunks, claims (through their live
   occurrences, refining D80's origin-chunk join so reused claims are tested
   per version) and facts (through supporting claims), applied before the
   top-k cut. Only live versions match.
4. **Self-references name the document.** When a passage refers to its own
   document, Claimify writes the title (else file name) from the extraction
   header, which gains the file name (and the extraction reuse key with it),
   and returns the exact inserted name; the gate stores its span on the claim
   only when it is one of the document's names, occurs once, and came from the
   header. Ordinary claims never get the name. Extractor version bumps.
5. **A document's own name is not an entity.** E3 skips only the reference
   whose text is exactly that stored span (refining D96's eligibility rule), so same-named files never
   merge while a person who shares a document's title still resolves. The
   unused D18-era `documents.document_entity_id` bridge is not used and is removed
   in a separate cleanup.

**Alternatives and consequences.** Making documents entities bound to their
lineage (the first D134 draft) was rejected as heavier than the questions
require and kept as a proposal with an adoption trigger. Per-family metadata
only, metadata only as Markdown text, appending the file name to every claim,
and resolving file names as entities were rejected (design §7). Metadata values
are what sources declare, not verified facts.

**Authority:** [design](plan/designs/document_metadata_and_search_design.md),
[proposal not chosen](plan/proposals/document_subject_entities.md),
[analysis](plan/analysis/format_coverage_and_conversion_architecture.md) §5.

## D135. A caller can delete a document: soft, lineage grain, finish-or-refuse

> **Superseded by [D159](#d159-archive-and-forget-replace-delete-forget-hides-at-once-and-sweeps-until-clean) (2026-11-24).** The public delete surface is removed with no deprecation.
> Its lineage cascade, episode identity, finish-or-refuse rerun and late-work retirement survive
> as archive's cascade; unarchive undoes an archive exactly. The D74 fence clauses are gone.

**Note (D133, withdrawn by D138).** D133 briefly extended this entry to container members; D138
removed container expansion, so deletion stays exactly as written here.

**Status:** accepted. **Date:** 2026-09-23.

**Context.** D55 and the evidence-lifecycle design §8 always defined deleting a document —
its claims stop being current testimony, support is recounted, and facts only it supported
close with a recorded `retracted_source_removal` — and the engine implemented it
(`LifecycleCatalog`, `DeletionService`), but no public surface could call it. Exposing it
raised questions the internal service never answered: a repeated or interrupted delete,
pipeline work still running for the document, the same file ingested again afterwards
(which returned a live document that contributed nothing), who may delete, and whether it
is charged. Analysis: `plan/analysis/public_document_deletion.md`.

**Decision.**
1. Lineage deletion is a public write: `DELETE /documents/{doc_id}` returning
   `DocumentDeletion` (`doc_id`, `deleted_at`, `claims_retired`, `relations_closed`,
   `observations_closed`), `MemoryClient.delete_document`, `remember documents delete`, and a
   `delete_document` MCP tool omitted by `--read-only`. `MemoryClient.list_documents` and
   `remember documents list` read the existing `GET /documents`.
2. It requires full write scope, runs behind the D74 admission barrier, and is not
   spend-gated. Its only provider call — re-embedding entity profiles whose facts changed —
   is metered on the surface cost ledger (`profile_delete`) and is best effort.
3. **One fenced, atomic episode; finish or refuse.** The tombstone and the whole cascade
   commit in one transaction that holds the D74 hard-forget fence (shared advisory lock)
   from start to commit: a forget already preparing refuses the delete
   (`forget_in_progress`, 503) before any change, a forget requested mid-delete waits for
   it, and a concurrent re-ingest of the lineage waits on the lineage row. The cascade
   retires only testimony no live version carries. Each episode has its own run id, derived
   from the lineage and its tombstone instant (stable for a repeat, new after a re-add), so
   every episode gets its own ledger rows and `evidence_changed` event. An unknown id is
   `document_not_found` (404). For a lineage already tombstoned by another path, the cascade
   reruns; if nothing changes the answer is `document_not_found`, otherwise the call
   finishes it and answers 200.
4. Lineage deletion (operator or source-observed) tombstones every version with the
   lineage. Returning bytes are a new version processed afresh; D56 reuse never draws on a
   deleted version (refines D55). Source-observed deletions clear T4 anchors with the
   tombstone and are finalized per episode against their deleted versions: an episode is
   pending while a claim no live version carries is current, under an open support
   review, or evidencing an open zero-support fact; one lineage-locked transaction and one
   run id per episode, so a recreate before finalization neither strands the old testimony
   nor loses the new.
5. Claim publication refuses a deleted version as well as a deleted lineage. Fact work
   that lands after a delete is retired at the reconcile stage through the same cascade,
   recounting and closing every fact the deleted testimony touches; T4 anchors are cleared
   for a deleted lineage and rebuilt from live testimony for a re-added one (D102). The
   chain ends there.
6. A `support_withdrawn` review on a claim no live version carries is closed as
   `auto_resolved` by the deletion, so it no longer holds the fact open, and
   `restore_support` refuses a claim of a deleted document or one only deleted versions
   carry; a verdict locks the claim's lineage and versions (shared, deletion's order)
   before checking, so it cannot race a deletion.
7. Only the lineage grain is public. The version grain and D74 hard-forget stay operator
   operations.

**Alternatives and consequences.** Idempotent 200 for every repeat hides a wrong id;
plain 404 strands an interrupted cascade. Refusing deletion while work is pending leaves
stuck documents undeletable; cancelling work needs a ledger state no stage has. Refusing
re-ingest breaks delete-then-re-add; undelete would need a fact-reopening outcome and
revives testimony the person removed. Deletion stays auditable, and adding the document
again restores its contribution as new testimony; it is not erasure — stored originals
and retired claims remain, and D74 is the only erasure. Queued extraction for a deleted
document still runs once. The library boundary (D60/D61) is unchanged: deletion is fully
in the engine.

**Authority:** [design §8](plan/designs/evidence_lifecycle_design.md#8-deletion--deletion-removes-the-documents-contribution-uniformly),
[analysis](plan/analysis/public_document_deletion.md).

## D136. One signed key, one shared MCP tool catalogue, and a bridging `remember mcp`

> **Refined by [D143](#d143-processing-layers-can-be-switched-off-per-deployment-and-per-request).**
> The served tool list also follows the deployment's processing layers: with the facts layer off,
> `facts_context` and `resolve_entity` are not listed. Tool schemas and versions are unchanged.

> **Amended by D141 (2026-10-02):** SDKs never replay writes after host movement,
> including 421/connect errors; re-resolution can update the next independent
> call. Read retry eligibility comes from the source-owned route classification,
> not the HTTP method. Structured query errors accept optional validated
> retryable/request_id diagnostics without granting retry permission. On Windows,
> argument or environment signed keys with no URL bypass unavailable stored files
> and route through their issuer, in Python and TypeScript.


**Status:** accepted (amended in part by [D137](#d137-conversational-section-integrity-and-mcp-adjacent_chunks-parity)). **Date:** 2026-09-23.

**Context.** On 2026-09-23 the owner approved one credential for every client
surface of remember.dev — a signed key covering one or more projects with the
permissions `memory:read`, `memory:write`, `account:read`, `account:manage` —
one hosted MCP endpoint, and one set of memory tools defined once in the
open-source `remember` package. The engine side needed answers the old corpus
contradicted: tool definitions lived in three places here and were copied by
hand into the hosted server (which shipped stale names and still lacks the
SQL tools and most `ingest` arguments); `remember mcp` was stdio-only and could
only call an engine directly; the perimeter accepted signed tokens only with
exactly one audience and an engine-specific `scope` claim; `remember login`
chose between deployment and control tokens against a hard-coded
`https://api.remember.dev` that is not a live host; and the SDK read
`REMEMBER_API_KEY` while the CLI ignored it.

**Decision.**
1. **One catalogue.** `remember.mcp_tools` is the public, versioned module
   that defines every memory tool (`ingest`, `pipeline_readiness`,
   `delete_document`, the four assured operations, `source_open`, the seven SQL tools):
   names, descriptions, input schemas, validation, error envelopes, required
   permission, and a per-tool version. Every MCP host imports it; the engine
   registry generates `GET /operations`' agent-facing fields from it; each
   deployment advertises the tool versions it serves in `GET /deployment`, and
   hosts render a tool only at an equal version.
2. **`project` is host-resolved routing.** The catalogue defines one optional
   `project` argument that hosts serving several deployments add and strip
   before calling one. The engine API and `remember mcp` (which serves one
   engine) refuse it.
3. **`remember mcp`** has an engine mode (stdio, and Streamable HTTP that
   forwards each caller's bearer to the engine) and a bridge mode that relays
   stdio to any remote MCP URL with a bearer key. A stored key is attached only to the
   issuer-advertised `remember_mcp_endpoint` origin; `--read-only` passes only
   tools annotated `readOnlyHint: true`. `remember setup` writes a remote entry
   (OAuth, or a key header by variable reference) where the harness supports
   it, a stdio bridge otherwise, and a self-hosted entry for local engines.
4. **Perimeter contract.** The signed-credential adapter requires a
   configured issuer and complete claim sets per `kind`. A bearer is
   `<letters>_<JWS>` (remember.dev: `rmb_`) so secret scanners can catch leaked
   keys; the engine strips the prefix when the token does not start with `eyJ`. A `key` must carry
   `aud = org:<tenant>` and `org = <tenant>` (the deployment's configured
   issuer-tenant id) and `projects` of `"org:*"` or at most 20 project ids
   including this one; a derived `session` credential must carry `aud` = this
   deployment's id and `projects` = exactly this project; any other `aud`
   (such as a hosted-MCP OAuth token's) is refused. It maps `memory:read` → read,
   `memory:write` → write (ingest included), `memory:ingest` → ingest only,
   ignores non-memory permissions, refuses unknown memory permissions,
   records a credential `kind` for audit, and takes revocation only as a
   signed document whose `aud` is this deployment, with a sequence that
   advances on every issued document including the heartbeat every R (lower
   sequences rejected, last sequence persisted, the first validly signed
   document accepted, later ones signed by a key active in the previous one),
   with `exp = iat + S`, and whose `active_kids` list retires signing-key
   generations. Without a fresh accepted document (at first start, or once
   it is older than S) every signed credential is refused; a revoked key
   stops working by r + S + leeway. S is one hour (R = 60 s), so a short
   account-service outage does not take every data plane down.
   The `service` credential kind (`dpcred:` subject) remains part of the
   generic contract. The perimeter enforces per-key and per-deployment rate
   and in-flight limits on the direct path (`429` with `Retry-After`),
   counted in process per API replica.
5. **Clients.** One resolver gives the SDK and CLI identical environment
   precedence (`REMEMBER_API_KEY`, `REMEMBER_API_URL`, `REMEMBER_PROJECT`,
   `REMEMBER_MCP_URL`, `REMEMBER_ISSUER`, `REMEMBER_CONFIG_DIR`; older aliases
   removed), and both read the stored credential file after the environment;
   a stored key is only ever sent to its issuer, its advertised MCP endpoint,
   its recorded URL or an issuer-resolved deployment. `CloudClient` is
   removed; account calls are a namespace of `remember.Client` calling the
   issuer's account API. A signed key resolves its data-plane host from the
   issuer's project endpoint (`{project, name, api_url}`), cached with a bounded lifetime and
   re-resolved when a deployment moves. Re-login journals the old key durably,
   then mints and persists the new key, then revokes the old one from the
   journal. Issuer metadata also
   names the account API (`remember_account_endpoint`).
   `remember login` runs the standard device grant discovered from the
   issuer's OAuth metadata and stores one key (`credentials.json` version 2).

**Why.** Shared import is the only arrangement under which a separately
deployed host cannot drift. Resolving routing in hosts and verifying keys at
the engine against operator-configured issuer, keys and audiences meets
remember.dev's needs through the existing D61 auth-perimeter port without the
engine learning organisations, members or billing (D60, CLAUDE.md Rule 3).
The bridge keeps the one key usable by harnesses that only run local servers.

**Consequences.** A leaked multi-project key is valid at several deployments
until revoked, which the old strict single audience prevented; revocation is
therefore signed, sequenced, audience-bound and bounded in age. A host may carry
memory traffic to the engine (the hosted MCP path); the engine treats it like any
other caller holding a credential. Public docs change when the behaviour ships.

**Simplicity.** Left out as unnecessary machinery: local multi-target
routing, per-tool compatibility ranges, prefix configuration, inline key-set or
revocation configuration, bridge path-ingest rewriting, and routing hints
inside keys.

**Rejected.** Per-host copies with contract tests; hosts rendering from
`GET /operations`; the engine accepting `project`; one MCP connection per
project; key-for-token exchange in the SDK; `remember mcp` holding its own
credential behind the HTTP transport; keeping environment aliases.

**Supersedes.** D92 in part (explicit token host, credential file shape, CLI-only file, revoke-before-replace re-login);
D108 item 4's authentication, credential-separation and `setup` default
clauses and its amendment of D92; the metering design's §6 login contract;
the distribution design's §3.1/§3.4/§4 credential text. Cloud-side
supersessions are recorded in the companion cloud design. *(Amended in part by D137:
adjacent_chunks is added to remember.mcp_tools as an exposed read tool).*

**Authority:** [design](plan/designs/one_key_client_surfaces_design.md),
[analysis](plan/analysis/one_key_client_surfaces_analysis.md). Companion:
the remember.dev one-key design (`writeitai/ultimate-memory-cloud`, branch
`design/one-key-one-mcp`).

---

## D137. Conversational section integrity and MCP adjacent_chunks parity

**Status:** accepted. **Date:** 2026-09-25.

**Context.** In multi-turn conversational transcripts and dialogue-heavy documents, two structural fractures impaired recall:
1. **Fallback section fragmentation in E0:** When documents lack Markdown headings, the E0 fallback structure pass prompts the model for section anchors. The model frequently proposed individual dialogue turns (e.g. Joanna asking "So what's your favorite game?" at Block 61 and Nate answering "Yep! I'm currently playing..." at Block 62) as section boundaries. Each turn became a single-block leaf section (`block_start == block_end`). Because E2 claim extraction (`e2.py`, `_neighbour_text`) inspects surrounding turns only within the *same section* (`same_section_neighbours`), the answering turn was extracted without the question turn in view, defeating cross-turn anaphora resolution (D131) and stranding facts without their question context.
2. **MCP catalogue surface parity:** While `adjacent_chunks` was implemented across the HTTP API, SDK, CLI, and benchmark harness in D130, D130 excluded it from the shared MCP catalogue (`remember.mcp_tools`, D136) on the grounds that raw primitives should not mint top-level MCP tools. However, in practice coding agents connecting via MCP had no capability to expand dialogue context around a retrieved chunk, creating an artificial capability gap between MCP agents and SDK/CLI callers.

**Decision.**
1. **Deterministic run-merging of single-block leaf sections in fallback skeletons (`structure_skeleton.py`):**
   - In `resolve_fallback_skeleton()`, identify runs of contiguous single-block leaf sections (sections with `block_start == block_end` and no child subsections).
   - If a run is followed by an immediate next leaf section without subsections, the run is merged forward with that succeeding section into a single section spanning `[run_start, next_leaf.block_end]`.
   - If the run is at the end of the document or followed by a section with subsections, the run collapses into a single merged section starting at `nodes[run_start].block_start` and ending at `nodes[run_end].block_end`.
   - In all cases, the merged section is titled by the proposal at `run_start` (its first block), so title, heading level, and starting position remain aligned without in-place mutation.
   - Sections with subsections are never absorbed and never absorb single-block runs, preserving hierarchical structures (e.g. `PART ONE` and `Chapter 1` under D57).
2. **Fallback prompt guidance (`e0.py`):**
   - Update `_FALLBACK_PROMPT` to explicitly instruct models that individual conversational turns, rhetorical questions, and brief remarks must not form section headings. Section anchors must represent substantive topic shifts or document sections.
3. **Skeleton cache invalidation (`e0.py`):**
   - Bump `E0_SKELETON_VERSION` to `:anchor-v3-depth{MAX_FALLBACK_DEPTH}` and `E0_STRUCTURE_VERSION` to `e0-structure-2026.07h:d79-wave2`. This guarantees that existing documents re-structure under the new integrity rules upon re-ingestion or rebuild.
4. **First-class MCP tool parity for `adjacent_chunks` (`remember.mcp_tools`, `mcp.py`, `http_api.py`):**
   - Add `adjacent_chunks` as an exposed read tool in `remember.mcp_tools._definitions.py` with `permission="memory:read"`, `tool_version=1`, `http_route="GET /chunks/{chunk_id}/adjacent"`, and description referencing neighbouring chunks.
   - Keep `OPERATION_TOOL_NAMES` strictly to the four assured operations (`resolve_entity`, `claims_and_sources_context`, `facts_context`, `combined_context`) to preserve the D50 contract with `AssuredOperationRegistry`.
   - Expose `adjacent_chunks` in `OperationMcpServer` and `EngineMcpServer` `list_tools()` and dispatch tables.
   - In `http_api._served_tools`, advertise `adjacent_chunks` whenever operations are composed.

**Consequences.**
- Question turns and answer turns in dialogue transcripts now usually share the same section in E0 (bounded by non-contiguous section boundaries per Cost 3), allowing E2 claim extraction to resolve cross-turn anaphora and question-affirmations per D131.
- Re-ingesting existing documents updates their skeleton cache keys via `anchor-v3`.
- Coding agents connecting over MCP (Claude Code, Cursor, Codex) can call `adjacent_chunks` to read preceding/succeeding passages, matching CLI/SDK parity.
- Public documentation across `website/` updated to reflect 15 tools (3 write + 4 operations + 1 adjacent_chunks + 7 query).

**Costs and boundaries.**
1. Flat unnested chapters: If a single-block section such as `PART ONE` is followed by a flat sibling leaf such as `Chapter 1`, the two merge and the section keeps only the `PART ONE` title. Hierarchy protection relies on the model emitting subsections.
2. Long micro-turn runs: A run of 200 consecutive single-block turns collapses into a single section `[0..199]`, representing an honest flat document rather than 200 micro-sections.
3. Non-contiguous boundary turns: If a question is the final block of a multi-block section and the answer begins the next section, or a single-block turn is stranded at document end without an answer, run-merging does not bridge across multi-block sections. Such cross-boundary dialogue remains a documented boundary of section-scoped context.

**Supersedes.**
- D130 item 4 in part: supersedes the restriction that `adjacent_chunks` does not mint an MCP tool.
- D136 item 1 in part: expands `remember.mcp_tools` catalogue with `adjacent_chunks`.

**Authority:** [adjacent_chunks_retrieval_design.md](plan/designs/adjacent_chunks_retrieval_design.md), [e0_files_design.md](plan/designs/e0_files_design.md), [one_key_client_surfaces_design.md](plan/designs/one_key_client_surfaces_design.md). Companion to cloud offering decision D75 (`writeitai/ultimate-memory-cloud`).

## D138. Coding-agent-first ingestion of workspace formats

**Partially superseded by D139 (2026-09-27).** The PDF text-layer converter and
the conditional OCR route in its family design are replaced by OCR on every
accepted PDF page. Its oversized-file card outcome no longer applies to PDFs:
an oversized PDF fails conversion with a typed reason and no card. Its other
family routes, detection order, postures, profiles, cards, and metadata rules
remain binding.

**Status:** accepted. **Date:** 2026-09-27.

**Context.** D133 bound the format framework but left each family to its own design. A matched
Workspace-Bench run must ingest whole professional workspaces: 23,268 files across 89 extensions,
dominated by spreadsheets, PDFs, office documents, code and config. The readers of the result are
coding agents that open files and compute on them.

**Decision.** Memory is a map for coding agents: it holds prose, and for everything else records
what the file is, where it is and how it is shaped. One shipped registry routes 20 families by
extension, then declared MIME, then content; byte detection (D132) may refuse only contradicted
declarations. Prose (markdown, text, HTML, email, word, presentation, PDF text layer) is read in
full and claim-extracted. Code, config and logs are read in full but search-only. Spreadsheets,
delimited files and statistical datasets always get a deterministic, search-only profile
(structure, types from a 5-row head sample, defined names), never their rows and never a model
call. Text over 1 MB gets a head/tail profile. Images (without configured providers), media,
archives (with a bounded member listing) and unknown bytes get cards; oversized files are stored
and carded. Legacy Office goes through headless LibreOffice. Converters fill D134 metadata.
Deployment route settings overlay the registry instead of replacing it.

**Alternatives and consequences.** Rendering everything through markitdown, skipping files the
tasks do not name, path-based ignore rules, and keeping the model-written overview were rejected
(analysis §7). `data_query` and container expansion leave the system; their reviewed designs are
proposals with adoption triggers. LibreOffice adds
several hundred megabytes to the engine image.

**Authority:** [design](plan/designs/workspace_formats_design.md),
[analysis](plan/analysis/coding_agent_first_ingestion_analysis.md).

## D139. Every accepted PDF page goes through OCR

**Status:** accepted. **Date:** 2026-09-27. **Supersedes:** the PDF routing
clauses of D38, D133 and D138; their other contracts remain binding as noted
inside those entries.

**Decision.** The PDF family's converter sends **every page of every accepted
PDF through OCR**, regardless of whether the page has selectable text. The
format registry and deployment overlays cannot select a PDF text-layer
extraction route or split pages into text and scan routes. A PDF produces one
OCR-derived reading with page locators and honest coverage; an unreadable or
failed page is a visible gap/failure, never a silent text-layer fallback.
The converter counts pages from the PDF page tree before OCR, without reading
its text layer. Successful empty pages get page-located, extraction-ineligible
status markers; a missing page in the OCR response fails conversion with a
typed reason and no partial reading.
The PDF has one effective pre-OCR size limit: the lower of the family reading
limit and the configured provider's input ceiling. Exceeding it leaves the
original stored but fails the version with a typed limit reason, without a
card or `document.md` reading. *(Superseded 2026-11-07 by D147 item 4: the
provider ceiling no longer limits a PDF, which is OCR'd in page batches; the
family reading limit applies only on the bytes path.)*

**Context and alternatives.** The owner restated the explicit requirement on
2026-09-27: “EVERY PDF and every page goes through OCR. No question asked.”
The earlier D38 route for digital PDF text extraction and D138's text-layer
converter with conditional OCR contradict it. Text-layer extraction and a
per-page text-versus-scan split could save provider cost, but both violate the
owner's requirement and yield different reading and layout behavior within a
single document. OCR gives one consistent conversion path across born-digital,
scanned and mixed PDFs. D115 establishes the analogous always-OCR rule for
standalone images, not an earlier PDF-specific mandate; no earlier
PDF-specific owner statement was found in this repo.

**Consequences.** An accepted PDF page is a source page in a valid PDF whose
structural page count is known and that passed the effective pre-OCR limit for
OCR processing. The quantity is the
source page count, including pages with selectable text, successful empty OCR,
or an OCR response gap; admission failures contribute zero pages. OCR cost
therefore scales with every accepted page. The engine records only the
registry's `scan_page` cost class with that quantity; provider-reported
`pages_processed` is diagnostic evidence, not the billable quantity. The
separate managed cloud copies the same quantity to a `doc-scan` receipt and
does not also charge `doc-text` for that PDF. The engine reports that
quantity to a metered deployment's control plane before any OCR call (D150).
Conversion, source mapping and coverage stay in the engine under D60/D61.
The PDF route needs a configured OCR provider and parks under D117 when it is
unavailable. Converter and route changes require versioned re-conversion;
tests cover born-digital, scanned and mixed PDFs without a text-layer escape.

**Authority:** [design](plan/designs/workspace_formats_design.md),
[format framework](plan/designs/format_conversion_design.md),
[analysis](plan/analysis/pdf_always_ocr.md).

## D140. Declared effective periods, section keys, and version-aware references

> [D162](#d162-split-oversized-chunks-before-embedding) amends text-origin eligibility in
> item 5. Both versions must pass the split-version gate. The offset correction allows
> `07c` to share the `07b` identity seed. Both legacy donors and legacy receivers must
> have exact windows. A legacy donor's date requires an occurrence of the same
> identity stamped with its own version date, on a corrected grid or a legacy
> grid with an exact window.
> The existing identity, date and lineage checks still apply.

> **D142 refinement (2026-10-21, proposed).** "Scoping is a predicate inside the ranked
> statement" is executed as a predicate of the eligibility (confirmation) step of D142's
> nominate–confirm–continue loop, before the `k` cut, in one ranked-read snapshot. Scope,
> occurrence selection, the evidence gate and `scope_pending` semantics are unchanged, except
> that `scope_pending` gains `complete` (false when a replayed nomination stopped on a bound).

> **D175 refinement (2026-12-08).** With `REMEMBERSTACK_FACT_MODEL` and the
> generative fact prompt (`_IN_FORCE_GUIDANCE`) removed by
> [D175](#d175-decision-api-only-adjudication):
> - Ordinary streaming placement dates single-interval periodised new facts for
>   the first-fact shortcut (0 network calls) and `NEW` verdicts at or above
>   `confidence_floor` via `_jev_new_fact()` (sub-floor coexistence leaves
>   `window = None`), leaving multi-fact `updates = ()`; when a later edition
>   ends an earlier edition's derived `source_in_force`, stale `period_basis`
>   queues `FactWindowReviewer` to close the earlier fact's window.
> - D140 §8.2's post-hoc `FactWindowReviewer` (item 3) stays generative on
>   `ModelProviderPort` (inheriting the deployment's chat provider and ZDR
>   routing) and takes its model from `E3Settings.normalize_model`
>   (`REMEMBERSTACK_E3_NORMALIZE_MODEL`, default `openai/gpt-6-luna`) while
>   continuing to read `FactAdjudicationSettings.confidence_floor` and meter
>   successful calls on `tier="fact_adjudication"`. Completed answers stored in
>   `fact_window_review_attempts` remain reused by their existing `digest`;
>   propagated `ProviderCallError`s carrying usage are metered once at the worker
>   boundary (`workers/base.py`), removing duplicate failure metering in
>   `FactWindowReviewer._infer()`.
> Everything else in D140 stands.

**Status:** accepted when merged. **Date:** 2026-09-30. **Refines:** D36, D55, D56,
D79, D134 (in-entry notes mark each); D118 is unchanged and gains one adjudication
input.

**Context.** Many sources publish successive versions of one document, each in force
for a declared period (policies, price lists, standards editions, contract
amendments, statutes), and point from one part of a document to a specific part of
another. On `main` the engine reads only the newest served (ready) version of a
lineage, has no notion of a version being in force, has no stable identity for a
section across versions, and has designed but never built cross-references, at
document grain only. Its D56 reuse key also contains the version's source date, so
every dated new version is re-extracted in full. The Czech statute book (the LegalIt
client's e-Sbírka snapshot) motivated the work; nothing in the decision is specific
to it.

**Decision.**
1. **Effective periods.** A caller may declare, per version of a `snapshot` lineage,
   zero or more periods `[effective_from, effective_until)` during which the version's
   text is in force — at ingest or later. An undeclared end is derived: the next
   declared start in the lineage known at the belief instant. Declarations are a ledger
   (retraction for corrections); a duplicate start across versions is a conflict. A
   lineage becomes periodised with its first declaration and stays so until the caller
   explicitly clears effective time; both transitions are ledger events, so any past
   belief instant is reconstructable. Periods are never inferred, never extraction input,
   and not accepted on `living` lineages. A version may carry a caller `version_key`,
   assigned only when the version is created: a new key always creates a version; an
   existing key is accepted only as an idempotent retry of the latest version with the same
   bytes, and any other observation carrying it is rejected. Current-belief selection reads a
   per-lineage projection maintained in the writing transaction.
2. **One time language for text.** Chunk search, claim search,
   `claims_and_sources_context`, `search_documents` and the new reference operations
   take the existing `current` / `at` / `overlap` / `history` scope. For periodised
   lineages it selects the non-deleted ready versions in force; other lineages behave
   exactly as today. Scoping is a predicate inside the ranked statement, never a filter
   on finished top-k. Every scoped result addresses the selected version (version-level
   handles; a P3 path only when it opens that version), and scoped claims are returned
   through their occurrence in the selected version. `search_documents` keeps lineage
   grain with a defined representative version and lists every matching edition.
3. **Evidence gate for facts.** Fact reads under a time scope return a fact only if its
   D118 window matches and at least one supporting claim occurs in a version the scope
   selects (or in a lineage without declared periods). The gate is an eligibility
   predicate applied before every relevance bound (D87). D118 remains the only fact-window
   authority; declaration changes also enqueue ordinary re-adjudication, with the
   in-force intervals as an adjudication input. *(Refined 2026-10-21 by the WP-ET.7
   implementation: there was no mechanism to re-adjudicate evidence already applied, so
   "re-adjudication" is defined as a **window review** — a per-fact keep-or-replace
   decision grounded in supplied claims, queued through a per-fact `period_basis`
   fingerprint when a lineage's periods change or one of its versions completes or is
   deleted, serialised with adjudication by a per-deployment period fence; a first fact
   from periodised evidence is adjudicated rather than recorded undated, and a review
   changes only the window, never the fact's label or vector. Every period-dependent
   input is read by one SQL statement, and a basis is stored only from such a validated
   read, so a concurrent period writer leaves a stale basis that its fan-out reviews. An entity
   profile is re-embedded only when its rendered text changed. **Owner decision
   (2026-10-22):** that re-embedding is accepted as is. Refreshing a profile whose displayed
   fact windows changed is a cheap projection refresh of genuinely changed text; it
   re-processes no document text, so it is outside the incremental-ingestion requirement
   (CLAUDE.md Rule 4). A date-free embedded profile was considered and rejected: it saves
   only that embedding call and has no measured matching benefit. See the design §8.2.)*
4. **Section keys.** A trailing heading attribute `{#key}` gives a section a stable
   key; sections also store deterministic own-block and subtree hashes.
   `section_history` lists a key across versions, including absences.
5. **Text origin time.** One per-chunk date — the text origin time of the earliest
   matching chunk (date-free reuse identity) in a non-deleted version of the lineage,
   considering only matches dated no later than the new version, recorded once — replaces the version date in the reuse key, the E2 header and fresh
   claims' `asserted_at`, so D56's cost-follows-the-edit promise holds for dated
   versions.
6. **References.** `document_crossrefs` rows belong to the source version, may name
   source and target sections by key, bind the target `floating` (a temporal join with
   the reading window, returning every target version in force and flagging
   concurrency) or `pinned` (a target `version_key`), address targets by source
   identity with late binding, and come from the D36 extractor (`extracted`) or from a
   caller-supplied NDJSON reference set validated all-or-nothing and materialized by the
   E0 crossref sub-worker (`supplied`). Every row belongs to one *generation* per source
   version and origin; only the active generation is visible, and a new one replaces it
   atomically — one identity rule for supplied sets, extracted rows and A→B→A versions. New general kinds: `refers_to`, `amends` (with a
   known or explicitly unknown date), `implements`; callers keep their own type codes in
   an opaque `source_label`. `document_references` reads them in both directions,
   keyset-paged, with explicit resolution statuses that never reveal a deleted target.
7. **Deletion.** Soft deletion (D135) is a visibility rule over the new rows; hard
   forget (D74) deletes and unbinds explicitly.

**Alternatives rejected.** One lineage per version with a caller-side date map
(moves the core question out of the engine and breaks lineage anchoring);
`source_modified_at` as the in-force date (a different fact, and immutable extraction
input); one mutable window per version (cannot express a text in force twice, needs
writes on succession); a separate `as_of_date` parameter (a second time language);
model- or numbering-derived section identity (non-deterministic or unstable);
`source_version_ref` or `content_hash` as the pinned address (a mutable cursor; not
unique after A→B→A); falling back to the served version when the last period is
retracted (resurrects withdrawn text); leaving fact eligibility to E3 alone (the default
answer could rest on an edition not in force);
dropping the date from the reuse key (wrong relative-date resolution) or a
model-reported "date used" guard (model output deciding reuse); legal-specific kinds
or flags.

**Consequences.** New table `document_effective_periods`, functions
`effective_intervals`, `versions_in_scope` and `fact_in_scope_support`;
`document_effective_time_events` and the `document_version_scope` projection;
`document_versions.version_key`;
`document_sections.section_key`/`own_content_hash`/`subtree_content_hash`;
`chunks.text_origin_at`/`reuse_identity_hash`; extended `document_crossrefs` and new
`document_reference_generations`; two new read operations, three new write endpoints
(periods, clear effective time, reference sets) and new ingest parameters; `time` on
the text operations and the evidence gate on fact reads. The section-key parser is a new
parser generation (one extraction-basis rollover per lineage). The D36 extraction rungs
write the same reference table as extracted generations, and E3 adjudication receives the
in-force intervals as input; build order is in the delivery plan. PR #486's belief-time rule applies unchanged because fact windows still change
only through D118 adjudication.

**Authority:** [design](plan/designs/effective_time_and_section_references_design.md),
[analysis](plan/analysis/version_effective_time_and_section_references.md),
[delivery](plan/plans/effective_time_and_section_references.md).


## D141. Full-parity TypeScript client, separate executable libraries, checked contracts
> **Packaging amended by [D169](#d169-ship-the-typescript-cli-in-the-npm-sdk) (2026-12-01).**
> D169 replaces the separate CLI package requirement. D141 still governs the
> SDK API and transport contracts and the separate MCP host.
> **Publication amended by [D178](#d178-a-new-typescript-client-version-on-main-publishes-itself-to-npm) (2026-12-10).**
> A new SDK version merged to `main` now publishes itself to npm.
> **Safety clause amended by [D183](#d183-the-clis-and-sdks-send-files-over-100000000-bytes-through-the-hosts-large-file-upload) (2026-12-14).**
> On the large-file upload path only, both SDKs repeat a part upload to
> storage and the host's upload complete, under that design's rules. Every
> other write, including `POST /ingest`, is still sent once.

- **Status:** owner-selected, binding on approved design merge; implementation/publishing are not implied.
- **Date:** 2026-10-02.
- **Context:** The owner requested the full Python client scope in TypeScript under rememberdev, separate CLI/MCP packages and Opus 5.5 approval before implementation and merge. Source version strings alone do not identify Python's evolving surface.
- **Decision:** `@rememberdev/client` lives in `packages/typescript-client`, Node 22+, ESM/CommonJS, a single-send Node HTTP/HTTPS default adapter with Fetch excluded, generated model/request contracts and a complete typed facade. The binding JSON inventory covers same-revision Python methods/signatures/exports and records all language adaptations. The SDK remains issuer-agnostic; private cloud schemas do not enter the public source. API export, deterministic generation, inventory/behavior fixtures, real released-engine compatibility and packed consumers gate it. CLI/MCP are separate libraries dependent only on declared public support exports.
- **Windows precedence amendment:** Argument or environment signed keys without a URL bypass unavailable stored files and use issuer routing in both clients; POSIX keeps independent-setting precedence. D136 §8.2 records this exception.
- **Safety amendment:** Both SDKs never replay mutating requests, even after 421 or connection errors; they may refresh the pinned-project host for the next call. Reads are explicitly classified by the engine. Error diagnostics are validated and surfaced. The readiness wait can schedule another read-only check after a retryable failure within its existing deadline.
- **Alternatives:** Generated-only clients omit routing/files/readiness; handwritten DTOs drift; a separate repository multiplies publisher coordination; browser core and newer generator are viable unselected alternatives with adoption triggers.
- **Consequences:** No new server/tenant store. Node runtime validation/default filling and explicit numeric-precision refusals protect correctness. One-way issuer compatibility checks belong to providers. Merge does not publish npm or activate connectors. Full CLI/MCP designs/reviews precede their implementation.
- **Companion design/evidence:** [design](plan/designs/typescript_client_design.md), [inventory](plan/designs/typescript_client_parity.json), [analysis](plan/analysis/typescript_client_parity.md), [delivery](plan/plans/typescript_client.md), [421 transport evidence](plan/analysis/typescript_transport_421.md) (measured 2026-10-02); issue #501; D136 amended only as stated above.


## D142. Ranked search nominates from the index and confirms in one snapshot

> **Partially superseded by [D157](#d157-postgresql-18-is-the-reference-server) (2026-11-14).**
> PostgreSQL 18 replaces every PostgreSQL 19 runtime/image requirement in
> this entry, including prerelease upgrade policy and the RC-only compiler
> workaround. Relational live graph, search and other contracts survive.
> References to PostgreSQL 19 below record historical decisions or measurements.

**Status:** accepted (design approved by review round 3, 2026-10-21;
implementation approved by review round 5 pending the latency decision, which
the owner took on 2026-10-22 — amendment below); binding on merge of PR #505. Issue
[#504](https://github.com/writeitai/remember-stack/issues/504).

**Context.** D94 put ranking and authority confirmation into one PostgreSQL
statement per channel. On the D140 benchmark (synthetic corpora, 30,000 and
500,000 chunks) the planner answered those statements by scoring every chunk
of the deployment and sorting: p95 1.3 s (BM25) and 0.7 s (semantic) at
30,000 chunks, 2.8 s BM25 at 500,000, growing linearly. Forcing an index plan
alone is not a fix: post-filtered index scans can stop short without saying
why (pgvector at `hnsw.max_scan_tuples` or its memory limit; the pinned
`pg_textsearch` 1.3.1 returns its top-k before filtering). A real-deployment
plan check is pending (a LoCoMo run occupies the database on 2026-10-21).

**Decision.**

- **Ranked-read context.** Every ranked operation reads P1 and authority in one
  `READ ONLY`, `REPEATABLE READ` transaction with pinned `evaluated_at`/
  `believed_at` parameters — readiness, nominations, confirmations, coverage,
  both fact branches, the D140 `scope_pending` probe and final confirmation.
  The SQL sandbox shares its request snapshot with the adapter by snapshot
  export/import; a failed import fails the invocation.
- **Nominate, confirm, continue.** Per target and channel, one server-side
  cursor over a join-free index statement streams IDs and scores in index
  order — one BM25 scoring generation, one continuing HNSW scan; disjoint
  doubling fetches; each batch confirmed by primary key with the unchanged
  eligibility predicates; scores never recomputed. It stops at `k_filled`
  (past any equal-score run), `exhausted` (channel-specific proof), or a
  disclosed bound (`work_budget`, `deadline`, `ann_scan_bound`,
  `plan_rejected`).
- **Plans enforced and attested.** Planner controls apply to the nomination
  cursor only and are restored before confirmation; an `EXPLAIN` of the exact
  nomination statement must show the expected index, otherwise the call
  fails with `p1_unavailable` before fetching.
- **Honest results.** Port calls return a structured search result (rows,
  termination, counters, limits, attestation) that propagates through RRF,
  the fact merge, envelopes, `QueryResult.semantic_invocations[]` and
  `scope_pending.complete`; an empty result is `known_empty` only when every
  channel was exhausted.
- **Coverage first.** Entity-scoped testimony and facts rank coverage tiers
  computed from mentions or survivor-resolved fact endpoints within an entity
  work budget (exceeded → `boundary`), score small tiers exactly and run the
  loop within large ones; facts merge by `(coverage DESC, distance,
  fact_kind, fact_id)`.
- **Lexical semantics.** BM25 results are positive matches only on every
  path, ranked by **one canonical BM25 score**: the standalone `<@>`
  operator's (fieldnorm-quantized length, float4 terms accumulated in float8
  in query-term order), evaluated in the nomination cursor's executor; ties
  by bitwise equality; equality with today's ordering is measured. Because
  pg_textsearch 1.5.1's index order uses raw memtable lengths, the cursor
  stops only past a proven margin (`index ≤ canonical ≤ index/(1−1/9)`, so
  stop when the `k`-th canonical score exceeds `(1+ε(n))⁴/(1−1/9)` × the last
  fetched one, with `ε(n) = 2(n+16)·2⁻²⁴` bounded by the query's analyzed-term
  count — review r1 P1-2); a scorer-bound gate checks the bound on every image
  build.
  **Post-approval design change (2026-10-21, after the round-3 approval;
  for the dual review to judge):** this margin replaces the approved design's
  local scorer patch, because bitwise-equal scorers would have meant patching
  every BM25 scoring path of the extension (design §8.3, analysis §6.1). It
  keeps exactness at the cost of fetching rows within ≈12.5% of the `k`-th
  score; the gate is a test pinning the extension revision the bound was
  verified on, plus the counterexample proofs on the built image.
- **Entity-scoped facts (post-approval alternative, review r2 P2-7).**
  Fact search with entity anchors scores the survivor-expanded in-scope
  facts exactly when they number at most the entity work budget (50,000
  stored-endpoint rows, counted first); above it, `entity_scope_too_broad`.
  It does not run the coverage-tier loop (design §8.5).
- **Document-filtered chunk searches (post-approval additions, 2026-10-21,
  review r1 P1-9).** The search enumerates its eligible rows from the
  matching versions: at most the exact-tier threshold are scored exactly
  (design §8.4); up to 20,000 are pushed into the index scan as a
  membership filter (design §8.3), so the cursor streams eligible rows only;
  above that the plain loop runs. **Post-approval design change, for review.**
  It removes the filtered strata's early stops (3M diagnostic run: 25% → 0%);
  latency is accepted under the 2026-10-22 amendment below.
- **One operation context (review r1 P1-3/P1-4/P1-7).** Every ranked
  operation owns one read-only REPEATABLE READ snapshot with one absolute
  deadline and one pinned authority instant; readiness, entity checks,
  nomination, confirmation, hydration and pending/freshness reads all use it,
  and nested reads clamp their statement timeout to the time left. The SQL
  sandbox exports its snapshot with its transaction instant and its request
  deadline; the import spans hydration.
- **Image.** `pg_textsearch` ≥ 1.5.1, retiring the D98 patch; PostgreSQL 19
  compatibility is a local image gate; no local patch.
- **Gates.** Scaling (latency with returned-`k` and truncation rates and
  index-internal work, by stratum), HNSW recall (mean recall@10 ≥ 0.95, no
  stratum below 0.90), scorer bound, LoCoMo answer accuracy by a
  predeclared paired non-inferiority test (question as unit, three runs per
  side, paired bootstrap one-sided 95% bound, fixed 1.0 pp margin,
  inconclusive when underpowered), and separate measurement of the lexical
  change and the upgrade. Thresholds and margin are starting points for the
  owner to confirm. *(The scaling gate's latency criterion is amended below,
  2026-10-22.)*

**D142 amendment (2026-10-22, owner decision): latency acceptance.** The
blanket "p95 within the interactive budget (≈ 300 ms) at the target size for
the common strata" is replaced by these size- and stratum-specific budgets,
which D142 meets as measured. The owner: "definitely this way. It still sounds
like a significant improvement. Let's get it in."

| Stratum (300k chunks) | Eligible rows | Path | p95 budget | Measured p50 / p95 | Completeness |
| --- | --- | --- | --- | --- | --- |
| `current`, unfiltered | 60,000 current chunk rows | loop | **≤ 300 ms** | 152 / 263 ms | 40/40 return k; 0 early stops |
| `history`, unfiltered | 180,000 history-eligible rows (of 300,000 indexed edition rows) | loop | **≤ 300 ms** | 112 / 267 ms | 40/40 return k; 0 early stops |
| 0.1% of documents (6) | 60 | exact tier | **≤ 300 ms** | 78 / 90 ms | 0 early stops (7 return k; the rest have fewer matches) |
| 1% of documents (60) | 600 | exact tier | **≤ 500 ms** | 235 / 351 ms | 0 early stops (18 return k; the rest have fewer matches) |
| 10% of documents (600) | 6,000 | pushdown | **≤ 1,000 ms** | 600 / 859 ms | 0 early stops (37 return k) |
| 499 documents | 4,990 | exact tier | **≤ 2,500 ms** | 1,334 / 2,084 ms | 0 early stops (35 return k) |
| 501 documents | 5,010 | pushdown | **≤ 1,000 ms** | 505 / 780 ms | 0 early stops (35 return k) |

Measured conditions (all binding on the criterion): the public
`QueryEngine.search_chunks` operation, BM25 channel, k = 20, in-process (no
HTTP); a synthetic corpus of 6,000 lineages × 5 versions × 10 chunks = 300,000
chunk rows, half the lineages periodised (declared effective periods) and half
repeating version 1's text in later versions (120,120 duplicated rows), chunk
text 20–300 Zipf-skewed words from a 50,000-word vocabulary, D134 metadata on
every version, no vectors; one GCE n2-highmem-8 VM (8 vCPU, 64 GB, pd-ssd),
the branch's PostgreSQL 19 engine image in Docker (`shared_buffers` 8 GB,
`work_mem` 128 MB), warm cache (corpus seeded and indexed in the same session,
heap and indexes fit in shared buffers), while the integration test suite ran
on the same VM against another database (contended CPU, no other load on this
database); 40 two-word queries drawn from the generator's own Zipf
distribution (seed 142, query hash `c5d83714…`), each run once per stratum,
sequentially, no concurrency. Archive:
`plan/analysis/data/d142_sweep_300k_2026-10-22.json`. "Fewer matches" means
the search was `exhausted` with fewer than k positive lexical matches among the
eligible rows — a complete answer, not an early stop.

- **Completeness is part of the criterion:** every search in these strata ends
  `k_filled` or `exhausted` (allowed early-stop rate: 0); any early stop in
  production is disclosed with its typed `p1_<reason>`, never `known_empty`.
- **Multi-second filtered reads are accepted for now:** document-filtered
  searches between about 600 and 6,000 eligible rows may take up to 2.5 s at
  p95 at this size; the 4,990-row exact tier is the slowest measured case.
- **No extrapolation.** These budgets hold for 300k chunks only. The 3M public
  run (analysis §8.2) is diagnostic; 3M chunks and the 50M target are
  **ungated** until measured on hydratable public results.
- **The ≈ 300 ms interactive goal stays the target**, for every common stratum,
  that the follow-up must meet: WP-RS.11, immutable `doc_id` on search rows
  plus re-tuning the document exact-tier threshold (2.1 s at 4,990 rows
  against 0.8 s by pushdown at 5,010), issue
  [#508](https://github.com/writeitai/remember-stack/issues/508), with its own
  measured gate (plan).
- **Post-merge follow-ups (owner, 2026-10-22):** the paid LoCoMo answer-quality
  gate runs after the owner's current full LoCoMo run finishes, on its own
  isolated deployment; WP-RS.0 (real-data `EXPLAIN` on a copy of a deployment)
  likewise. Neither blocks the merge.

**Rejected.** Steering the one-statement plan (hints, `enable_seqscan`,
rewritten joins): still estimate-dependent for the whole statement and cannot
attribute a short result. Re-running a growing `LIMIT` per round: rescores BM25
under newer statistics and repeats work. Copying visibility onto search rows:
rejected by D94 and incompatible with D140's retroactive, instant-evaluated
periods. Partial or partitioned indexes as the general answer: no stable
visibility boolean for time-scoped chunks. A different ANN engine: does not
address BM25 or authority. Filling the lexical list with zero-score rows by a
stable-ID walk: preserves a tail with no keyword signal at the cost of an
unbounded walk. Raw-length index scoring as the canonical score: a row's rank
would change when a maintenance spill moves it to a segment. A local patch
making index and standalone scores bitwise equal: it touches every BM25
scoring path of the extension, while the proven margin needs no change.

**Distinct-text index (owner-approved adoption rule, 2026-10-21).** Indexing
each distinct search input once stays an unchosen proposal
([proposal](plan/proposals/distinct_text_search_index.md)) and is not
implemented by D142. The owner approved its rule as written: investigate if
the pilot's median effective duplication is ≥ 5 or p95 extrapolates out of
budget; then an isolated prototype on pilot data; adopt only with a
demonstrated benefit and passed gates, through its own design update.

**Owner invariant (2026-10-21): incremental ingestion is untouched.** D142
leaves every ingestion identity and paid-work input unchanged; besides the
query path it changes only vector write validation (P1 writers reject
vectors that store as non-finite or zero float4). It does not change anchor-stabilized chunking
(D58), the inputs of `extraction_input_hash` or `reuse_identity_hash`,
search text versus embedding input, header facts, normalization, text origin
(D140) or embedding carry-forward (D80); the reuse boundary is unchanged.
What the CI regression proves, for both a living undated and a dated
snapshot lineage after a one-paragraph edit: every Selection call targets a
chunk with a new extraction identity (one call each) and those are the
changed chunk and its immediate same-section neighbours; every embedding
input belongs to that neighbourhood; every Claimify call targets a chunk
with a new Claimify identity (one call each), and those lie within the
extracted chunks and the eight chunks after each; every other chunk keeps its
extraction identity, reuse identity, text origin, embedding input and v1
vector, and a chunk with an unchanged Claimify identity reattaches exactly
its v1 claim ids. That Claimify window is a known Rule 4 gap that D142
neither causes nor fixes; a narrowly scoped expected-failure test holds the
requirement against it.

**Consequences.** In the common case fetched-candidate and confirmation work
scales with `k` over the eligible share of top candidates, not with corpus
size; index-internal work (posting traversal, internal rescoring passes, HNSW
visits) is bounded by the deadline and measured separately; declining eligible
shares, long tie runs and broad entity scopes remain bounded but not
size-independent, and are reported. More statements per channel and one
snapshot per operation. Semantic search becomes approximate (HNSW) where it
was accidentally exact, under the quality gates. **Behaviour change:**
non-matching rows no longer appear as lexical results or take RRF ranks.
No public parameter changes; `Freshness.scope_pending` gains `complete`.

**Refines/amends.** Refines D94 (one-statement execution and the cutover's
"no benchmark" scope) and its D48 amendment (confirmation stays in
PostgreSQL, in one snapshot rather than one statement). Refines D140's
ranked-statement wording (scope semantics unchanged). Preserves D9
(independent channels, RRF, zero LLM calls), D87 (eligibility before the
relevance cut) and D49 (honest truncation). Amends D98's `pg_textsearch`
patch pin.

**Authority:** [design](plan/designs/postgres_p1_search_projection_design.md#8-query-and-filtering-contract),
[analysis](plan/analysis/index_driven_ranked_search.md),
[delivery](plan/plans/index_driven_ranked_search.md),
reviews [r1](design/reviews/REVIEW_gpt-6.1-sol_d142_design_r1_2026-10-21.md),
[r2](design/reviews/REVIEW_gpt-6.1-sol_d142_design_r2_2026-10-21.md),
[r3](design/reviews/REVIEW_gpt-6.1-sol_d142_design_r3_2026-10-21.md).


## D143. Processing layers can be switched off per deployment and per request

> **P3 served-set/snapshot clause superseded by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** P3 is a
> sources-only document tree with no entities, fact metadata or K links, identical
> across claims/facts settings. No facts-setting snapshot rebuild or filtering is
> required. Completion still follows enabled-layer currency; K gating and all
> other processing/retrieval-layer rules remain binding.

> **Extended by [D184](#d184-managed-sources-to-full-layer-upgrades-use-a-separate-immutable-upgrade-measurement-scope) (2026-12-15).**
> On managed deployments with provider-cost custody, switching `claims` and `facts` on does not
> admit historical `-sources-v1` versions automatically. Eligible historical versions enter `claims`
> and `facts` only through a separate `layer_upgrade` measurement scope, and a pending/parked
> upgrade holds its place in snapshot lineage ordering until funded and finished or cancelled.
> Unmetered self-hosted deployments keep D143's unchanged automatic backfill.

> **Deployment-scope-only clause superseded by [D185](#d185-per-file-processing-levels-and-explicit-per-version-promotion) (2026-12-16).**
> Deployment-wide `deployment_processing_layers` settings remain the **ceiling** for what a
> deployment can process and serve, while D185 adds per-file processing levels (`files_only`,
> `sources`, `full`) recorded on `document_versions.processing`, per-version boundary and
> readiness evaluation, zero-overhead conservative boundary disclosure, and explicit per-version
> promotion. Legacy versions with `processing IS NULL` and all layer fence, lineage-ordering,
> and per-request read-narrowing rules remain binding.

**Status:** accepted (design approved by GPT-6.1 Sol review round 9, 2026-10-23); binding on
merge of PR #515; implementation is not implied.
**Date:** 2026-10-23.

**Context.** Every version ran the whole pipeline and every read consulted every kind of
result. The owner asked (2026-10-23): "It should be possible to turn the layers on and off —
both in ingestion and retrieval. However, they must be on by default." The motivating corpus,
a Czech-legislation product of about 118,000 statute versions, is answered from binding text,
declared effective periods (D140), section keys, supplied references and embeddings; the owner
decided its first full ingestion runs without the fact layer and that claim extraction is
evaluated separately as a retrieval aid. Measured LoCoMo cost shares (2026-09-14): sources
1.5–4%, claims 18–46%, facts 50–80% (analysis §1.1).

**Decision.**

- **Three layers in a line:** *sources* (conversion, structure with section summaries,
  cross-references, chunks, chunk embeddings), *claims* (Selection, Claimify, claim embeddings,
  testimony currency), *facts* (normalisation, entity resolution, fact adjudication and
  follow-ups, labels, window reviews, profiles, graph, plane K). Sources ← claims ← facts;
  sources is always on.
- **Deployment scope only.** `REMEMBERSTACK_SELFHOST_CLAIMS_LAYER` and
  `REMEMBERSTACK_SELFHOST_FACTS_LAYER`, both default `true`; `setup` writes them to
  `deployment_processing_layers` (no row = both on) under an exclusive *layer fence* and refuses
  facts without claims. No per-document, per-source-kind or per-ingest setting, no runtime API.
- **One boundary per layer** — claims at `embed_chunk` completion, facts at the extract barrier
  and the D90 empty path — decided in the completing transaction under the shared layer fence and
  the D135 lineage lock. Without a configuration row it enters exactly as today. In a *configured*
  deployment it records a *gap* and runs the same **advance** procedure the backfill uses, so a
  version enters a layer only after every earlier version of its lineage reached that layer's
  reuse *frontier* (claims: occurrences complete and `embed_claim` succeeded; facts: full
  reconcile). When facts are not entered,
  the facts boundary opens the **claims tail**: `embed_claim` and `reconcile` at
  `reconcile-2026.07:claims`, which runs the full reconcile logic but opens no `label_relation`
  and no window review, so existing facts stay exact while facts are off (profile refresh is the
  one paid exception, only when facts exist).
- **Configured deployments only:** living supersession waits until the current version's claim
  occurrences are complete, checked and applied in one transaction under the lineage lock; and a
  version's claims tail waits until no earlier version of its lineage has fact work in flight, so
  older fact work always runs while its claims are current — the always-on order — and retired
  testimony never becomes a fact. The claims frontier includes the version's `embed_claim`, so a
  successor never reuses a claim that has no vector.
- **Off drains:** boundaries stop entering; versions that entered finish the layer; retrieval
  and readiness stop using it; data is kept. Only lineage-level window reviews are held. Deletion
  and hard forget are never gated.
- **On later backfills in lineage order** through the same advance procedure, invoked by
  boundaries, frontiers, deletions (including current-version repointing) and `setup`'s seeding.
  Snapshot lineages are processed every version oldest first (equal to always-on processing);
  living lineages at their current version only — older unentered gaps are discharged, and reopened
  if deletion makes their version current again. Backfill rows and the follow-up rows they open
  (including fact-application projection repair and window reviews) take the backfill lane; lanes
  order and budget work rows but do not isolate the shared per-entity application stream. Coverage is
  derived from open gaps. Rule 4 holds: no re-chunking, no chunk re-embedding, unchanged reuse
  identities, each later snapshot version pays only for its edit.
- **Readiness** expects the enabled layers' stages (all on: unchanged; facts off: `reconcile` at
  either version). `processing_profile_id` is `<cost class>-standard-v1`, `-claims-v1` or
  `-sources-v1` (D150; for example `doc-text-claims-v1`); `profile_complete` certifies every stage the measured profile requires
  (standard: today's predicate), otherwise `failed` / `processing_profile_changed`. Frontiers order
  lineages; they are not readiness.
- **Retrieval** reads the served (enabled) layers. A `layers` selection on
  `POST /operations/{name}`, the sandbox execution routes, both SDKs, the CLI and
  `remember mcp --layers` narrows it without changing any agent tool schema. Reads have channels
  and mandatory dependencies (`entity_ids`, a claim search's `entity_id` filter need facts).
  Disabled layers are refused (409 `layer_unavailable`; existing sandbox codes); an empty answer
  with an unconsulted channel is a `boundary`, never `known_empty`; backfilling sandbox reads warn;
  `GET /processing-layers` reports states; catalogues list only served tools. **No response model
  changes**, so default responses, descriptors and the manifest hash are byte-identical.
  `combined_context` composes exactly per admitted set; a child with no admitted channel is a
  synthetic empty `boundary` envelope of its grain (fact or evidence). P3 serves only a snapshot built for the served set; the
  knowledge mount is not published without facts.

**Alternatives rejected.** Finer-grained scopes; serving or deleting an off layer; holding queued
work; a currency-only claims reconcile; unordered backfill; backfilling old living versions; a
stored coverage flag; a `layers` tool argument or `Envelope` field (changes the pinned agent
surface); separate summary or entity layers (analysis §8).

**Consequences.** Two tables, one migration, one new read route. Self-host workers serve the
backfill lane when their steady route is idle. A living lineage's history in a backfilled layer
starts at its current version. The managed cloud must register the two new profile ids before a
managed deployment switches a layer off. LoCoMo, existing deployments and existing clients are
unaffected while every layer is on.

**Refines.** D90 (the empty path opens the claims tail when facts are not entered); D54 and the
evidence lifecycle's reconciliation (a claims-mode component version; the living supersession
guard); D84/D88 (the extract barrier opens normalisation only when facts are entered);
orchestration §3 (layer backfill; self-host serves the backfill lane); D136 §3.4 (the tool list
follows served layers); D87 and D114 (exact composition per admitted layer set; the synthetic
fact child).

**Authority:** [design](plan/designs/processing_layers_design.md),
[analysis](plan/analysis/processing_layer_toggles.md),
[delivery](plan/plans/processing_layers.md); reviews r1–r9 and responses in `design/reviews/`
(`REVIEW_gpt-6.1-sol_d143_design_r*`, `RESPONSE_d143_design_r*`).

---

## D147. A deployment's engine is built from explicit settings and can run beside others in one process

> **Amended by [D170](#d170-metered-conversion-by-url-proves-what-it-read-and-runs-paid-requests-only-against-pre-issued-slots) (2026-12-05).**
> Under a v4 PDF token profile a by-URL route is used only if it implements the
> verified protocol: it returns the size and SHA-256 of what it read and runs paid
> requests only against slots the worker commits first. Other by-URL routes keep
> this entry's behavior in unmetered and v3 deployments.

> **Extended by [D155](#d155-the-corpus-filesystem-is-a-mutable-tree-of-document-folders).** Corpus publication is engine-owned work
> invoked through the same explicit context, `run_task` and delivery collector.
> D74's per-document corpus erasure/replay uses the separately durable manifest store.
> No hosted scheduler or correctness authority is added to this repository.

> **Amended by [D165](#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror) (2026-12-01).**
> Direct-upload copies and refused objects are deleted through durable discard items, never in
> the request, and the per-key serialization of registration and discard is no longer required
> (marked inline below).

**Status:** accepted (owner direction 2026-11-06, relaunch plan phase 2 item c). Merged
as D144 in #531 and renumbered the same day to avoid colliding with decisions being written
in parallel. D144 is unused; D145 is the claim-lease decision, D146 the stage-class worker
decision and D148 the egress decision.
**Date:** 2026-11-06.

**Context.** Until now one process served one deployment. The self-host profile read the
database URL, deployment identity, buckets, object-store credentials and model-provider key
from process environment variables. The HTTP API captured that one deployment's
capabilities when it was built. A worker could only claim "the next due row on my route",
never a row it was told about. A program that wants to use the engine as a library for
several deployments (for example a host that keeps each deployment in its own database
and receives one task at a time from a push queue) had nowhere to plug in. It would have
had to fork the profile, or swap environment variables between requests, which leaks one
deployment's values into another's work.

**Decision.** Three generic seams, with no multi-deployment machinery in this repository:

1. **Explicit settings.** `EngineSettings` (`rememberstack.profiles`) holds every value
   that differs between two deployments' engines: `deployment` (`SelfHostSettings`:
   identity, buckets, limits), `database`, `object_store`, `model_provider` (the
   provider account and key) and `work_ledger` (retry backoff and spend budgets).
   `SelfHostProfile.from_settings(settings)` builds one
   deployment's context (database engines, stores, model provider, optional
   `TaskQueuePort`) from it alone. `EngineSettings.from_env()` is just the default way to
   make one, and it is what `python -m rememberstack.profiles.selfhost` uses. The profile no
   longer reads the database URL or provider settings from the environment after
   construction. Migrations and the worker's `LISTEN` connection use the profile's own
   engine URL. Model *policy* (which model each stage calls, embedding model,
   adjudication engine) and the accounts of the optional converter providers (Mistral OCR,
   image description) and of System One still come from the environment. They are the
   same for every deployment a process serves, so they are the host's accounts, not any
   one deployment's. *(Clarified 2026-11-24, D126: on `REMEMBERSTACK_TYPESAFE_ROUTE=openrouter`
   System One uses the deployment's own `model_provider` key, base URL and ZDR flag
   instead; only the direct `typesafe` route uses the process-wide TypeSafe account.)*
2. **Run one named task.** `run_task(context, processing_id)` (`rememberstack.profiles`)
   reads the row's route from the context's database and runs it through the ordinary
   worker boundary (`Worker.run_one`, with a claim restricted to that row by
   `WorkLedger.claim_one(processing_id=…)`). It uses the same due rule, attempts,
   retries, budget parking, dead-lettering and chain follow-ups as a looping worker. A row
   that is gone, not yet due, finished, or claimed elsewhere answers `no_work`. A row of
   another deployment is refused. Retries are announced through the context's
   `TaskQueuePort`, which defaults to the `pg_notify` shell (§3 of the packaging design).
3. **Per-request API context.** Every HTTP route reads its deployment id and capabilities
   (`ApiDeployment`) from one FastAPI dependency, `deployment_context`. By default it
   returns the deployment `build_api` was composed with. A host replaces it with
   `app.dependency_overrides[deployment_context] = resolve` and returns each request's
   own `ApiDeployment` (`SelfHostProfile.api_deployment()`). The D74 admission barrier
   uses the same per-request deployment, and so does the perimeter (item 5). Only the
   startup readiness check stays composed per app.

4. **What a push-delivery host needs on top (2026-11-06, relaunch designs).**
   - *New work is announced through the context's queue.* Every work row is inserted by
     `enqueue_on`, which records it while a collector is active
     (`rememberstack.spine.new_work`). `run_task` collects during the task and, once it has
     finished, announces each created row (its stage's successors) through the context's
     `TaskQueuePort`. An `ApiDeployment` with a `task_queue` does the same for the rows a
     request creates (an upload's `convert` row). Without a `task_queue` the API leaves the
     insert trigger's `pg_notify` as the only wake, as before. Collection is best effort and
     a failed announcement is only logged: the host's janitor, which re-announces due rows,
     is what makes a lost announcement harmless.
   - *Replaceable conversion.* `conversion_routes` (MIME type to `Converter`) on the
     profile and `from_settings` replace the routes `SelfHostSettings.conversion_routes`
     names, in both the `convert` stage and the upload admission check. Example: a host
     whose converter calls an isolated conversion service, while claim, lease, artifacts
     and completion stay with the trusted worker.
   - *Conversion by reference (2026-11-07, owner: no transport-driven upload caps).* A
     route that implements `UrlConverter` (`accepts_url`, `url_ttl_s`,
     `convert_from_url(url, size, mime, hints)`) is handed a pre-signed `GET` URL for the
     raw object, its size and MIME type instead of the bytes, whenever the raw store
     implements `PresignedReadPort.presign_get(key, ttl_s)` (the S3 adapter does) and the
     version's size is known; the worker never reads the object. Every other route or store
     keeps the in-process bytes path, the self-host default. The same capability lets an
     OCR or vision route have its provider fetch the input by URL instead of receiving
     uploaded bytes. Usage the route incurs is returned in `usage_events` and metered as
     for any route; the route's provider limit is checked before the URL is signed. On the
     bytes path, a non-PDF file over its family's reading limit is carded from its size
     and MIME alone (`CardConverter.convert_unread`), so the convert stage never reads an
     oversized object. The reading limits
     (100 MB for office and PDF, 200 MB for spreadsheets; D138, D139) guard this process,
     which would read the file, so they apply only on the bytes path (owner,
     2026-11-07): a file over its limit whose route fetches it by URL from a presigning
     store goes to that route instead of being refused (PDF) or carded. A route's own
     declared `provider_limit_bytes` still applies.
   - *PDF OCR in page batches (2026-11-07, owner: no caps).* The OCR provider takes about
     50 MB and 1,000 pages per request (`MistralOcrSettings.max_document_bytes`,
     `max_document_pages`). A PDF over either is split with pdfium into page-range PDFs
     that each fit. Each page is first measured alone (a one-page PDF saved to a
     counter from a freshly opened source), and a batch takes pages while those sizes add up to at most the byte
     ceiling, so no candidate runs past what fits whatever the page sizes (it is shrunk
     in the rare case its own save is still over); each batch is OCR'd, its pages are
     renumbered from the batch's first page, and the folded response is metered (every source page, one
     `ocr` usage event) and normalized exactly like one call, so every page is still
     OCR'd. Each batch's own response metadata is kept under `batches` in the interchange
     asset. Below both ceilings the request and the result are unchanged, so no version
     changes. Only a single page over the byte ceiling fails. Each candidate batch is
     built in one locked pdfium operation (open, copy pages, save to a temporary file,
     close), so nothing native outlives the lock; only a batch that fits is read. A
     failure after billed batches (including a disk error while splitting, which pdfium's
     save would otherwise swallow) carries their usage. `PdfConverter.convert_path(path,
     mime)` and `MistralOcrConverter.convert_path` do the same from a file on disk, for a
     host (such as a conversion service fed by URL) that must not hold a large PDF in
     memory; the PDF route no longer declares a pre-OCR byte limit.
   - *Register a stored object (2026-11-07).* `UploadIngestor.ingest_stored(deployment_id,
     key, size, mime, filename, title=None, source_path=None, ingested_by=None)` ingests a
     file a client wrote to the raw store itself (direct multipart upload by pre-signed
     URL). The engine streams the object once (`StreamingReadPort.iter_bytes`) to hash it
     into a temporary file and classifies it on a memory map of that file, so the object
     is never held in memory whole; content detection gives the same answer for a mapped
     file as for its bytes, reads it in bounded windows, and for a mapped file does not
     recognise an office package whose ZIP directory exceeds 64 MiB (about 700,000
     entries; a starting point) or whose `mimetype` member uses a compression other than
     stored or DEFLATE (ODF requires it stored), so a crafted package cannot exhaust
     memory. Bytes in memory keep the previous behaviour exactly. D74 admission, MIME
     validation, versioning and D55 deduplication are exactly those of `ingest`. The raw
     object stays at `key`, which becomes the version's raw object; the engine neither
     copies nor moves it. `key` must be `uploads/<id>` with an opaque id of 16–128
     characters from `[A-Za-z0-9_-]`, because hard forget purges a version's raw key in
     every store and its manifests are immutable. Each content keeps one raw object, the
     first one recorded, and only that one is purged by hard forget; so when identical
     bytes are already stored under another key, that version answers and every ingest
     path (`ingest`, `ingest_observed`, `ingest_stored`) deletes the copy it wrote or was
     given (*amended by [D165](#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror),
     2026-12-01: through a durable discard item committed with the registration and deleted by a
     worker, never in the request; a refused object also gets an item, and `raw_object_deleted`
     means that item was committed*). Callers never delete registered objects. A refusal (declared size, content type,
     managed metering, a forgotten identity, invalid metadata) raises
     `StoredObjectRefusedError(refusal, raw_object_deleted)`: the engine deletes the refused
     object (*by a D165 discard item, 2026-12-01; `raw_object_deleted` means the item was
     committed*) unless a content keeps the key as its raw object.
     **Staged-key guarantee amended 2026-12-01 by
     [D165](#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror).**
     Storage and database failures while streaming, classifying or registering the staged
     object leave the key intact for retry. A refusal, or `ForgetNotCompleteError` for a
     forget still erasing (which keeps its forget ID), is raised after a discard item for
     the object is committed; nothing is deleted in the request, and nothing fails after
     the registration commits.
     `UploadIngestor.discard_unregistered(deployment_id, key) -> bool` applies the
     same rule on its own, for a host sweeping uploads that were abandoned before
     registration (unregistered bytes would escape hard forget): it deletes the object
     unless a content keeps the key and returns whether it did. The caller serializes
     registration and discard per key (*superseded by D165, 2026-12-01: `discard_unregistered`
     records a discard item, and a discarded key is never made the kept object, so no
     serialization is needed; `ingest_stored` of a discarded key is refused unless its content is
     already kept under another key*). The declared size must
     match, and the uploader chooses the storage class (D51 routing is not applied). A
     metered deployment measures the version in the convert stage, as for every ingest
     path (D150); registration itself measures nothing.
   - *No deployment state on local disk.* (**Withdrawn by [D159](#d159-archive-and-forget-replace-delete-forget-hides-at-once-and-sweeps-until-clean)**: forget records live in
     PostgreSQL; this setting is removed.) `SelfHostSettings.forget_manifest_bucket_name`
     keeps D74 hard-forget manifests as immutable objects in that dedicated bucket
     (`ObjectStoreForgetManifestStore`, same contract as the local root) instead of
     `forget_manifest_root`. The bucket must not be one of the ordinary data buckets, so
     restoring those never rolls forget intent back.
   - *Per-bucket credentials.* `EngineSettings.object_store_by_bucket` gives a credential
     per bucket name, for stores that issue one key per bucket; other buckets use
     `object_store`.
   - *Pool control.* `from_settings(engine_options=…)` passes extra `create_engine`
     keywords to the main engine (for example `NullPool` for a worker that must hold no
     connection between tasks, or a pool sized to a worker's concurrency);
     `SelfHostProfile.close()` disposes every engine.

5. **One app, a perimeter per request (2026-11-06).** `ApiDeployment` also carries the
   request's perimeter: `auth`, `direct_admission` and `spend_lease`. The perimeter gate
   resolves the request's deployment first, by calling the app's `deployment_context`
   override with the request (a plain or `async` function; it may raise `HTTPException`)
   exactly once: the gate keeps the override as the app's resolver and points the
   override at the resolved value, so `Depends(deployment_context)` anywhere, including
   included routers, returns the deployment that was authenticated. It then authenticates
   against that deployment, admits under its limits, and the spend
   lease middleware uses its lease. Without an override the composed deployment applies,
   exactly as before. Routes, the D74 barrier, the scope check, ingest attribution and
   open-query principal forwarding all read the same resolved deployment, and every route
   is built held so per-request admission keeps its slot accounting.
   `install_browser_origins(app=…, origins=…)` is public for a host composing its own app.
   `build_api(ingest_scope_routes=[("POST", "/uploads/{id}/complete"), …])` (and
   `SelfHostProfile.api(ingest_scope_routes=…)`) lets a narrow ingest credential reach a
   host's own routes mounted in the app, as it reaches `POST /ingest`; every other host
   route needs write. Route scopes are matched on the router's own path, so an app
   mounted under a prefix classifies its routes exactly as an unmounted one.
   `SelfHostSettings.query_role_host` / `query_role_port` send customer SQL straight to
   PostgreSQL when the database URL points at a pooler, and `query_role_sslmode` /
   `query_role_sslrootcert` set that connection's TLS (unset: libpq defaults).

No module-level variable holds a deployment's values. Per-deployment state lives on the
profile, so a host may hold several profiles in one process.

**Alternatives rejected.**
- A tenant resolver, a deployment cache or a push-queue dispatcher in the engine. These
  are a host's concerns: they are not needed to run one deployment, and D60 keeps them out.
- One FastAPI app per deployment behind a router. It works without engine changes, but
  builds every route set once per deployment and gives no seam a host can reuse.
- Swapping environment variables per request. It is unsafe under concurrency.

**Consequences.**
- `build_api`'s keyword signature stays backward compatible (item 4 adds an optional
  `task_queue`), and the OpenAPI document is unchanged
  (the dependency adds no parameters).
- A capability missing from a request's `ApiDeployment` answers 404, as an unmounted
  route would.
- `two_deployment_contexts_pg` proves two contexts over two databases in one process: the
  API overridden per request, and `run_task` interleaved.

**Refines.** D61/D62 (the queue port and the composition root: the profile is now one
deployment's context, built explicitly); packaging design §3 and §5.

**Authority:** [packaging design §5](plan/designs/packaging_distribution_design.md#5-deployment-profiles).

## D145. A claim is a renewable lease; a reaper takes back the claims of dead workers

**Status:** accepted. **Date:** 2026-11-06.

**Context.** A claim moved a `processing_state` row to `running` and only the worker's own
complete or fail moved it on. A worker killed mid-task (out of memory, a restarted container, a
preempted cloud instance with seconds of shutdown notice) left its row `running` forever: it was
never retried, the stages after it waited, and a hard forget, which waits for running work to
drain, could not start. Complete checked only the row and `running`, so a worker that resumed
after a long stall could also finish a row that had since been handed to someone else. This
blocked running workers anywhere they can be stopped at short notice, and any autoscaling.

**Decision.**

- Claiming sets `processing_state.lease_until = now() + lease` (default 60 s,
  `REMEMBERSTACK_WORK_LEASE_S`). The claimed attempt number identifies the claim.
- The worker renews the lease every third of the lease while the handler runs.
- Renewal, complete, fail and cost recording succeed only for the row's current `running`
  attempt. A worker whose attempt no longer matches discards its result and reports
  `lease_lost`; a provider call it finishes after that is not recorded, like a killed worker's.
- Each worker periodically sweeps the stages it serves: an expired `running` row with attempts
  left returns to `pending`, due now, and is announced; a row whose `attempts` reached
  `max_attempts` is dead-lettered (claiming requires `attempts < max_attempts`, so requeueing it
  would strand it) and its handler's terminal-failure finalizer runs.

**Alternatives.** A heartbeat table separate from the ledger was rejected: the lease is claim
state and belongs on the row D67 already made the single home of delivery state. Returning
expired rows as `failed` with a retry backoff was rejected: a dead worker is not evidence that
the input is bad, and the attempt count already bounds a task that kills its worker every time.

**Consequences.** Migration `p9_43_0064` adds the column, a `running ⇒ lease_until IS NOT NULL`
check and the reaper's partial index, and gives rows already `running` an expired lease so the
first sweep recovers them. [Orchestration §6](plan/designs/orchestration_design.md#claim-leases-and-the-reaper-d145)
holds the contract; [schema §2](plan/designs/postgres_schema_design.md) the column, index and
queries.

## D146. One worker process serves a class of stages, with a fixed number of tasks in flight

**Status:** accepted. **Date:** 2026-11-06.

**Context.** Each pipeline stage ran in its own worker process (fourteen in the stock Compose),
each importing the full dependency set, holding its own database pool and `LISTEN` connection,
being woken by every notification, and running one task at a time. Almost every stage spends
its time waiting on a model, embedding or database call, so this was the most memory for the
least concurrency: about two thirds of an idle deployment's memory, and one task per stage in
flight even during a large upload. A combined worker must still never run out of memory, and
conversion's memory grows with the input.

**Decision.**

- Two **worker classes**: `convert` (the `convert` stage) and `llm` (every other stage).
  `worker --class convert|llm [--concurrency N]` serves every stage of its class from one
  process with N tasks in flight, each in its own thread. Starting points to be measured:
  `convert` 1, `llm` 20. No dynamic memory accounting: a class's process is sized as peak memory
  per task × concurrency + headroom.
- **Fair order:** a free slot claims from the first route with due work in the order steady
  lanes, then backfill lanes, each with stages downstream first, so work already in the pipeline
  drains before new uploads take the slots. One probe query finds the routes with due work.
- **Delivery is unchanged:** `LISTEN/NOTIFY` wake-ups and `SELECT … FOR UPDATE SKIP LOCKED`
  claims (D67). A wake-up rouses one idle slot; a slot that finds work rouses one more. Claim
  leases (D145) make it safe for a class process to die with many tasks in flight.
- A process's database pool is sized from its concurrency.

**Alternatives.** One process per stage with in-process concurrency keeps fourteen idle
interpreters. A single class for everything lets one large conversion share a process, and its
memory, with twenty LLM tasks. Asynchronous handlers would need every handler and adapter
rewritten; threads reuse the synchronous handlers, which share no mutable state.

**Consequences.** The stock Compose runs `worker-convert` and `worker-llm`
(`REMEMBERSTACK_SELFHOST_CONVERT_CONCURRENCY`, `REMEMBERSTACK_SELFHOST_LLM_CONCURRENCY`) instead
of fourteen stage workers; `worker --stage` is gone. Contract in
[packaging §3, worker classes](plan/designs/packaging_distribution_design.md#3-task-execution--one-model-two-delivery-shells).

## D148. Object-storage bytes are reported per worker attempt

**Status:** accepted. **Date:** 2026-11-06.

**Context.** When the object store is reached over a network that bills transfer (another
cloud, another region), the bytes each stage reads and writes become a running cost. Nothing
measured them, so it was unknown which stages move the most data or whether compressing
artifacts would pay for itself.

**Decision.** The networked (S3) object-store adapter reports every object it reads, and every
write it sends, into a per-task counter that the worker opens around each claimed attempt. The
attempt's `worker.run` telemetry event carries the totals as `object_bytes_read` and
`object_bytes_written`. No new store, table or exporter: the existing worker event is the
metrics path, and per-stage totals are a sum over it. The local-filesystem adapter is not
counted (no network transfer), nor are calls outside a worker attempt (API, setup), nor calls
on helper threads a handler starts itself (today those make only model calls). Artifact
compression is not part of this decision; these numbers are what would justify it.

**Consequences.** [Orchestration §7](plan/designs/orchestration_design.md#7-observable-state-and-telemetry--no-dashboard-subsystem)
lists the attributes; the observability docs describe them.


## D149. Reuse query embeddings within a request; prune unrequested fact statistics

> **Amended by [D180](#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) (2026-12-11).** Read-time pruning of unrequested
> statistics stays a valid optimization, but it is no longer the scaling
> strategy: a value that a supported read sorts, filters or joins on, or
> shows on a row whose input grows with the deployment, is stored at write
> time under D180's contract. The forward and reverse merge-redirect walks
> below describe the execution shipped at the time; under D180 a merge
> expansion whose size grows with the deployment must still do work
> proportional to the page, for example from a stored survivor mapping
> ([D181](#d181-entity-survivors-are-stored-at-write-time) stores
> it). Request embedding reuse is unchanged.

**D168 amendment (2026-12-01).** A receipt held until its read releases its
session has not failed when its vector is cached; if it then cannot be
recorded, the release fails the request, so no returned answer used it.

**D153 amendment (2026-11-12).** Shared statement-local coverage/endpoint
eligibility and constrained decision/mention/chunk provenance replace repeated
per-candidate entity-authority expansion. D153 specifies both entity-driven
nomination and candidate-driven hydration, canonical fact-source factoring,
and actual-plan qualification. This amends physical execution; request embedding
reuse, one snapshot/deadline, source/time eligibility, demand-pruned counts
and paid-product reuse remain unchanged.

**Status:** accepted. **Date:** 2026-11-06.

Entity membership starts from candidate IDs and indexed provenance; scoped
merge expansion walks indexed redirects from requested terminals. Forward
survivor lookup starts at its source row, with cycle-safe recursion and no
fixed depth cap. Fact-ID nomination must not compute unrequested evidence counts. Its one-row
aggregate uses a left lateral join so PostgreSQL can remove it without
changing membership or returned counts. Eligibility predicates remain before
the relevance cut; this does not remove source or temporal correctness.

An operation embeds identical query text once per engine, deployment, model
and dimensions. Its D91 scope owns the vector and synchronized call ordinal;
nested channels share it, separate requests do not. Only actual provider
calls create cost receipts. This amends D91's repeated-embedding/ordinal
implementation; the ledger and fail-closed accounting contract stay intact.
No ingestion or paid-product reuse identity changes.

See [analysis](plan/analysis/retrieval_work_amplification_20261106.md),
[D91 §4.2](plan/designs/request_path_metering_and_cost_export_design.md#42-request-scope-exact-interface)
and [D142 §8.2](plan/designs/postgres_p1_search_projection_design.md#8-query-and-filtering-contract).


## D150. A metered deployment measures each new version in the convert stage

> **Amended by [D170](#d170-metered-conversion-by-url-proves-what-it-read-and-runs-paid-requests-only-against-pre-issued-slots) (2026-12-05).**
> Under a v4 PDF token profile a by-URL PDF is counted through
> `count_pages_verified`, which also returns the size and SHA-256 of the object
> counted; `count_pages_from_url` below remains the v3 path.

> **Extended by [D184](#d184-managed-sources-to-full-layer-upgrades-use-a-separate-immutable-upgrade-measurement-scope) (2026-12-15).**
> Original `-sources-v1` ingest measurements remain immutable and one-per-version under
> `measurement_scope = 'ingest'`. A separately authorized one-way upgrade from sources to full
> adds at most one sibling `measurement_scope = 'layer_upgrade'` row bound to the closed parent
> measurement and emits `rememberstack.layer_upgrade_measurement.v1`.

**Status:** accepted. **Date:** 2026-11-07. **Amends:** the managed text metering of
D139, D143 §4.5 and D147 (in-entry notes).

**Context.** A managed deployment (one with a meter scope) reports how much work each new
source version needs to a commercial control plane, which places holds on the customer's
balance before any work that costs money. Until now the engine measured at ingest, and
only plain UTF-8 text and Markdown up to 10 MB could be measured: every PDF, office
document, HTML page or larger text was refused at the door (`409`/`413`/`422`), and the
accepted bytes were staged in the measurement row until approval. The control plane's
D94 asks instead for one generic receipt per source version — a cost class, an integer
quantity and its unit — with every PDF page billed as one `doc-scan` unit and any other
text a provider-free route reads billed as `doc-text` characters.

**Decision.** Measurement moves from ingest into the convert stage, where the route that
will read the file is known.

- *Which class.* The conversion route decides (`core/metering.py`). The `pdf` route —
  every page through OCR (D139) — is `doc-scan`: the page count from the page tree,
  taken **before** the OCR call, through the route's `count_pages` (bytes) or
  `count_pages_from_url` (a by-URL route, D147). A local reading route (text, Markdown,
  code, HTML, EPUB, office documents, email, notebooks, spreadsheets, delimited files,
  datasets) is `doc-text`: the whitespace-normalized character count of the
  `document.md` it produced. These routes call no model provider, so counting their
  output still comes before every paid stage (structure models, embeddings,
  extraction). `card` reads nothing and has no processing measurement or processing
  charge; retained resources still follow D152 independently. Any other route has no
  managed cost class, and a metered deployment fails the version
  (`rate_class_unavailable`) rather than run provider work it cannot bill.
- *Parking.* After recording the measurement the convert work parks with the defer
  reason `admission`, which no claim takes. The meter drain's approval releases it in the
  same transaction that records the approval (`release_admission_on`); the park reads the
  approval under the lock the approval takes, so a race leaves the work queued, never
  stranded. On release, a PDF is OCR'd; a reading route re-chains its stored reading
  (replay before regenerate), so nothing is converted twice.
- *Ingest refuses nothing for metering.* Every entry point writes the original to the raw
  store at once and enqueues convert, metered or not. Unchanged bytes create no version
  and are never measured, so there are no `no_op` receipts.
- *Receipt.* `rememberstack.ingest_measurement.v3`: role `primary`, the Project triple,
  stable opaque lineage and source-version IDs, `format_family`, `cost_class`,
  `native_quantity`, `unit` (exactly one per class: `normalized_character`, `page`,
  `image`, `millisecond`), canonical source bytes, classifier and algorithm versions,
  the processing profile and `measured_at`. The terminal receipt
  (`rememberstack.document_version_outcome.v3`) is `succeeded` or `failed`. The
  processing profile is `<cost class>-<layers>-v1`, the layers being D143's
  `standard`, `claims` or `sources`.

**Alternatives.** Measuring office and HTML text at ingest would run every converter twice,
inside the request, and the shared API of a hosted deployment does not convert at all.
Billing a PDF by its text layer or splitting text and scanned pages contradicts D139.
Staging bytes in the outbox cannot hold large files (PostgreSQL's `bytea` stops at 1 GB)
and is moot for objects a client already uploaded directly. Refusing formats at ingest
turned a pricing gap into a capability gap.

**Consequences.** A metered deployment accepts every format its routes read, of any size
the routes handle. One reuse boundary is declared (CLAUDE.md Rule 4): the ingest-time text
classifier stored every metered text as `text/plain` or `text/markdown`; without it a metered
deployment keeps the registry MIME, so CSV, code, configuration and logs take their own D138
routes (`table`, `text` with their postures) like an unmetered one. A lineage whose previous
version was ingested under the old classifier re-converts, re-chunks and re-extracts once at its
next version, accepted because the hosted service relaunches without customer data. The meter outbox drops `staged_content` and the `no_op` disposition
and gains `cost_class`, `unit` and `format_family` (`p9_46_0067`, which refuses to run
while staged originals remain undrained). Unmetered deployments are unaffected. The
control plane must accept the v3 receipt before a deployment runs this release.

*Amended 2026-11-24 (managed image reading).* The `image_ocr_description` route (Mistral
OCR plus one vision-model description of every PNG or JPEG, D65/D115) is `image`: one unit
(`image`) per source version, recorded **before** either provider call, and the work parks
for approval exactly like a PDF's pre-OCR page count. The quantity is always 1, so nothing
is read to measure it; the receipt's algorithm version is `one-still-image-v1`, and the
classifier version becomes `route-cost-class-v2`. A metered deployment that routes images
to `card` still pays only for storage. The route's input ceiling (the smaller of the
description and OCR byte limits) is its `provider_limit_bytes`: a larger file fails the
version before measurement, download or any provider call, as an over-limit PDF does.



## D151. Parallel identity matches survive ordinary profile enrichment

> **Superseded in part by [D176](#d176-remove-t3-auto-accept-in-entity-recognition-decision-api-only-matching) (2026-12-09).**
> T3 auto-accept (`t3_accept` / `t3_accepts()` / `t3_match`) is removed. Every
> candidate snapshot that reaches inference under D171 is decided by one
> provenance-aware Jev T4 call, with T3 embeddings used strictly for candidate
> ranking (`t3_outcome = "scored"` for a scored sole candidate; `"accepted"`
> and `"below_threshold"` remain historical). Historical `t3_match` rows stay
> valid anchor producers in `document_bindings.py`. The resolver generation is
> `resolver-2026.12d`. Everything else in this entry stands.

> **Superseded in part by [D171](#d171-one-entity-per-document-and-name) (2026-12-07).**
> "A peer anchor" is no longer among the changes a completed match ignores
> when that anchor is in the mention's own document and name: every outcome
> reached outside the lemma lock commits only if the document's entities for
> the name are unchanged. Otherwise the next attempt decides from the current
> state; when a peer made the first decision for that document and name, it
> replays the peer's entity without another model call. The new-entity check
> keeps its candidate comparison; its document-membership part is that same
> common check. A peer's decision for the same document and name that leaves
> the set of entities unchanged, such as a newer anchor for an entity the
> document already has, does not discard an outcome; it can move the default
> that a `document_default` decision then commits. Still binding: matches survive
> profile, alias and candidate changes and decisions in other documents; no
> provider call holds a lock; bounded attempts.

**Decision (2026-11-10, owner authorized).** Separate the commit rules for an
existing identity match and for creating a new entity. A model match is a
verdict against its supplied evidence snapshot. Under short hard-forget,
live-lineage, shared identity and lemma guards, follow the selected entity's
redirects to an active root and record the decision. Ordinary profile/alias
updates, candidate ordering or a peer anchor do not repeat inference. A missing
or retired target still requires another attempt.

A new-entity decision separately reloads the bounded candidate IDs and local
document identity memberships under the lemma lock. A membership change retries
against the new identities; unchanged profiles are not a prerequisite. Keep
same-name distinct referents possible. No provider call holds a database lock,
no global serial worker requirement is introduced, and no retry/DLQ failure is
hidden. Hard forget's ordinary-work drain and active barrier remain mandatory.

**Rationale and tradeoff.** Broad snapshot equality made normal enrichment
invalidate paid decisions and caused observed retries/DLQ under parallel
normalization. The new policy removes this artificial dependency. It deliberately
accepts a match based on earlier evidence even if a new candidate or fact arrives
before commit. Selected/canonical IDs, the existing bounded decision audit,
commit policy and an input digest retain provenance; this is not a claim that
the latest evidence would produce an identical model answer.

**Scope and cost.** New resolver generation, unchanged model prompts, thresholds,
normalizer outputs and chunk/extraction/embedding reuse keys. No migration,
second registry, raw profile audit copies, automatic re-ingestion or automatic
replay path. Profile vectors still require exact input hashes. Same-lemma
creation races are protected; different-name identity recall stays bounded by
the existing candidate generator. Real PostgreSQL parallelism tests prove
commit behavior and provider counts; benchmark accuracy and production
throughput require separate measurements.

**Design:** [entity identity §3.3.2](plan/designs/entity_identity_and_retrieval_design.md#332-parallel-resolution-commits-a-match-against-its-decision-snapshot-d151).
**Analysis:** [parallel identity resolution](plan/analysis/parallel_identity_resolution.md).
**Amends:** D99 whole-snapshot equality and D102 in-flight binding invalidation;
retains D95/D100 identity decisions, D21 reversible merges and D74/D135 deletion.
[D167](#d167-conservative-recognition-split-early-merge-late) later replaced D100's T4 policy; D151's commit rules apply to it unchanged.

## D152. Engine-owned storage capture consumes complete provider evidence

**Status:** accepted on this PR's coordinated merge; not implemented.
**Date:** 2026-11-11. **Extends:** D61's substrate evidence boundary.
**Design:** [retained-storage consumer](plan/designs/storage_capture_consumer_design.md).
**Analysis:** [source and scope](plan/analysis/storage_capture_consumer_20261111.md).

**Context.** A provider's complete entry inventory does not know E/K/P purpose;
a processing receipt does not describe every retained copy or actual native
commit. A maximum processing sequence and four provider counters are therefore
insufficient storage evidence. A read-only recovery observation must remain
available when ordinary customer growth is parked.

**Decision.** The complete OSS engine owns native allocation/reference capture,
resource purpose, matching to qualified scoped provider evidence and exact
immutable evidence/ACK membership. Adapter facts remain separate from customer
funding and from memory truth. One bounded original native engine view and
matching provider witness cover the requested instant; complete paged extraction
follows release of the short guard. No live-listing or watermark fallback is
retained. The provider boundary and closed content-free engine records are
specified in the design, including native filesystem identity distinctions.
The provider captures a nonempty exact same-organisation/cell filesystem set;
the managed adapter independently keeps its four distinct role binding.
(**Amended by [D159](#d159-archive-and-forget-replace-delete-forget-hides-at-once-and-sweeps-until-clean)**: three roles, raw, artifacts and corpus; the forget-record role is gone with
its store.)
(**Amended by [D173](#d173-a-forgotten-document-leaves-nothing-a-storage-capture-must-match)**:
a retired original that no surviving version uses is not a reference, and
a forgotten document's objects that a sweep has not deleted yet are
classified by the writer grammar, in no component. The two completeness
checks are unchanged.)

**Alternatives.** Counter sums conflate canonical, staged and replicated data;
processing sequence prefixes admit uncommitted holes; row-byte estimates change
the allocated quantity; a cloud-side classifier moves memory correctness outside
D60. Making this observation depend on a new all-writer financial permission
system adds a different unchosen contract. That broader proposal remains explicit.

**Consequences.** Current prices, usable-time quantity, no-debt/held-only
settlement, processing terms and the operator's real 48-hour rule are unchanged.
The managed adapter requires the matching accepted UMC measurement/eligibility
amendment and genuine native/profile qualification. This accepts no new quota,
waiver, public capability or running implementation. D56 source/reuse identities
and D74 privacy authority survive unchanged; capture metadata never enters paid
processing keys. Provider/native capability, classification and cost evidence
must qualify before advertising chargeable evidence.


## D153. Shared eligibility and candidate-constrained provenance

> **Amended by [D180](#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) (2026-12-11).** Two physical choices no longer bind
> where a supported read's work would grow with the deployment: the rejection
> of persisted activity flags and visibility projections ("this evidence does
> not justify that state"), and demand-prunable read-time counts. D180
> supplies the atomic maintenance contract such stored values need and makes
> them the expected remedy. The provenance probe order below describes the
> authority check's semantics; where its execution would grow with a merge
> cluster, D180 bounds the work per candidate. Shared eligibility, the
> provenance order as semantics, the endpoint rule, the accepted partition-probe overhead, the ban on guessed
> time bounds and every correctness boundary below stay binding.

> [D161](#d161-release-corpus-read-transactions-before-object-io-and-retry-contended-migrations)
> amends the migration lock wait and retry policy. The session guard and
> resumable concurrent-index procedure still apply.

> **Fact-path amendment (2026-11-27).** D163 binds each
> candidate's evidence, claim/chunk coordinates and survivor lookups.
> D153's source, visibility and sharing rules still apply.
> [D163](#d163-drive-fact-eligibility-from-its-own-evidence)

**Status:** accepted design on this PR's merge; implementation not yet qualified.
**Date:** 2026-11-12. **Authority:** owner requested Claude Opus approval before
implementation; Opus 5.5 HIGH approved revision `431900b1d` after three reviews.
[Approval](plan/analysis/retrieval_eligibility_reviews_20261112/opus-r3-review.md).

**Decision.** Retain D142's scoped exact/broad indexed ranking. Evaluate shared
entity visibility once per distinct endpoint within a statement, using materialized
ID sets under the existing repeatable-read snapshot. Constrain entity provenance
in its actual decision → mention → chunk → version → any-ready-reading order;
keep document bridges indexed per member and deployment using a fixed C-collated
UUID-text order that avoids competing UUID-key scans under skew. Opus approved
this measured physical amendment at `68e156154` ([review](https://github.com/writeitai/remember-stack/pull/587#issuecomment-6830637190)). Claim/chunk scope uses the same
canonical mention relation in entity-driven and candidate-driven directions.
A private source-qualified fact helper owns actual D140 carried-claim membership
and presentation/counts. D153's original runtime builder composes the tested
subject/object visibility conjunction. Full eligibility precedes each cut.

**Tradeoffs and consequences.** Add a mention chunk-lookup B-tree with native
concurrent leaf construction and a session-scoped migration lock. UUIDs remain
opaque, with measured linear partition-point-probe overhead and no guessed time
filter. Correct stale/missing D140 manifest dependencies and roll actual schema,
catalog, saved-query and D152 guard pins through their normal contracts.
No ranking thresholds, public row shapes, ingestion generations, ID minting,
model calls or paid reuse keys change. No cache, persisted visibility flag,
legacy fallback, reranker or automatic DLQ repair is introduced.

**Original D153 qualification.** The oracle was a real `p9_46_0067`
database. The full-row, visibility, scale, concurrency, manifest/ACL and
completion gates are in the delivery record. D163 uses `p9_55_0076`.

**Design:** [shared retrieval eligibility](plan/designs/shared_retrieval_eligibility_design.md).
**Analysis:** [measured SQL amplification](plan/analysis/retrieval_filtering_reliability_20261112.md).
**Delivery:** [implementation and qualification](plan/plans/shared_retrieval_eligibility.md).
**Amends:** D142/D149 physical read execution and D23 UUID-derived pruning;
retains D54, D56, D67, D74, D140 and D152 correctness boundaries.


## D154. One pagination contract: browse lists page, ranked results disclose, SQL caps refuse silence

**Status:** accepted; implementation on this PR.
**Date:** 2026-11-13. **Authority:** owner request for sensible, consistent
pagination across listing views, propagated to CLI / MCP / SDK and documented.
No users yet: rename directly; no shims, aliases, deprecations or migrations.

**Decision.** Listing surfaces share one contract with three shapes.

**A. Browse lists** (filter-only, exhaustive). Request `limit` (default 50,
max 200) and opaque `cursor`; response `next_cursor` (null exactly at the end —
the only "more exists" signal; a short or empty page with a non-null
`next_cursor` is legal, e.g. when a document-search browse page hits its
lineage scan cap before finding another match). Keyset order on an immutable
key plus id tiebreak. Every cursor carries a short hash of the request's
listing scope (deployment identity and the filters that define the result set); a cursor whose scope
hash does not match the request is rejected with the existing typed
invalid-cursor 400 (or the route's existing typed error). Invalid cursor → 400
(or the existing typed error). No totals, no offsets, no `has_more`. Applies
to: `GET /documents`, `POST /documents/search` (browse mode), section history,
document references, and `GET /lookup/relations` plus
`GET /lookup/observations` without `property_query` (keyset browse ordered by
`(ingested_at DESC, id)`).

**Cost export is outside these list rules.** `GET /ops/cost-export/v1` is a
resumable feed consumed by the remember.dev billing pipeline. It keeps its own
contract from
[request_path_metering_and_cost_export_design.md](plan/designs/request_path_metering_and_cost_export_design.md):
limits 1–500 (default 100), an issued zero-key replay `cursor` on the first
page and echoed request `cursor` thereafter, `next_cursor` carrying a fresh
horizon even on an empty batch, and the existing cursor encoding without a
listing-scope hash so
already-stored engine cursors stay valid across deploys. D154 does not rename
or reshape that feed.

**Pinned read instant.** Where the source can honour an as-of read cheaply,
the cursor also pins that instant and later pages reuse it: document search
browse, section history, document references, graph neighborhood clocks, and
lookup browse. Lookup browse uses **one** as-of belief/ingest predicate on
every page (page one acquires the existing commit-visible belief watermark
before opening its snapshot and is continuation with no
position; there is no first-page-only `invalidated_at IS NULL` branch). Where
it cannot — `GET /documents` always reads the current newest live version and
serving flag — the cursor carries no instant. The guarantee there is keyset
stability only: unchanged rows are never repeated or skipped; a row whose
filtered attribute (e.g. status) changes between pages may enter or leave the
listing.

**B. Ranked results** (any `query` / `property_query` / `name`). Request `k`
(top-k), no cursor; a request with both a query and a cursor is a validation
error. The response always discloses the cap: Envelope routes set
`truncation.truncated` (fetch k+1) whenever more than k matched, including
search/claims, search/chunks and observations with `property_query`;
`DocumentSearchPage` in ranked mode gains `truncated: bool` and `next_cursor`
stays null.

**C. SQL** keeps `max_rows` plus `truncated` / `truncation_reason` as a safety
cap; `max_rows > 1000` → 422 instead of a silent clamp; delete
`exact_total` / `exact_total_known`. Larger scans use the statement's own
`WHERE … LIMIT` (documented under guides/sql).

**D. Envelope paging.** Envelope gains top-level `next_cursor` (graph
neighborhood and browse-mode lookups). `Truncation` keeps disclosure fields
only (drop `continuation`). Drop `Contradiction.continuation` and the dead
continuation merge in `combine_evidence`. Graph neighborhood: request
`continuation` → `cursor`; the cursor pins `valid_at` / `believed_at` and the last
`(hops, relation_ids, node_ids)` ordering tuple, so deleting a returned edge
does not shift surviving paths past the next page. Default
`limit` 100. For hops>1 the internal 500-row fetch ceiling stays as a
computational bound: page within those bounded rows, then disclose the ceiling
via `truncation.reason` and leave `next_cursor` null. The
[review analysis](plan/analysis/pagination_review_20261113.md) explains why
these corrections reuse the existing guards and bounded reads.

**Names kept.** `limit`, request `cursor`, `k` / `candidate_k` for ranked,
`truncation` / `truncated`, `max_rows`. Browse routes that used `k` rename to
`limit`. Response page field `cursor` → `next_cursor` everywhere. Request
`continuation` → `cursor`.

**Propagate.** Same names on the Python SDK, TypeScript client (regenerated
from OpenAPI), CLI (`--limit` / `--cursor`, print `next_cursor`), MCP tool
schemas and handlers, `openapi.json`, and the docs site. Canonical docs:
`reference/http-api` "Pagination and truncation", linked from each affected
page; regenerate `llms.txt` / `llms-full.txt`.

**Tradeoffs.** Lookups without a property query change order from
evidence-strength ranking to ingest-time keyset so paging is stable and
exhaustive. Ranked lookups keep `k` and must always say when the cap applied.
Graph deep neighborhoods may stop before a full page with an explicit reason
rather than offering an unbounded fetch.

**Amends:** listing and truncation naming on the HTTP / SDK / CLI / MCP
surfaces; Envelope / Truncation / Contradiction wire shapes; SQL request
validation for `max_rows`. Does **not** amend the cost-export feed contract
(D91 / `request_path_metering_and_cost_export_design.md`).

---

## D155. The corpus filesystem is a mutable tree of document folders

> [D161](#d161-release-corpus-read-transactions-before-object-io-and-retry-contended-migrations)
> puts corpus SQL on the existing publication session and closes the reconcile
> selection transaction before copying. The session guard and object mutation
> sequence still apply.

> **Amended by [D159](#d159-archive-and-forget-replace-delete-forget-hides-at-once-and-sweeps-until-clean) (2026-11-24).** Per-document suffix erasure is forget's corpus step, repeated
> by each sweep. The D74 barrier around it, the restore replay and the stop-and-remount rule are
> removed; mount sessions get a best-effort invalidation and clear on their cache expiry.

**Status:** accepted design (owner direction and reviewer dispositions 2026-11-13);
implementation is separate. **Date:** 2026-11-13. D154 is reserved for pagination PR #589.

**Scaling amendment (Claude, design owner, 2026-11-13):** the original ordinary
publication suffix scan and no-stored-path clause are superseded by the recorded
folder set below. Full scans remain for reconcile and forget/restore; the accepted
digest-verifying repair of late in-flight requests is unchanged.

**Context.** The customer mount must be a browsable corpus, with one real folder
per document holding its original and every reader-useful derivative. Snapshot
stubs and separate raw/artifact mounts cannot provide that interface. Originals
remain authoritative in raw; the extra corpus copy is an accepted storage cost.
There are no users requiring migration, aliases or a transition layout.

**Decision.**

- **Publish copies, not stubs.** One folder contains `original<suffix>`, exact
  `document.md`, the active `pageindex.json`, optional `source_map.json`, every
  reader-classified media/transcript asset, and generated `document.json` and
  `_index.md`. The generated `reader.html` uses the corpus paths of served
  documents for resolvable links within a synced git repository and keeps other
  local link labels as text. The exact Markdown continues to support source
  offsets. See [E0 §6.1](plan/designs/e0_files_design.md#61-folder-contents-reader-files-with-an-explicit-boundary)
  and the [link analysis](plan/analysis/corpus_document_folders.md#links-in-the-reader-view-2026-11-27).
  Exclude blocks, full conversion/meta manifests, provider-response
  JSON, checkpoints, references NDJSON, work/extraction state and old readings.
  Export by inventory/kind allowlist, never by copying an artifact prefix.
- **Type first, topic optional.** Fixed types: `email`, `chat`, `image`, `audio`,
  `video`, `pdf`, `spreadsheet`, `presentation`, `document`, `data`, `other`.
  Match stored source kind/byte-decided MIME/family/route in the design's order;
  `other` is the fallback. Root placement may deliberately return `null`, otherwise
  only a bounded topic beneath the type. No corpus-organizing model call.
  `<title-slug>--<suffix>` uses `sha256(doc_id.bytes).hexdigest()[:24]`: 96 bits,
  with collision probability below 6.4 × 10^-14 at 100 million lineages. No suffix
  reservation or collision-extension protocol; erasure can recompute it from the
  UUID alone, including after metadata scrub or independent restore.
- **One completed reading.** Original and derivatives use the served completed
  version/representation and active structure. A newer upload stays accessible
  through raw APIs but leaves the previous folder intact until completion. No
  processed version means no folder. D117 storage/parking is retained; its
  latest-stored-original P3 view is replaced.
- **Idempotent publication through existing work.** `publish_corpus(doc_id)` reads
  current DB authority for the desired folder/files. Nullable
  `documents.corpus_paths text[]` records the small set of possibly written folders;
  commit the union with the desired path before any object write. List only these
  prefixes, write desired files first, delete the other recorded folders, then
  regenerate affected ancestor `_index.md` and root `llms.txt` **from the DB**.
  Never patch old index contents. One deployment advisory lock serializes these
  operations. Before every write/delete (including multipart requests), verify
  ownership on that same session and the live claim; use bounded connect/read
  timeouts without automatic write retries. Session loss can still let one issued
  request land after a newer publisher: transient stale bytes are accepted and
  repaired by digest-verifying reconcile, without coordination machinery. Keep
  old paths recorded through ancestor-index repair, including after their last
  object is gone, then reduce the set to `[desired]` (or null after removal). A
  crash therefore leaves every possibly written path and affected ancestor known.
  Each committed trigger has a fresh event target in existing `processing_state`,
  carrying only `doc_id`; retries reuse the same row. No request table, lineage revision counter, pending-path
  journal, publication-receipt table or persistent directory-membership cache.
  Self-host classes and managed pushed `run_task` use the same engine handler,
  leases, retries and announcements.
- **One nullable success marker.** `documents.corpus_published_revision` stores
  the deterministic digest of DB-selected export inputs, desired path and builder
  policy only after files, cleanup and index regeneration succeed and inputs still
  match. Clear it on relevant changes and before writes. MCP `p3_path` computes
  the current relative path only behind a matching marker for the served selected
  version; otherwise null. Readiness `p3` uses that same per-document guard, never
  a global recent-build timestamp. It means the current inputs were published
  once, not that a late request from a dead publisher cannot change the bytes.
  There is no whole-tree snapshot guarantee.
- **Repair and navigation stay simple.** Full reconcile uses one full-store
  listing with the same selectors/renderer, removes orphans, repairs `corpus_paths`
  and regenerates all indexes. Ordinary publication renders/HEAD-checks only the
  old/new ancestor chain and its radix pages plus root `llms.txt`, from current DB
  membership. Reserved `~/` page subtrees make obsolete pages listable without
  visiting unrelated document folders. A fresh tree initializes the fixed type
  indexes once. Every corpus object carries
  its expected SHA-256 in metadata; verify mode compares it with the desired digest
  and rewrites mismatches/missing metadata even behind a matching marker. Periodic
  verification repairs the bounded, rare DB-session-loss/in-flight-request race.
  Deterministic bounded member
  tables, root `llms.txt` and navigation radix pages remain; page splits/merges
  never move document folders or recopy survivors. No Tier-1 `documents/`,
  facets, entities, K links or `_paths/` id index. Store `doc_id` and exact-version
  handles; resolve via MCP `p3_path` or compute the suffix and use
  `find <root> -type d -name '*--<suffix>'`. P3 is sources-only under D143; K stays standalone.
- **S3 and one customer mount.** Reuse the S3 adapter for mountable.io (bucket =
  filesystem id), AWS S3, GCS XML API/HMAC and MinIO. Keep E0 writes immutable;
  add only streamed replacement, paged listing and idempotent deletion for P3.
  Repair/forget lists and aborts abandoned uploads where supported. An upload-listing
  `NotImplemented`/501 delegates unfinished-part cleanup to the qualified provider
  and reports `provider_managed` coverage plus a warning; published-object absence
  is still verified. This does not attest immediate erasure of unfinished parts.
  [Provider source audit](plan/analysis/corpus_document_folders.md#mountable-upload-listing-compatibility-pr-603).
  All corpus copies are hot and customers mount read-only. `remember mount DIR`
  obtains a one-time remember.dev ticket and invokes
  `mountable mount --ticket-stdin --json DIR`, ticket only on stdin; `remember
  unmount DIR` delegates unmount. Session provisioning belongs to the cloud repo.
  Self-host may use any read-only S3 FUSE mount.
- **Forget erases one document.** Keep D74 portable intent, barrier, external-write
  drain, verification and restore replay. Page through keys for the document's
  suffix, erase every matching folder/upload and controlled serving/cache copy,
  then regenerate/prune indexes from scrubbed DB authority, including index-only
  remnants, and clear `corpus_paths`. An empty set never skips the full scan. Never wipe the corpus or recopy surviving originals/media. The existing
  `doc_id` suffices in immutable intent; no historic friendly paths are needed.
  Re-honor even completed manifests on independent restores; object-version purge
  requirements are stated in [E0 §6.7](plan/designs/e0_files_design.md#67-hard-forget-and-restore-erase-the-document-regenerate-indexes).

**Rationale and alternatives.** A copied original makes each folder self-contained;
a single completed reading avoids pairing v2 bytes with v1 text. Recomputing from
authority plus a small committed folder set replaces revision/journal/receipt
coordination. Per-document suffix scans would make N ingests quadratic in listed
objects; recorded paths bound ordinary object IO to that document and its ancestors.
The 96-bit suffix makes accidental collision negligible without reservation state;
its unkeyed derivation survives restore without a secret. Rare repair/forget scans
recover unrecorded copies, while per-document erasure leaves other bytes in place.
MCP and suffix search meet addressing needs without a second id index. Shared
indexes always regenerate from DB authority, so neither event ordering nor old
index contents determine truth. S3 interoperability uses the existing adapter.

**Reuse boundary.** No converter, blockizer, chunker, extraction, Claimify,
embedding-policy/model or text-origin generation changes. Nullable topic changes
only placement output/schema generation and reuses stored summaries. Publication
markers, suffixes and reader metadata never enter paid-work identities (Rule 4/D56).

**Amends/supersedes.** P3 lifecycle/layout and path guarantees in D7/D39/D40/D55;
customer mounts/original-copy rules in D37/D51/D61/D65/D116; D117 browse version
selection; D74 purge targets; D94 snapshot registry; D96 entity folders; D49 K
status mirroring, D79 placement completion, D132 corpus classes and D143 P3
served-set snapshots; D78/D85/D124 benchmark attestation follows publication
markers and folder inventories without reinterpreting old protocol evidence.
Their other authority, reuse, retrieval, media and privacy contracts remain as
identified inside those entries. D147's context/work/portable-store seams are reused.

**Authority:** [E0 §§5–7](plan/designs/e0_files_design.md#5-mounting--the-corpus-is-the-customer-filesystem).
**Analysis:** [choices and provider evidence](plan/analysis/corpus_document_folders.md).
**Delivery:** [ordered slices and tests](plan/plans/corpus_document_folders.md).

---

## D156. Caller tags on documents; filter every grain through their documents

> **Superseded in part by [D174](#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication) (2026-12-08).**
> Item 3 below states that tags "never reach processing" and cannot change
> entity resolution or fact adjudication. Under D174, T4 entity recognition,
> D166 periodic identity convergence (on cache misses) and D118/D121/D126 fact
> adjudication read each source lineage's current tag names (sorted
> case-insensitively, capped at 16 within the stage's aggregate provenance
> budget) as untrusted provenance context when those stages run. The D56 reuse
> half of item 3 remains binding: tags never enter E0/E1/E2 reuse keys,
> headers, embeddings or D166's `decision_state_hash`, and tag writes still
> create no version, enqueue zero background jobs, and never re-run completed
> recognitions, cached D166 pair verdicts or applied facts (both `prepare()`
> and `apply()` hash the budgeted provenance projection; a tag write visible
> before that read in an unapplied in-flight fact attempt that changes the
> final budgeted provenance projection triggers a hash-driven retry, capped at
> 3 per head per delivery across publish losses and `apply()` mismatches before
> deferring via `defer_fact_stream`; D156 design §3.4). Everything else in
> this entry (registry, lineage assignments, filters, contradiction disclosure,
> honest empties) stands.

**Status:** accepted design (owner direction and GPT 6.1 sol review
dispositions 2026-11-13); implementation is separate. **Date:** 2026-11-13.

**Context.** One deployment often holds several bodies of work, such as the
decision logs, designs and ticket outcomes of several products, kept together
so the memory can connect them. Agents still need narrower reads ("only this
product", "only decisions", "everything except the smoke tests"). D134
metadata says what a source declares about itself, not how the caller
organizes it; `source_ref` is identity and cannot double as a label; and the
context operations agents use most accept no document filter at all.

**Decision.**
1. **A tag registry.** Each tag is created before use (`create_tag(name,
   description)`), with a name unique case-insensitively (a `key:value`
   convention is documented, never parsed) and a description written for
   agents. `list_tags` makes the vocabulary discoverable; renames and
   deletes happen in one place. There are no tag groups.
2. **Assignments on the lineage only.** Registered tags are assigned to a
   document lineage, stored once in `document_tags`, and not versioned. Every version, including
   versions selected by a D140 time scope, carries the lineage's current
   tags. `ingest` adds tags and never removes them (one lineage can be
   reached by several callers); `update_document_tags` adds, removes or
   replaces them atomically. Tags never decide whether an ingest creates a
   version. Any unregistered tag in a write or filter fails with
   `unknown_tag`.
3. **Tags never reach processing.** They enter no reuse key, header,
   embedding input or extraction window; a tag write causes no model call and
   no version (D56).
4. **One filter, every grain.** D134's `documents` filter gains
   `tags: {all, any, none}` and is accepted by `search_documents`, `search`,
   `claims_and_sources_context`, `facts_context` and `combined_context`.
   Chunks inherit through their document, claims through their live
   occurrences, facts through at least one live supporting claim; with a
   D140 time scope, filter and scope hold on the same occurrence. Eligibility
   precedes ranking (D142/D153). `resolve_entity` stays unfiltered: the
   entity space is shared.
5. **Filtered facts disclose disagreement.** Supporting evidence comes from
   matching documents only; contradicting evidence and contradiction
   co-members come from every document, marked in or out of the filter, with
   exact two-sided totals. A filter selects facts; it never re-adjudicates
   them. This applies to every `documents` filter and replaces D134 item 3's
   evidence limit for facts.
6. **Honest empties.** A completed empty filtered read's `known_empty`
   explanation says whether no live document matched the filter or the
   matching documents say nothing about the question. Incomplete reads keep
   their `boundary`; ordinary responses carry no extra filter block.

**Alternatives and consequences.** Free-text tags created by use, creation on
first use, tag groups, copying tags onto claims, chunks or facts, tags on
versions or entities, structured key/value tags, prefix matching, rename
aliases, per-filter re-adjudication, a `source_ref` prefix filter and bulk
retag were rejected (analysis §4–§7, §12). Automatic tagging is kept as the
unchosen [classification rules proposal](plan/proposals/tag_classification_rules.md). Operation versions advance
(`claims_and_sources_context@5`, `facts_context@5`, `combined_context@6`), MCP
tools `ingest`, `search_documents` and the three context tools raise their
`tool_version`, `list_tags`, `create_tag`, `update_tag`, `delete_tag` and
`update_document_tags` join the catalogue, and `memory_v1.tags_current` and
`memory_v1.document_tags_live` join the view catalog. Hard forget deletes a
lineage's assignments and leaves the registry; normal deletion keeps
assignments for audit. Tags organize one memory; bodies
of work that must never share entities or facts still use separate
deployments.

**Design:** [document tags](plan/designs/document_tags_design.md).
**Analysis:** [document tags](plan/analysis/document_tags_analysis.md).
**Delivery:** [document tags plan](plan/plans/document_tags.md).
**Refines:** D134 (filters and fact evidence). **Amends:** the open query
space §3.1/§3.2 contract and the D136 MCP catalogue. **Retains:** D54, D56,
D80, D135, D140, D142, D153 and D74.


## D157. PostgreSQL 18 is the reference server

**Decision (2026-11-14, owner).** PostgreSQL 18 is the only reference and
self-host server major. Pin an official Debian trixie 18.x image by immutable
multi-platform digest, selecting the newest minor and image at least two
weeks old. The initial pin is 18.6 from 2026-10-28: 18.7 was released only
2026-11-12 and does not meet that age floor. Keep the existing pinned
pgvector 0.8.6, pg_partman 5.5.0 and pg_textsearch 1.5.1 sources/packages,
and the bundled pg_trgm, pgcrypto, btree_gist, unaccent, fuzzystrmatch and
plpgsql extensions. Remove the RC-only forced `<limits.h>` include.

**Why.** D98 adopted PostgreSQL 19 only for SQL/PGQ. Beta 4 reverted it,
and the owner's 2026-11-06 RC 1 amendment replaced graph patterns with plain
joins. No remaining capability requires 19. A prerelease server and compiler
workaround therefore add operational risk without a feature benefit.

**Consequences.** Image builds, Compose, CI, release foundation tags
(`remember-stack-postgres:18-<engine-version>`), query-space manifests,
graph readiness and native storage-capture guards use 18. Migrations must
run from empty on 18; no Beta 3 cleanup or dual-major path remains. Recreate
and replay development storage. Physical PG19 storage is not PG18-compatible;
any managed data transfer needs a separately qualified operator plan.
Both architectures retain upstream extension regression and engine gates.
No paid-work reuse identity or generation changes; moving servers does not
require re-embedding or re-extraction.

**Amends.** D98 and its RC 1 amendment, D40's projection rebuild substrate,
and the server/version clauses of D61, D94, D108, D109 and D142. Their
non-version contracts remain binding. Historical measurements stay dated
and do not become PostgreSQL 18 qualification evidence.

**Analysis.** [PostgreSQL 18 reference server](plan/analysis/postgres18_reference_server.md).
**Current designs.** [Graph](plan/designs/p2_graph_design.md#9-postgresql-18-and-extension-posture),
[P1 search](plan/designs/postgres_p1_search_projection_design.md#6-extensions-and-supported-postgresql).

**Rejected.** Remaining on 19 for a removed feature, supporting two server
majors, adding compatibility shims, or opening a PG19 data directory on 18.

## D158. Engine failures are raised or logged at ERROR with a stable code; delivery is the operator's

**Decision (2026-11-23, owner requirements; proposed until review).** The
engine's only obligation is a contract: an unexpected failure is raised to
the host, or, when the engine turns it into an outcome, logged once at ERROR
through standard Python `logging` on a `rememberstack.*` logger, with a
stable `error_code` in `extra`. It is never
hidden behind `pass`, a counter or a bare return value. Expected outcomes
(retries, disclosed boundaries, parks) log at WARNING with a code.

The engine owns **no delivery**: no tracker sinks, queues, exit drains or
detail switch. Operators attach Sentry (its logging integration; the
existing `REMEMBERSTACK_SENTRY_DSN` adapter stays unchanged), PostHog (a
short handler calling its SDK) or OpenTelemetry (its logging handler or
zero-code agent). The engine docs show each in a few lines.

**D165 amendment (2026-12-01).** The Sentry adapter clause above predates
metadata-only worker events. The built-in `REMEMBERSTACK_SENTRY_DSN` adapter
now reports those failures from `worker.run` telemetry with the original
exception class and available safe outage fields as tags. This covers typed
storage outages and corpus publication, corpus reconciliation and forget
failures. The raise-or-log contract and operator control of delivery apply
to these failures. [D165](#d165-classify-transient-object-store-failures-as-objectstoreunavailableerror)

One CI rule checks that every `except` catching a failure class raises,
logs at ERROR with a code, or carries an explicit `# error-contract:`
comment.

**Why.** Python logging is the one interface every error tool reads. Seven
review rounds of an engine-owned delivery design kept finding drain,
exporter, scope and exit-ordering defects in code the engine doesn't need
to own. Nightly storage capture failed silently for days because a
per-scope result was `None`. The audit found more sites that hide failures,
and 18 ERROR logs without a code.

**Consequences.**

- The audit (analysis §5) is the implementation backlog.
- The boundaries log with codes: workers, MCP, the sandbox, the live
  graph, metering and storage capture.
- Unhandled exceptions propagate to the host.
- The sandbox logs every failure that becomes a query result, once, on
  its original cause and without exception text, unless the cause is a
  budget timeout after the deadline.
- Codes become part of the public surface; renaming one is a changelog
  entry.

**Analysis.** [Error reporting contract](plan/analysis/error_reporting_contract_analysis.md).
**Design.** [Error reporting contract](plan/designs/error_reporting_contract_design.md).

**Rejected.** Engine-owned delivery (report builder, sinks, drains,
detail switch); vendor SDKs per tracker; extending `TelemetryPort` to
every failure; a central code registry.


## D159. Archive and forget replace delete; forget hides at once and sweeps until clean

**Decision (2026-11-24, owner).** A caller has exactly two ways to remove a document's
contribution, on the API, SDK, CLI and MCP; the public delete is removed outright (pre-launch,
no deprecation).

- **Archive** — "this no longer holds". The existing lineage cascade ends the document's
  testimony and closes, as a recorded belief change, the facts only it supported; the document
  stays readable as history (`include_archived=true`). `unarchive` is the exact undo: it makes
  the ended testimony current again and reopens the facts that archive closed. Identical bytes
  re-sent leave an archived document archived; a changed version brings it back as ordinary
  ingest. A connector that sees a source deletion archives.
- **Forget** — "this should not be here". One transaction hides the document (the tombstone
  every engine read already filters, so its passages and claims vanish at once) and records the
  forget. A background job uses the document's IDs and hashes to find and remove copies
  from PostgreSQL, object storage, the corpus filesystem and the knowledge plane. It waits
  a quiet period and sweeps again until it finds nothing. Authored pages and sidecars that
  still cite the document wait for their owner's edit.

Forget adds no lock, barrier, admission gate or startup step beyond the lineage row lock ingest
already takes; nothing else waits for it. *(Amended by [D180](#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment): the hiding transaction also
updates the stored values that depend on the document, taking the row locks those updates
need, so hiding stays immediate for counts too; the sweep is unchanged.)* Its record is one content-free PostgreSQL row, which
also guards re-ingest: forgotten content is refused with `document_forgotten` unless that one
request sets `allow_forgotten=true` (the content returns under a fresh document ID). After restoring stores from a backup the operator can run
`remember ops forget-reapply`, an ordinary command that re-runs the sweep for every forget
record.

**Why.** D135's delete was neither archive nor erasure. D74's erasure was disproportionate: a
deployment-wide outage per forget, a refusal while authored pages cite the document, a replay of
every forget on every start, a separate store whose loss stops the deployment, and a permanent
ingest guard. A first replacement fenced one document with per-writer locks; review showed each
lock could miss a writer or be held too long. Hiding first keeps the document out of reads.
Repeating the sweep removes late writes it can locate from the document's IDs and hashes,
provided writers stop within the quiet period.

**Consequences.** Compiled K pages become a replaceable snapshot with no Git history (a
one-time migration strips their legacy history), so forget rewrites history only for authored
pages. Forget records are immutable; a flagged re-add records the guard entries it releases and
gets a fresh document ID. The D141 TypeScript parity inventory still lists `delete_document`
until the code PR regenerates it; this decision is authoritative meanwhile.

**Stated limits.** PostgreSQL erasure is logical. K erasure follows citations. Client caches
(FUSE tools, remember.dev clients) clear on their own expiry. A worker that keeps writing longer
than the quiet period without its lease is outside the guarantee. An ingest that wrote its
original and failed before its commit, and is never retried, can leave the original under an
unregistered prefix; a refused ingest leaves none, because its object gets a D165 discard item
that the sweeps purge.
[Full erasure limits](plan/designs/archive_and_forget_design.md#39-stated-limits).

**Supersedes.** D135 (public delete removed; its cascade, episode identity and late-work
retirement survive as archive's cascade). D74 (manifest port and store, global barrier and
drain, readiness replay, authored-page refusal, permanent guard; its S55 contract and erasure
scope survive). D75's manifest-root transfer. D147's `forget_manifest_bucket_name`. D152's
managed storage-capture binding (three role filesystems remain: raw, artifacts, corpus; the cloud
capture adapter changes with it). D155's forget
barrier, restore replay and stop-and-remount clauses.

**Design.** [Archive and forget](plan/designs/archive_and_forget_design.md).
**Analysis.** [Archive and forget](plan/analysis/archive_and_forget.md).


## D160. Keep the previous release working through migrations

> **[D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) exception (2026-12-11).** Release 0.23.0 drops `deployment_id`
> from the data tables by a direct switch, like D167: the previous release
> does not work against the migrated schema, and its failed work is retried by
> the new release. The exception is scoped to D182 and justified by a
> pre-launch engine with no production customer.

> **D167 exception (2026-12-03, simplified 2026-12-07).** D167 reaches an existing
> deployment by a direct switch instead of a rolling upgrade: the previous release
> stops, then the migration and setup run, with no drain or replay first and no
> rollback afterwards
> ([identity design §3.1.2](plan/designs/entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167),
> "Cutover rule"). The exception is scoped to D167 and justified by a pre-launch
> engine with no production deployment to protect.
>
> [D162's worker cutover](plan/designs/split_oversized_chunks_design.md#4-rollout)
> is a deliberate exception for CONVERT, STRUCTURE, CHUNK, Selection
> (`EXTRACT_CLAIMS`), Claimify (`GROUND_CLAIMS`) and `setup` or standalone
> `SectionIndexBackfill` runners. The `span_kind` migration is additive.
> Before the first hosted split writes, also retire previous-release EMBED_CHUNK
> workers and readers serving section history or resolved document references.

**Decision (2026-11-26, binding on merge).** A release's migrations must
preserve the reads and writes of the previous release while it runs. Add
first. Remove or rename an object in a later release once the running code
has stopped depending on it. Apply migrations per database before replacing
the processes.

**Why.** D159 dropped objects that its predecessor still used. Keeping
the old schema contract through the handoff removes that failure mode.
A DROP/RENAME lint would flag compatible cleanup and miss other breaks.
Review the rule in the migration PR.

**Consequences.** Cleanup may have to wait for an intervening release to
serve. A deliberately incompatible change is a maintenance release. D159
remains the historical change.

[Design §6.1](plan/designs/packaging_distribution_design.md#61-migration-compatibility) ·
[Analysis](plan/analysis/expand_contract_migrations.md).

## D161. Release corpus read transactions before object IO and retry contended migrations

**Decision (2026-11-27).** Corpus publication uses one PostgreSQL session for
its existing advisory lock and for its catalog reads and writes. Reconcile
reads the ordered IDs of served documents before copying. Each copy re-reads
that document's current authority, and the final marker still checks the
published revision. The lock serializes publishers, and SQL transactions end
before object operations.

Online migrations set a short lock wait for the migration session, including
autocommit statements. On SQLSTATE `55P03`, the runner closes the attempt and
retries with bounded backoff from the database's committed Alembic revision.
D160's compatibility rule and D153's concurrent-index recovery still apply.

**Why.** A corpus reader holding a transaction during object I/O keeps table
read locks while DDL and later queries queue. A short DDL lock wait gives that
queue a chance to clear. The fact-label and Plane K reservations retain their
session lifetimes. A check after an embedding cannot prevent a duplicate call,
and the corpus marker cannot undo an object mutation. An expiring reservation
would change takeover behavior when a worker stops renewing mid-request.

**Reuse boundary.** Provider inputs, models, outputs, label and vector
generations, retrieval and rendering use their existing code and identities.

[Analysis](plan/analysis/ingestion_migration_contention_20261127.md) ·
[Corpus publication §6.5](plan/designs/e0_files_design.md#65-incremental-work-publication-order-and-reader-observations) ·
[Migration compatibility §6.1](plan/designs/packaging_distribution_design.md#61-migration-compatibility).

## D162. Split oversized chunks before embedding

**Status:** accepted; implemented. **Date:** 2026-11-27.

Use a 16,384-token per-input constant for hosted OpenRouter Qwen3-Embedding-8B on
`nebius/bf16` with fallbacks off and ZDR. Split oversized D80 inputs losslessly and keep
saved grids and work keys. Typed terminal failures apply to that binding. An immutable
split row excludes its entire version from both sides of E1/E2 reuse and D140 date
inheritance. Require offline equality for requests, full E1 rows and persisted extraction
outputs on frozen LoCoMo Full-v45 and BEAM.

**Follow-up.** Error-only hosted replies such as a timeout with a request ID use the
worker's retry budget after capacity and explicit input checks. A valid inner HTTP
error code informs diagnostics and existing outage backoff. A wrapped credit
reservation throttle uses the bounded adapter retry and honors `Retry-After`.
Blockizer `07c` uses the parser's LF, CRLF and CR boundaries to recover exact source
spans. CONVERT retries replay committed readings with their recorded grids.
`07c` shares the `07b` seed for text origin. `07` has its own seed and remains
eligible for saved-grid replay. Compare legacy target and consumed same-section
neighbour blocks on both sides of any date transfer against a corrected parse
of each representation's saved Markdown. An inexact legacy receiver takes its
own date. An exact legacy donor's date requires a row of the same identity
whose `text_origin_at` equals its own version date. A corrected row establishes
the date from its saved metadata. A legacy row must also pass the window check.
A retained row can establish the date even when its version is ineligible to
donate. Corrected donors win date ties.
Validate artifacts outside the lineage lock and recheck eligibility under it.
If the leading legacy match still needs validation, release the lock for one
more validation pass. If the final check still needs validation, retry CHUNK
under the existing attempt limit before saving a grid. Replay uses saved dates.
Reuse follows the per-stage keys and the split-version gate.

**Worker cutover.** For every `07c` cutover, pause ingestion and drain
in-flight work and handoffs. Stop work claims by retiring previous-release
CONVERT, STRUCTURE, CHUNK, Selection (`EXTRACT_CLAIMS`) and Claimify
(`GROUND_CLAIMS`) workers. Retire any previous-release `setup` or standalone
`SectionIndexBackfill` runners before this release's workers start. STRUCTURE,
CHUNK, Selection, Claimify and `SectionIndexBackfill` rebuild unrecognized
`07c` sidecars with legacy offsets, which can corrupt spans and omit source
passages even on unsplit grids. CONVERT needs the new replay lookup to find
committed `07c` readings on retry.

When first enabling hosted chunk splitting, also drain and retire previous-release
EMBED_CHUNK workers and retire previous-release readers serving section history
or resolved document references. Their PostgreSQL entry-chunk lookups need to
handle split rows before the first split writes.

If an old worker or backfill runner is found with `07c` work queued, retire it
and resume untouched work on the new release. If an old process may have handled
the `07c` work, restore the pre-cutover database and object store and repeat the
cutover. The same restore is required to roll back to the previous release after
any `07c` writes. For Compose rollback, use the previous release's Compose
file and images to restore and restart. Follow the
[rollout procedure](plan/designs/split_oversized_chunks_design.md#4-rollout).

[Design](plan/designs/split_oversized_chunks_design.md) ·
[Analysis](plan/analysis/split_oversized_chunks_analysis.md) ·
[Offline qualification and remaining replay evidence](benchmarks/d162.md).

## D163. Drive fact eligibility from its own evidence

> **Partly amended by [D180](#d180-reads-do-work-proportional-to-the-page-not-to-the-deployment) (2026-12-11).** Resolving each stored endpoint
> through a per-row recursive walk of the merge redirects is a growth defect
> under D180; a stored survivor mapping maintained under D180's contract
> replaces the walk. Evidence-first eligibility, the endpoint semantics and
> keying every lookup by deployment and entity ID stay binding.
> [D181](#d181-entity-survivors-are-stored-at-write-time) is that
> mapping: `v_memory_entity_survivor` reads stored survivors, and the reverse
> member walks of scoped retrieval read the same view.

**Status:** accepted; implemented. **Date:** 2026-11-27.
**Amends:** D153's physical fact path.

Bind each candidate's raw evidence before source qualification and the D140
occurrence and readable-version checks. Use the same gate in P1 nomination
and final confirmation. Resolve a relation's survivors from its two stored
endpoints, keying every redirect by deployment and entity ID.

The hosted planner checked evidence last and made about 1.99 million
probes. Starting from the candidate's evidence removed the unrelated-chunk
multiplier and produced the same eligible IDs in the paired prototype.

Compare eligible rows with multiplicity, scoped ranking values and complete
final confirmation rows against the archive-aware `p9_55_0076` gate on
retained LoCoMo and hosted-shaped stores. Qualify latency on hosted-size
hardware. Commit compatible view replacements separately under D161 and
qualify the shipped three-second lock wait with previous-release readers.
Publish the new manifest atomically with the saved-query registry transition
after previous-release readers drain. A downgrade after publication drains
D163 readers before restoring the previous schema and republishing its hash.
D142 ranking and D56 ingestion identities continue to use their existing
inputs.

[Fact path](plan/designs/shared_retrieval_eligibility_design.md#43-facts-one-source-qualified-projection-one-endpoint-rule) ·
[Qualification](plan/designs/shared_retrieval_eligibility_design.md#91-d163-fact-path-qualification) ·
[Hosted evidence](plan/analysis/evidence_driven_fact_eligibility_20261127.md)

## D164. Batch converging profile refresh and index neighborhood gather

> **Partially superseded by [D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30).** Neighborhood convergence leaves the
> refresh path and every stage; batched neighborhood attestation, its decision
> transactions and `{deployment}:cluster` locks are removed, and the single-task
> convergence ceiling with its ledger-continuation proposal no longer applies (proposal
> withdrawn). Still binding: batched profile refresh, the indexed gather SQL (now used to
> nominate D166 candidate pairs) and the `*_v2` salience indexes.

> **Lock-strength correction (2026-12-01).** The refresher's ordered `entities` row
> lock is `FOR NO KEY UPDATE`, not `FOR UPDATE`, and so is the D166 merge
> re-read. Both rewrite only non-key columns. `FOR UPDATE` conflicted with the
> `FOR KEY SHARE` that every foreign-key insert referencing `entities` takes,
> so a writer inserting such rows for several entities in arbitrary order (the
> normalize stage's fact-application and context-binding inserts) could
> deadlock with a refresh. The weaker mode still serializes all `entities`
> row writers. No migration, generation or reuse key changes. See the
> [lock table](plan/designs/bounded_profile_convergence_design.md).

**Status:** accepted; implemented. **Date:** 2026-11-28.
**Refines:** D99's profile-refresh and neighborhood-convergence execution.

Run `EntityProfileRefresher.refresh_many` per optimistic attempt by first executing batched
64-entity prepare transactions across all pending targets (using batched closures, pre-sorted
`text[]` `{dep}:obs:{member}` advisory locks under the chunk-wide 15 s `statement_timeout`,
waiting `entities ORDER BY entity_id FOR NO KEY UPDATE` (corrected from `FOR UPDATE`, see the note above), `_load_salient_facts_many`, and batched
fail-closed clears; continuing remaining chunks on a lock timeout before raising) so every
stale target is fail-closed cleared before the first provider call. Then embed, revalidate,
and commit per dense 64-text batch with byte-identical `EmbeddingRequest.texts` batches and
`call_key`s (skipping rows already current at commit with `updated=False` and verifying the
batched `UPDATE ... RETURNING entity_id` ID set matches expected writes, raising on mismatch)
so completed batches commit durably and retries skip already-current profiles.

Rewrite `_GATHER_NEIGHBORHOOD` to `UNION` two GIN-indexable branches (`normalized_lemma % lemma
AND similarity(...) >= 0.3` with transaction-local `set_config('pg_trgm.similarity_threshold',
'0.3', true)`, plus `daitch_mokotoff(...) && daitch_mokotoff(...)`) over existing `aliases`
indexes. On plain tables `observations` and `relations` (`pg_class.relkind = 'r'`), build three
matching partial salience indexes (`*_v2`, `WHERE invalidated_at IS NULL AND evidence_count > 0`)
online via plain `CREATE INDEX CONCURRENTLY` inside `autocommit_block()` (refusing `--sql` mode,
resumable with definition verification, invalid own-named rebuild, and collision refusal under
D161's `lock_timeout` and bounded `55P03` retry), then drop the three reader-less `p9_16_0037`
legacy indexes in the same migration with `DROP INDEX CONCURRENTLY IF EXISTS` after `*_v2`
validation (D160; zero `ACCESS EXCLUSIVE` locks). Batch neighborhood attestation over up to 64
slots / 256 entities per transaction in exact `_SELECT_ENTITY_LEMMAS` SQL collation order
(re-normalising each row and returning one `NeighborhoodReport` per input slot), using pre-sorted
`text[]` `:obs:` locks, waiting `ORDER BY entity_id FOR NO KEY UPDATE` (corrected from `FOR UPDATE`, see the note above) on surviving entities in both
modes (deferring only on failed `:obs:` try-locks in proposal-only mode), one
`_load_salient_facts_many` call over deduplicated surviving entities, and immediate commit + base
refresh on any `auto_merge_enabled=True` mutation.

Callers, worker stages, payloads, readiness checks, component versions, D56 reuse keys, and
published LoCoMo/BEAM identity and retrieval semantics stay unchanged. On the measured
production shape (1,364 active / 1,133 profiled entities, 3,862 lemmas), this cuts converging
refresh from ~287,052 queries / 893 s locally (~3,766 s WAN) to ~930 queries / ~8–11 s locally
(~17–20 s over a 10 ms-RTT WAN). Sub-linear / cross-task ledger continuation is an explicit
non-goal of D164 — single-task convergence remains linear (modelled ceiling ~375,000–420,000
touched lemmas at 0% changed or ~120,000 at 100% changed against the 1,800 s hosted cap) and
is recorded separately as an unchosen proposal with its adoption trigger.

[Design](plan/designs/bounded_profile_convergence_design.md) ·
[Analysis](plan/analysis/bounded_profile_convergence_analysis.md) ·
[Unchosen proposal](plan/proposals/ledger_continued_profile_convergence.md)

## D165. Classify transient object-store failures as `ObjectStoreUnavailableError`

**Status:** accepted; implemented. **Date:** 2026-11-29. **Amended 2026-12-01** (accepted;
implemented): the ingest-retry clause below (a `503` after the commit) is replaced by the note at the
end of this entry; the rest stays binding.
**Extends:** D158 (adds the HTTP and in-process MCP `object_store_unavailable` boundaries).
**Refines:** D155 / E0 object-store adapter contract.

Introduce a port-level `ObjectStoreUnavailableError` (a direct subclass of `Exception` like
`ObjectAlreadyExistsError` — never `OSError`/`ConnectionError`/`TimeoutError`/`ValueError`/`RuntimeError`)
in `rememberstack.model.object_store` (re-exported from `rememberstack.model` only, not from ports)
with a fixed Rule-4-safe message (`"object store temporarily unavailable"`), chained provider
`__cause__`, and closed-allowlist diagnostic attributes (`operation`, `cause_type`, `provider_code`,
`provider_status_code`).
`MinIOObjectStore` maps transient S3 `ClientError`s (HTTP `408`/`429`/`500`/`502`/`503`/`504`,
explicitly excluding `501`/`NotImplemented`, or closed-allowlist transient/throttle provider codes
including HTTP-200 `CompleteMultipartUpload` XML errors) and transient botocore transport/stream
exceptions (`EndpointConnectionError`, `ConnectTimeoutError`, `ProxyConnectionError`,
`ReadTimeoutError`, `ConnectionClosedError`, `ResponseStreamingError`, `IncompleteReadError`,
explicitly excluding `SSLError`) across all network S3 calls and `StreamingBody.read()` to
`ObjectStoreUnavailableError`. Existing semantic paths (`412 PreconditionFailed` → `ObjectAlreadyExistsError`,
`404`/absence → `FileNotFoundError`/`None`/`False`/no-op, `501`/`NotImplemented` →
`provider_managed`/`False` on upload/version listing and raw `ClientError` elsewhere) and permanent
failures (`AccessDenied`, `NoSuchBucket`, `BadDigest`, `SSLError`, credentials, `before_write`
guards) stay unchanged.

Keep `retries={"total_max_attempts": 1}` uniformly on the single S3 client for both writes and
reads with zero new config knobs: automatic write retries stay disabled so no retry can fire after
P3 advisory-lock/claim loss (`a8e0417ce`), and read retries are deliberately omitted to keep one
connection pool and avoid duplicate or mid-stream retry layers while relying on `WorkLedger` and
HTTP callers for retries. HTTP (`surfaces/http_api.py`) handles `ObjectStoreUnavailableError` with
HTTP `503` and `{"detail": {"code": "object_store_unavailable", "message": "object store temporarily unavailable", "retryable": true}}`,
logged once at `ERROR` (`error_code="object_store_unavailable"`, `exc_info=None`, metadata-only
`extra` per D158 Rules 1 and 4). Python and TypeScript SDKs decode `object_store_unavailable` first
on all routes, requiring HTTP `503` and taking the boolean `retryable` from the wire.
In-process MCP (`surfaces/mcp.py`) logs once and
maps it to the same retryable `ToolError`. Workers (`workers/base.py`) keep it retryable and add
`ObjectStoreUnavailableError` to `_dependency_unavailable` so storage outages use `WorkLedger`'s
staggered dependency backoff (forget sweeps in `workers/forget.py` catch it to record
`"ObjectStoreUnavailableError"` in public `last_error` and schedule their own retries). Retrying a
failed `POST /ingest` is safe (*superseded 2026-12-01, see the note below*) because keyless and lineage-addressed ingest are idempotent by content
(D55) and conditional `write_bytes` tolerates an existing key (`ObjectAlreadyExistsError`); a `503`
can still arrive after commit (during post-commit `_release_unretained`), in which case the retry
converges with `created=False` (and in-process `ingest_stored`, not served over HTTP, is not
blindly retryable if `_release_unretained` fails after deleting an unretained key). D56 reuse keys
and component versions are unchanged.

**2026-12-01 refinements.** The configured S3 client disables region redirects as well
as retries. Known permanent provider codes, including the S3 KMS key errors,
take precedence over HTTP status on embedded multipart errors. The conditional conflict
codes `ConditionalRequestConflict` and `OperationAborted` are retryable. If abort or
stream close also fails, it logs only cleanup metadata and the primary error reaches
the caller. The worker ledger and telemetry record metadata for typed object-store
outages, corpus publication and reconciliation failures, and forget failures.
Both SDKs validate the reserved envelope before host discovery and route fallbacks.
Section-summary cache outages use worker backoff before paid calls. Conditional PUT
`409` is retryable before registration. Proxy authentication and configuration
errors stay permanent. D147 defines when the staged upload survives a failure.

SeaweedFS's checksum and KMS refusal codes and CONNECT redirects follow the same
permanent-error rules. Local corpus writes and staged-upload registration preserve
the primary failure when closing or removing temporary files also fails. In-process
archive and unarchive preserve the outage type and diagnostic fields while suppressing
the provider traceback. K redaction checks run outside the cycle's exception context
and log a secondary failure using metadata. Both SDKs redact credentials from outage
request IDs and stop readiness polling on deeply malformed outage envelopes. The Sentry
adapter reports metadata-only worker failures using safe tags as described in the D158
amendment.

[Design](plan/designs/object_store_unavailable_design.md) ·
[Error reporting contract (D158)](plan/designs/error_reporting_contract_design.md) ·
[E0 files & corpus filesystem](plan/designs/e0_files_design.md)

> **Amended 2026-12-01 (implemented): no `503` after the commit; durable discard.** No object-store call follows
> the transaction that registers a version; E0 deletes nothing in the request, and a committed
> ingest answers its receipt. A byte ingest writes the original only when no live raw object is kept for
> the content. An object that registration finds redundant, or that a refusal leaves behind (at
> registration, or an `ingest_stored` refusal before it), gets a new `discard_object` work-ledger
> item committed in the transaction that decided it; the worker purges the key with dependency
> backoff and no practical attempt cap, then clears the key from the item. A failure that is not a
> dependency outage (a refused permission, say) is permanent: from the item's third attempt it
> dead-letters the item, which keeps its key for forget sweeps and an operator replay (owner
> decision, 2026-12-06). Under a
> transaction-scoped advisory lock on the key, an item is recorded only for a key no content keeps,
> and a key with an item is never made a kept object: a byte ingest then writes a fresh key, and
> `ingest_stored` of such a key is refused unless its content is kept elsewhere. Forget sweeps purge
> the exact keys of unfinished items holding the record's content hashes (or an unknown hash, from
> `discard_unregistered`) or lying under the document's prefix, then mark them succeeded with their
> keys cleared, so refused uploads leave no forgotten bytes. Caller contract: a `503`
> `object_store_unavailable` from an ingest means no version was committed (at most a discard item)
> and a retry is safe; when the
> commit outcome is unknown, a D140 `version_key` gives exactly-once (D140 unchanged). Stated limit:
> an ingest that fails before its commit and is never retried leaves its original unregistered.
> [Design §6](plan/designs/object_store_unavailable_design.md#6-ingest-after-a-commit-refused-originals-and-retries)

## D166. Periodic identity convergence decided by Jev with a pair decision log

> **§12 relied on by [D181](#d181-entity-survivors-are-stored-at-write-time) (2026-12-11).**
> The stored survivor mapping stays exact under overlapping forget sweeps
> because forget's entity lock pass locks the redirect chain of every entity a
> sweep retires. A change to that pass, or to how a sweep chooses the
> entities it retires, must keep that property.

> **Superseded in part by [D172](#d172-same-name-pairs-their-own-merge-bar-no-hub-guard-one-order-to-refuse) (2026-12-08).**
> This entry gives every pair one merge bar, refuses any pair whose two roots
> are both hubs, and asks both record orders for every pair. The first
> evaluation on real data showed the job could then not join the
> duplicates D167 creates. Under D172 two roots with the same canonical name
> merge at their own bar, `same_name_merge_threshold` (starting 0.60), and are
> never refused by the hub guard; every other pair keeps `merge_threshold` and
> both guards. With `ask_both_orders` the reverse order is asked only after the
> forward order answered `same`. Spelling candidates of equal similarity are
> ranked oldest first instead of by entity id. Superseded clauses, kept for the
> record:
> - *superseded:* "`same` at `p_same ≥ 0.95` merges the two current roots" as
>   one bar for all pairs (0.80 since the flip) — now the pair's merge bar;
> - *superseded:* "refused only when both roots are hubs" for two roots with the
>   same name — the hub guard applies to pairs of different names only; the
>   closure guard is unchanged;
> - *superseded:* "if swapping the two entities changes more than 2 % of labelled
>   outcomes, both orders are asked and must agree" — a merge still needs both
>   orders to answer `same`; a first answer of `different` or `insufficient` is
>   the verdict, so an automatic `pair_different` link rests on one order.
>
> Everything else in this entry stands.

> **Amended by [D174](#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication) (2026-12-08).**
> `sources[]` per entity carries bounded document provenance (`source_kind`,
> `title`, `location`, `tags`, `authors`, `date`; excluding
> `ingest_principals`) instead of only `{claim, document, date}`, and
> `identity_question` adds cross-source provenance rules.
> `IDENTITY_STATE_RENDERER_VERSION` (`identity-state-2026.12a`),
> `IDENTITY_PAIR_QUESTION_VERSION` (`identity-pair-2026.12a`) and
> `IDENTITY_CONVERGENCE_VERSION` (`identity-convergence-2026.12c`) advance,
> triggering a declared one-time paid re-key of nominated pairs and requiring a
> fresh D22 calibration record. `sources[]` provenance stays ask-time context
> outside `decision_state_hash`.

> **Amended 2026-12-03 (simplification, owner; binding when merged).** After the
> post-merge review of the 2026-12-02 amendment found one ordering defect and four
> major defects in reversible fact consolidation, the owner cut scope. **Fact
> consolidation after a merge is out of scope:** a merge is a redirect, and facts
> adjudicated separately before it are not compared again; consolidation returns only
> if the conv-42 evaluation shows duplicate or stale facts on merged survivors cost
> answers, and then as a new, non-reversible design. **Explicit decisions carry no
> attribution:** they are stored as `human` ("an explicit decision") with no
> `principal_id`. **No merge-order sequence:** merges are listed by `decided_at` for
> display. **`keep_apart` never reverses a merge:** on two ids in different closures
> it writes the explicit cannot-link between the named ids; on two ids already in one
> closure it is refused with error code `already_merged`, naming the unreversed
> forward merge events on the path between them, and the caller unmerges the one it
> chooses. Unmerge leaves cross-identity supersessions as decided and **records
> nothing about them** (no `kept_supersessions`; nothing read it). Every refusal
> carries a stable error code.
> **Downgrades are plain** (no per-table refusals); the concurrent-index revision
> keeps its online-only refusal. **Setup publishes its target generation under the
> identity epoch held exclusive**, and the merge transaction re-reads the target under
> the epoch it holds through commit, skipping on a mismatch without writing an
> outcome, so no merge under superseded settings commits after a new target is
> published. The settle report's `remaining` is `{unparked, parked}` over identity
> check requests. Superseded clauses, kept for the record:
> - *superseded:* "Every merge queues **fact consolidation** …" through "forget erases
>   (content-scrubs) items touching the forgotten document", the consolidation cost in
>   **Consequences**, the "consolidation calls" in the paid work, the settle step that
>   waits for consolidation, "fact consolidation after merges" in **Resolved**, and
>   the D118/D126 consolidation amendments — no consolidation;
> - *superseded:* the 2026-12-02 amendment's "Explicit cannot-links and merges record
>   the caller's `principal_id`" and the entry's "with the caller's principal" — no
>   attribution;
> - *superseded:* the 2026-12-02 amendment's "Unmerge's fact consolidation reversal
>   records steps a later decision changed" — nothing to reverse;
> - *superseded:* the 2026-12-02 amendment's "unmerge records kept cross-identity
>   supersessions" — unmerge records none;
> - *superseded:* a `keep_apart` "which reverses the merge that put the two named
>   entities together (the automatic one first among the merge edges on the path
>   between them, then the newest)" — now refused with `already_merged`.
> See the [design §16](plan/designs/periodic_identity_convergence_design.md#16-removed-in-the-2026-12-03-simplification)
> and [analysis §13](plan/analysis/periodic_identity_convergence_analysis.md#13-simplification-2026-12-03).

> **Amended 2026-12-02 (autonomous identity, binding when merged).** Following the
> owner's direction that the system be autonomous and that no identity workflow
> depend on human review: the job writes **no review proposals**. A merge-worthy
> `same` that a hub or closure guard refuses stays separate as `guard_refused`, which
> is not a cannot-link, unless `guarded_merge_accept` is set and `p_same` reaches
> it; the setting is unset until a passing
> calibration record on the guarded stratum sets it, so no guarded merge happens on an
> uncalibrated value (not in the verdict key); with auto-merge off the job is a dry run recording `would_merge` or, where a guard
> would refuse, `guard_refused`. Each
> verdict row records its last applied outcome, guard and bar (the outcome log
> D167's qualification reads). **Explicit decisions** — recorded through the API by
> an authenticated principal (an agent, an operator or a user) — keep the stored
> label `human`, now defined as "an explicit decision recorded by a principal"; no
> enum value changes. Explicit cannot-links and merges record the caller's
> `principal_id` (a foreign key to `ingest_principals`), the newest explicit decision
> wins and automatic decisions never overwrite an explicit one, and a spine
> operation `decide_pair` (merge / keep apart, linking the named ids) replaces
> `ReviewQueue.decide_merge`, whose `merge_cluster` path is removed; unmerge records
> kept cross-identity supersessions instead of raising `split_cluster` review items,
> and every setup retires the queue's remaining identity items. Identity asks the
> pinned release `jev_release` (`jev-1.14`), and a deployment without a routable,
> safe System One refuses to build, whatever its facts layer says. Unmerge's fact consolidation
> reversal records steps a later decision changed instead of raising review rows.
> Cannot-links are read by a **standing** rule (design §2) with no write: an explicit
> link is never retired and binds whenever its entities lie in different closures
> (an explicit merge of the two closures leaves it unconsulted inside the merged
> closure, and explicit reversals that separate them again make it bind again);
> automation never rewrites an explicit link; an automatic `pair_different` link binds only while
> its verdict stands (threshold met, same verdict key, both profiles unchanged, both
> entities active).
> This supersedes the original entry's proposal path and its "lists and decides
> pending pair proposals" surface (now: list merges, unmerge, decide a pair).
> Superseded clauses of the entry as first accepted, kept here for the record:
> - *superseded:* a refused merge-worthy `same` "else writes a pair review proposal"
>   — now `guard_refused`, no review item;
> - *superseded:* "`different` at `p_different ≥ 0.90` writes a permanent
>   `pair_different` cannot-link" — the link now stands only while its verdict does;
> - *superseded:* "a cached verdict's full state is rebuilt and compared before it
>   changes anything" — a cached verdict is reused on its stored decision state, with
>   no state rebuilt (design §6);
> - *superseded:* unmerge "raising a review item for any step a later decision
>   invalidated" — the step now records `kept`;
> - *superseded:* the surface "lists and decides pending pair proposals" — now lists
>   merges, unmerges and records an explicit pair decision.

**Status:** accepted 2026-11-30; binding; implementation in progress (delivery state in
the [plan](plan/plans/periodic_identity_convergence.md)). **Date:** 2026-11-30.
**Supersedes:** D21's HAC decide stage and nDR neighborhood re-decision; D99's
profile-publication convergence boundary and its benchmark `auto_merge_enabled=false`
rule; D164's batched neighborhood attestation and the unchosen ledger-continuation
proposal. **Amends:** D24 (identity has no review path; explicit decisions record
cannot-links), D22 (adds identity-verdict calibration), D108 (a minimal identity
surface exposes the merge list, unmerge and explicit pair decisions), D118/D126 (merge consolidation uses the D118 writer and the
D126 Jev questions plus a consolidation-only succession Choice). **Preserves:** recognition (D95/D100/D102/D151),
D21's reversibility records and no-chaining rule, D103, D126's System One
configuration, D164's batched profile refresh and indexed gather.

**Decision.** Post-hoc identity convergence leaves every ingestion stage and becomes the
periodic work-ledger job `converge_identities`. Profile refresh stays inline because
recognition needs current profiles. When the refresher writes a new profile for an
active entity (first profile or changed input hash) it records that entity, in the same
transaction, in the coalescing `identity_check_requests` set and enqueues the next
deterministic cadence slot; an unchanged re-touch records nothing, and an idle
deployment enqueues nothing. No lock is added: a writer upserts its request before
enqueueing, and each run's final check re-arms the next slot if due work exists or any
writing transaction is in flight (its transaction-id lock, read from `pg_locks` without
locking), which provably catches a writer
still uncommitted at the slot boundary; the request table has no foreign key, so the new
rows add no deadlock edge. Failed requests back off and park after a bounded number of attempts until a
profile change, reseed or operator release. The job nominates candidate roots by
spelling over each root's whole closure (D164's indexed trigram/phonetic gather) and by
profile-vector nearest neighbours (the existing HNSW index), drops pairs with any
standing cannot-link between the two closures (an explicit link, which is never
retired; an effective recognition-era link; an automatic `pair_different` link while
its verdict stands, design §2), and never lets similarity decide. For each pair Jev answers one Choice —
`same`, `different` or `insufficient` — over both entities' names, profile summaries,
salient facts, source claims and linking facts. Every verdict is stored in
`identity_pair_verdicts` and reused while its key — both entity ids, both profile input
hashes (`embedding_text_hash`), the pinned Jev release, the question version and the
state fingerprint — is unchanged and its stored decision state (both profile hashes,
both closures' alias sets, the settings and the question) equals the current one; no
state is rebuilt to check it. Jev is called through its primary client only, never the
D126 availability backup. `same` at `p_same ≥ 0.95` merges the two current
roots directly when `auto_merge_enabled` is on — the default, with a setting to turn it
off — (star-shaped: per run at most one merge per connected component of qualifying
pairs, always into its oldest root, so fragments never form a balanced tree that the
guards would strand, and a fully refused anchor is set aside so the rest of its component
still converges; refused only when both roots are hubs —
each mentioned in more than `hub_document_cap` = 3 documents — or both closures already
exceed 50 members, re-checking both profile hashes inside the
merge transaction; a refused pair merges only at the calibrated guarded bar and
otherwise stays separate as `guard_refused`, writing no review item);
`different` at `p_different ≥ 0.90` writes a `pair_different` cannot-link that stands
while its verdict does (design §2: threshold met, same verdict key, both profiles
unchanged, both entities active);
anything else waits for a profile change. Thresholds and guards are starting points
calibrated on human-labelled pairs (Wilson lower bounds on precision) as part of
release qualification; if swapping the two entities changes more than 2 % of labelled
outcomes, both orders are asked and must agree. Every merge queues **fact
consolidation**: the smaller side's current facts (and relations pointing into it) are
re-placed against the other side's facts with D126's match/stance questions, a
`keep`/`use_incoming` window question and one succession Choice, gated on the chosen
option's probability at 0.75 with match before succession. A fold re-points every
application of the duplicate and closes it as `consolidated_into`; a cap ends the
earlier state at the successor's known world start within the fact window check;
contradictions stay as two facts. It is applied through a dedicated entry point on the
D118 writer's primitives under `application_block`, bounded to one call per incoming
fact, stored and idempotent per (merge, fact). Unmerge commits its reversal marker
first, then reverses items in bounded per-item transactions (`reopened_unmerge`),
recording `kept`, without a review item, for any step a later decision changed; belief-as-of reads and
unarchive honour the new close/reopen outcomes, interrupted reversals are durable work the
job finishes, and forget erases (content-scrubs) items touching the forgotten document. A minimal agent surface (HTTP, CLI, MCP, both SDKs) lists recent
merges, unmerges one, and records an explicit pair decision (merge or keep apart). HAC,
`ConvergingProfileRefresher`, `ClusterConfig` and merged rows' member-local profiles are
removed; every setup retires the queue's pending identity items (HAC and pair
proposals, unmerge-ripple items), and re-seeds every profiled
root once whenever the convergence generation (question, model, state configuration,
thresholds, guards, auto-merge) changes. Unmerge and `keep_apart` decisions record
explicit (`human`) cannot-links with the caller's principal, upgrading any automatic
row, so the job does not re-merge what a principal undid. The LoCoMo protocol that
measures this (conv-42 first) runs with auto-merge on and settles identity and
consolidation with `remember ops converge-identities --until-settled` before answering.
This is the "merge late" half of the engine's identity model; D167 makes recognition
split early.

**Context.** Measured on the owner's hosted remember.dev project (aggregates only):
1,364 active entities, 1,133 profiled, 4,128 lemmas; the largest document touches 609
entities / 2,941 lemmas; neighbourhoods mean 7.9, max 76. Convergence ran three
document-wide times per version plus per entity at flush, re-checking every touched
spelling even in the job that hit the 1,800 s limit with zero changed profiles; D164 made
that pass ~300× cheaper but kept its breadth. Of 15 pending HAC proposals, a manual
review judged 1 correct, 2 borderline and 12 wrong — all related-but-distinct pairs,
because profile embeddings built from facts that mention each other encode topical
relatedness, not identity. No shipped surface decides proposals, so convergence merged
nothing. D126 already chose Jev because generative models falsely merged on shared
context; its calibrated per-option probabilities make a threshold meaningful.

**Consequences.** Ingestion stages run no identity work; re-ingesting unchanged
content costs zero convergence. Per-change cost is at most ~15 Jev calls per changed
root (~$0.00004–$0.00008 each) and a fixed number of set-based statements per 256-entity
batch; the largest measured document costs an estimated $0.16–$0.77 once, and the
hosted project's one-time seed ~$0.36–$1.43. Consolidation costs ~$0.00008–$0.00021
per incoming fact (≤ $0.004 for a typical fragment). With auto-merge off no stored
identity changes; with it on (the default), identities and the survivor's current facts
change after ingestion, so benchmark protocols must settle before answering. No extraction, Selection, Claimify, chunking, embedding-input,
normalizer or resolver identity changes; active profiles are unchanged; new paid work is
Jev calls keyed by the verdict key, consolidation calls, and the survivor re-embedding
and label repair any merge or fact decision causes.
Applied merges are never split automatically; reversal is explicit: an unmerge by
merge id, or a `keep_apart` pair decision, which reverses the merge that put the two
named entities together (the automatic one first among the merge edges on the path
between them, then the newest) and keeps them apart. Moving identity to the pinned release `jev_release` re-keys every cached
verdict once: the first start re-asks every nominated pair, one paid Jev call per pair
(two with `ask_both_orders`), unless the System One model setting already equals the
release name.

**Rejected.** A stricter HAC cut; a generative LLM pair judge; Jev inline in the stages;
a periodic full-registry sweep as the steady-state mechanism; one work-ledger row per
entity; all candidates of an entity in one Jev call; merging by transitive closure of
verdicts; automatic splits; keeping the review queue as the default path; leaving
merged duplicates to retrieval; deterministic dedup by equal text; replaying every
original assertion after a merge; an absolute closure-size cap (it would strand
split-early fragments).

**Resolved (supervisor, following the owner, 2026-11-30).** Auto-merge on by default;
the minimal agent surface; the order rule; entities without facts as a boundary (under
D167 they enter the set once their first profile is published); member-local profile
retirement; fact consolidation after merges. Jev latency remains to be measured.

[Design](plan/designs/periodic_identity_convergence_design.md) ·
[Analysis](plan/analysis/periodic_identity_convergence_analysis.md) ·
[Delivery order](plan/plans/periodic_identity_convergence.md)

## D167. Conservative recognition: split early, merge late

> **Superseded in part by [D176](#d176-remove-t3-auto-accept-in-entity-recognition-decision-api-only-matching) (2026-12-09).**
> T3 auto-accept (`t3_accept` / `t3_accepts()` / `t3_match`) is removed. Every
> candidate snapshot that reaches inference under D171 is decided by one
> provenance-aware Jev T4 call, with T3 embeddings used strictly for candidate
> ranking (`t3_outcome = "scored"` for a scored sole candidate; `"accepted"`
> and `"below_threshold"` remain historical). Historical `t3_match` rows stay
> valid anchor producers in `document_bindings.py`. The resolver generation is
> `resolver-2026.12d`. Everything else in this entry stands.

> **Superseded in part by [D171](#d171-one-entity-per-document-and-name) (2026-12-07).**
> Point 4 below describes replay as needing exactly one counted row with a
> valid anchor, and sends every other case to the cascade. On the first
> `conv-42` ingestion that produced up to 14 entities for one name in one
> document. Under D171 a document's entities for a name are the live roots of
> its counted rows; one replays, with or without a valid anchor, and several
> are a choice among them that never mints. The explicit cannot-link
> condition of the first post-merge review fix stays and is now probed for a
> document's sole entity whether or not its anchor is valid. D167's anchor
> producers, row derivation and binding lifecycle are unchanged. Points 1 and
> 2 ("Every other answer mints", the names-only mint) now describe a
> document's first decision for a name. Point 6's vocabulary gains
> `document_default`, and point 7's provider-free decisions gain a
> `document_default` that needs no model call. The resolver generation is
> `resolver-2026.12b`. Everything else in this entry stands.

> **Superseded in part by [D172](#d172-same-name-pairs-their-own-merge-bar-no-hub-guard-one-order-to-refuse) (2026-12-08).**
> The consequences below accept that "two parts of one referent that each grew
> past the cap before being linked" stay separate as a guard refusal. The
> first evaluation showed this is the common case, not a residual: recognition
> joins an existing same-name entity often enough, and the job merges into
> several entities of one name, so a speaker's entities pass the cap before
> the merge job compares them with each other. Under D172 two entities
> with the same canonical name are not subject to the hub guard and merge at
> their own bar; the residual remains only for two parts that carry different
> names.

> **Amended by [D174](#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication) (2026-12-08).**
> T4's state gains `mention.source` and up to 3 distinct live, unarchived
> `sources` per selectable candidate (`source_kind`, `title`, `location`,
> `tags`, `authors`, `date`; excluding `ingest_principals`), and T4's
> instructions add cross-source provenance guidance.
> `RECOGNITION_QUESTION_VERSION` advances to `recognition-t4-2026.12b` and
> `RESOLVER_VERSION` to `resolver-2026.12c`, requiring a fresh D22 calibration
> record before `t4_match_accept` is set. Everything else in this entry (and
> D171's document-pair rules) stands.

> **Amended by [D175](#d175-decision-api-only-adjudication) (2026-12-08).**
> With the `prompt` fact engine and `fallback_to_prompt` removed, System One
> (`SystemOnePort`) is now unconditional across all three decision stages (T4
> recognition, D166 convergence, and D126/D175 fact adjudication). The profile
> validates System One routing and opt-in backup unconditionally at build;
> `openai_decisions` backup remains fact-adjudication-only and never answers T4
> recognition. Everything else in D167 stands.

> **Post-merge review fixes and D166 simplification (2026-12-03).** A GPT-6.2
> sol review of the alignment found six majors, fixed in the designs with the
> owner's simplicity direction:
> - document replay also refuses when an effective explicit cannot-link
>   separates the anchored entity's closure from the closure of another entity
>   bound to the same document and lemma, whatever that row's contract, so
>   replay cannot undo an unmerge that wrote no snapshot decision in that
>   document, even after one
>   side was absorbed elsewhere;
> - every attempt with a recognition coordinate looks up the committed
>   decision under the lemma lock before any provider-free commit (no shortcut
>   for the attempt that published the normalization);
> - D167 reaches an existing deployment by a **direct switch** (simplified
>   2026-12-07): the previous release stops, then migration and setup run,
>   with no drain or replay first; a deliberate exception to D160 for a
>   pre-launch engine with no production deployment, with no rollback after
>   the switch; unfinished work can leave a duplicate entity for identity
>   convergence to merge
>   ([identity design §3.1.2](plan/designs/entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167));
> - the explicit pass, its verifier and the full repair use the live-lineage
>   rebuild's carriage predicate and write each document under its lineage
>   lock; the full repair and the live-lineage rebuild replace each document's
>   rows with the same derivation, including the alias expansion of
>   coordinate-less explicit decisions;
> - `t4_match_accept` and its Wilson bound are chosen on cases that reach T4
>   and committed T4 matches only; the `same`, hard `different` and
>   multi-candidate quotas count only T4-reaching cases, while the whole
>   cascade keeps its pooled precision floor and canaries.
>
> The simplified D166 has no merge fact consolidation (facts accumulated before
> a merge stay as parallel facts on the survivor), no `principal_id`, and a
> `keep_apart` that refuses on already-merged entities; references to those
> below are superseded.
>
> **Amended 2026-12-02 (with D166's autonomous-identity amendment).**
> The binding contract value for rows derived from explicit decisions is named
> `explicit`, not `human`, and their partial index is `ix_resdec_explicit`, not
> `ix_resdec_human`. Only names change, before anything was built: `explicit` names the
> binding contract, while the decision it is derived from keeps its stored actor value
> `decided_by = 'human'`, which D166 defines as an explicit decision.
>
> **Alignment with D166 (2026-12-02/03).** The recognition cut lands after
> D166's calibration harness and its auto-merge flip (order: the
> [delivery plan](plan/plans/conservative_recognition.md#dependency-on-d166)).
> D166's LoCoMo protocol identity (settle step, identity bindings, auto-merge on)
> lands with or before its auto-merge flip and is never scored; replay
> qualification is its gate. D167 adds one more protocol bump for its own
> recognition bindings, and the single paid `conv-42` run happens on that final
> D167 identity, compared with 182/191.
> Settled means `settled = true`, zero parked requests and
> `stopped_because = null` under a pinned `--max-wait-s`. Following the owner's
> autonomy direction there is no review queue: D166 decides
> guard-refused pairs at the stricter threshold `guarded_merge_accept` (unset until its
> calibration passes, so such pairs stay separate) and records each outcome in the
> pair decision log, redefines the stored actor and basis value `human` as an
> explicit decision, and lands the shared `jev-1.14`
> release mapping. A missing or
> unsafe System One route refuses the profile at build. Recognition classifies
> Jev failures with D166's `jev_model_unknown`, then `jev_unavailable`, after
> separating accounting and invalid-answer failures: an unknown model or any
> other outage takes dependency backoff, and any other 400/413/422 refusal
> fails the normalize item non-retryably and visibly; no failure mints. The owner lifted hosted gates, so
> D167 ships without holds or kill switches. The clauses below are updated to
> match.

**Status:** accepted 2026-11-30 (owner direction), binding when merged.
**Date:** 2026-11-30.
**Depends on:** D166 (periodic identity convergence). D167's implementation does
not ship before D166's auto-merge flip and the labelled fixture and Wilson
harness its calibration reuses are on `main`.

**Decision.** When recognition (the per-mention identity decision made during
ingestion) is unsure, it creates a new, ordinary, merge-eligible entity instead
of reusing an existing one. D166's periodic, reversible, Jev-decided
convergence merges such entities later, with more evidence.

1. **T4 is a System One Jev `Choice`.** It receives the same bounded candidate
   snapshot as before. Options are the candidates that have profile evidence,
   `NEW` and `UNSURE`. A match commits only when Jev chooses a candidate with
   probability at least `ResolutionThresholds.t4_match_accept` (starting value
   0.90, calibrated on the D22 golden set, versioned with the resolver
   generation). Every other answer mints. A match needs specific identifying
   evidence; a shared name, generic compatibility or absence of contradiction
   is not evidence, and different numbers or codes in names denote different
   things. There is no tie rule and no generative T4.
2. **No match on names alone.** A candidate has profile evidence when it has a
   non-empty profile description or a salient fact. If none does, the resolver
   mints without T3 or T4.
3. **T3 is unchanged:** one candidate, current profile vector, cosine at least
   `t3_accept` (0.88).
4. **Document-local replay replays only confident decisions.** The binding
   contract becomes `document-t0-v2`: the first decision for a name in a
   document anchors later exact mentions there when it is a confident match
   (T3, or T4 at the threshold) or a mint. D100-era T4 matches never authorize
   replay. Binding rows record the contract that wrote them
   (`recorded_contract`, rising v1 < v2 < explicit); only v2 and explicit rows
   authorize replay or count as a conflict, while v1 rows stay as membership
   history that D166's hub guard counts. Replay also refuses while an
   explicit cannot-link separates the anchored entity's closure from another
   entity bound to the same document and name, whatever that row's contract,
   and an anchor authorizes only while a live version still carries its
   claim. Version removal replaces the document's rows from surviving
   testimony in its own transaction instead of only clearing them. The insert trigger, the live-lineage rebuild and the setup
   rebuild share one derivation. A v1 deployment keeps `document-t0-v1` until
   explicit-decision rows are relabelled through a new partial index
   `ix_resdec_explicit` (over decisions stored with `decided_by = 'human'`,
   which D166 defines as explicit decisions); only a NULL generation runs the
   full repair, which replaces each document's rows under its lineage lock.
5. **Recognition writes no automatic cannot-link** (`resolution_exclusions`).
   Pair verdicts belong to D166. Existing rows keep their status. A mint
   enters D166's needs-identity-check set when its first profile is published.
6. Every decision records one fixed `recognition_basis`: `document_replay`,
   `mint_no_candidates`, `mint_names_only`, `t3_match`, `t4_match`, `t4_new` or
   `t4_unsure`.
7. **Provider-free decisions commit in the first lemma-locked transaction**
   (replay, candidate-free and names-only mints). A retried normalize attempt
   does not recognize already-committed references again: when the normalize
   worker supplies a recognition coordinate, `mention_id` is a UUIDv5 of the
   claim, normalizer generation and reference coordinate, and every
   attempt's lookup, read at `READ COMMITTED` after the lemma lock is granted,
   is bounded by the normalization's publication time so it prunes
   partitions; without a coordinate the id is random. T4 uses the primary Jev
   client only; D126's `openai_decisions` backup never answers recognition.

**Context.** D100 made T4 match-biased because D99's uncertain mints were
never repaired (610 entities, 313 named Caroline, in LoCoMo `conv-26`). The
owner's hosted deployment then showed the cost of match bias: of 3,828 T4
matches in force, 965 were made at reported confidence below 0.7 and 1,228 when
no candidate had a profile; 4,540 same-document replays repeated those
matches; 12 of 1,364 active entities carry more than 30 alias spellings and 56
carry 11–30, including entities that absorbed many distinct numbered items. A
recognition match writes the mention directly onto an entity and is not a
merge event, so `unmerge` cannot undo it, while a false split is repaired by a
reversible merge. D166 now supplies the working merge side that D99 lacked.

**Consequences.** More entities exist before convergence: at most one extra per
document and name outside same-name conflict documents. On the hosted corpus,
re-ingestion would add between about 1,228 (the names-only matches) and 3,828
entities before convergence. Entity-centric reads see fragments until D166
merges them; text channels are unaffected. LoCoMo answers only after D166's
settle step. Recognition makes fewer and cheaper provider calls; convergence
work grows with the number of mints. Jev becomes a required provider for every
deployment, through the existing D126 port, routing and ZDR rules; an
OpenRouter key suffices, and a missing or unsafe route refuses the profile at
build. A Jev outage never mints or matches: the error propagates and the
normalize work item takes the work ledger's existing dependency-unavailable
retry path. Failures are classified as in D166: accounting failures are
non-retryable, invalid answers retry, and `jev_model_unknown`, then
`jev_unavailable`, separate outages, an unknown model included (dependency
backoff), from other 400/413/422 refusals, which fail the normalize item
non-retryably with code `recognition_jev_refused`. T4
requests the versioned Jev release that D166 also pins (starting Jev 1.14; the
providers document no requestable dated ID) and records the served model ID in
every decision; a release change is a new resolver generation with a new
calibration. Existing decisions and over-merged entities are not changed;
their repair is fresh re-ingestion into a new deployment, and no
re-recognition machinery is designed. A D166 merge is a redirect: facts the
fragments accumulated before it stay as parallel facts on the survivor. D166's
hub guard counts distinct
documents per root, its closure guard fires only when both closures are large,
and absorption is star-shaped (at most one merge per connected component of
qualifying pairs per run, always into the component's oldest root), so
single-document fragments of one referent always auto-merge into the
protagonist instead of forming balanced trees that trip the guards. Two parts
of one referent that each grew past the cap before being linked merge only above
D166's calibrated `guarded_merge_accept` (unset, so never, until its guarded-stratum
calibration passes) and otherwise stay separate as a recorded guard refusal, an
accepted residual.

**Reuse boundaries (Rule 4).** New `RESOLVER_VERSION` and a `t4_match_accept`
threshold: nothing re-runs on existing stores. `E3_NORMALIZER_VERSION` and all
extraction, embedding and adjudication generations are unchanged, so reused
claims in later versions keep their normalization outputs and fact
applications and are not recognized again. `document_binding_generation` rolls
to `document-t0-v2` through a metadata-only column add and a provider-free,
bounded relabelling of explicit-decision rows (no row deleted); afterwards the
first mention of each name in changed content of an existing lineage pays one
recognition instead of a v1 replay.

**Qualification.** A fresh `conv-42` LoCoMo ingestion on the D166-plus-D167
revision, under D167's final protocol identity: the bump after D166's own
(never-scored) identity, keeping its pins (the D163 surface, the settle step
with auto-merge on, the identity bindings) and adding recognition through
readiness
(`document-t0-v2`, `resolver_version`, `t4_match_accept`, the pinned Jev
release). It is answered and judged with the published run's settings
(`openai/gpt-6-luna-pro`, high reasoning, `k=50`, `candidate_k=200`) and
compared with the `conv-42` subset of the published
Full-v45-ingestion/Full-v46-answering result (external run record,
2026-11-16: 182 of 199 native-judge, 191 of 199 Mem0-style). It must reach at
least 182 native and at least 191 Mem0-style correct answers; no newly wrong
answer under either judge may be caused by identity; the settle step must
report `settled = true` with zero parked requests and `stopped_because = null`
under the pinned `--max-wait-s`; each
speaker must be one entity after settle with no current guard refusal (D166
§8.3's query); and the D22 same-name canaries must hold. A
failure is a defect fixed forward by a reviewed change and a fresh run; there is
no switch back to match bias.

**Rejected.** Keep match bias and make convergence stricter (convergence
cannot undo recognition matches); generative T4 with a confidence threshold
(uncalibrated); a per-deployment policy knob; recording every match as a
reversible merge (one entity per mention); D99's provisional mint without a
working merge side; a pending store for unresolved mentions; replaying weak
matches; denying mints a document anchor (one entity per mention); recognition
cannot-links; a normalizer-generation bump (re-normalizes unchanged claims on
every lineage's next version for no benefit).

**Design.** [Entity identity §3](plan/designs/entity_identity_and_retrieval_design.md#3-identity-cascade-amends-d17-t0-as-verdict),
[periodic identity convergence (D166)](plan/designs/periodic_identity_convergence_design.md),
[registries §3](plan/designs/registries_design.md#3-resolution-cascade--t0t4-block-loose--decide-tight-d17),
[PostgreSQL schema](plan/designs/postgres_schema_design.md),
[Jev amendment](plan/designs/jev_adjudication_design.md),
[LoCoMo §8.2](plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification).
**Analysis.** [Conservative recognition](plan/analysis/conservative_recognition_split_early_merge_late.md).
**Sequencing.** [Conservative recognition plan](plan/plans/conservative_recognition.md).

**Supersedes/amends.** Supersedes D100's generative model seat, match bias,
first-candidate tie rule and T4-`new` exclusions; D102's rule that only a T4
match anchors replay and its `document-t0-v1` contract; D99's automatic
`supported_different` writes. Amends D95's and D17's T4 description. Preserves
D95's candidate-only global T0, conservative T3, D99/D151 snapshot, unlocked
provider and commit checks, D102's binding lifecycle (conflicts, archive,
forget, rebuild), D20 registry self-containment and D126's System One routing.

## D168. Request-path receipts are written after the read releases its session

**Status:** accepted 2026-12-01, binding when merged.
**Date:** 2026-12-01.
**Amends:** D91 (when a request-path receipt is written); D149 (a held
receipt's failure is found after its vector was cached).

**Context.** Interactive reads embed the query inside the read session they
already hold: the operation's read-only retrieval snapshot (D142 §8.2), or the
SQL sandbox's query-role transaction. D91 then wrote the cost receipt in its
own short transaction on the spine engine, so each such read held two
database sessions at once. A host that gives each database a small, fixed
session budget (the managed cloud gives each Project ten through PgBouncer)
can be stalled by a handful of concurrent semantic reads, each holding its
snapshot and waiting for a session to write its receipt.

**Decision.** Every session holder on the read path (the bounded retrieval
pool's connections, which carry every snapshot, and the sandbox's
transaction) wraps its session in `receipts_after_release()`. Receipts
recorded inside it are prepared at the provider call and written in their
own short transactions after the outermost holder has released its session.
D91's persist and fail-closed rules are unchanged: every held receipt is
attempted, and one that can be neither written nor marked lost fails the
request with `surface_cost_unrecorded`. Inside an operation, the layer gate
(D143 §7.2) and the archived-document marks (D159) read the operation's own
snapshot instead of opening another session, and the facts operation checks
its layer before it opens its snapshot.

**Alternatives.** Writing the receipt on the held session: a snapshot is
read-only and can roll back, and D91 forbids piggy-backing an interactive
transaction. Embedding before the snapshot opens: D142 fixes the snapshot's
instant before provider work, and embeddings are requested deep inside
coverage loops. Buffering every receipt until the request scope ends: setup
and archive scopes run long profile backfills whose receipts would then wait
for the whole run.

**Consequences.** Interactive retrieval reads (search, nomination, lookup,
resolve, the context operations, graph) hold one spine session at a time,
proven by a test that runs each of them over one-session pools and checks that
every answer is a real answer. The SQL sandbox keeps its two sessions by
contract (its query-role transaction and the P1 snapshot that imports it,
D142 §8.2); its cost receipts no longer add a third.
Receipts carry a later `occurred_at`; a process that dies before the release
loses that read's receipts without a `persist_failures` signal, within the
operation's database deadline. Worker paths (D67) and profile refreshes in
clustering, review and E3 are outside this decision.

**Design.** [request_path_metering_and_cost_export_design.md §4.1 step 0](plan/designs/request_path_metering_and_cost_export_design.md#41-recorder).

## D169. Ship the TypeScript CLI in the npm SDK

**Date.** 2026-12-01. **Authority.** Owner's prod-ready instruction, Autoboard
655e53c9-496b-4b73-8264-e66171496510.

The standard Node launcher is `npx @rememberdev/client`. Its single executable
is `remember`. `uvx remember` remains the Python launcher. One artifact uses
the SDK's existing publisher and keeps the executable and client at the same
revision. The CLI shares Python's command grammar and POSIX credentials.
`setup`, `doctor` and `mcp` reuse the Python runtime through `uvx`. Ordinary
memory and account commands use the TypeScript SDK. CI exercises both CLIs
against shared HTTP fixtures.

No ingestion identity, engine behavior or provider protocol changes. Registry
availability depends on a verified publication. See the [analysis](plan/analysis/typescript_cli_distribution.md)
and [binding client design](plan/designs/typescript_client_design.md#11-command-credentials-and-process-contracts).

## D170. Metered conversion by URL proves what it read and runs paid requests only against pre-issued slots

> **Settings-schema & rollout note ([D175](#d175-decision-api-only-adjudication), 2026-12-08).**
> Removing the obsolete prompt-mode fields from `FactAdjudicationSettings` and
> `TypeSafeSettings` changes the serialized JSON hashed by
> `_provider_dispatch_profile()`, changing the `provider_dispatch_profile`
> SHA-256 digest on release. Because `provider_cost.py` raises non-retryable
> `ProviderDispatchDenied` on digest mismatch, managed v4 deployments must
> perform a **quiescent cutover** (drain in-flight managed v4 admissions before
> replacing workers and updating the hosted control plane's pinned digest).
> D170's custody, slot, and tariff rules are unchanged.

**Date.** 2026-12-05. **Status:** accepted. **Authority.** Engine owner for the
prod-ready push, Autoboard d1a436e1-c9f7-4249-bbe5-a60af30e0ba4. **Amends:**
D147 (by-URL routes) and D150 (convert-stage measurement), marked in both entries.

**Context.** A hosted deployment can convert every customer file in a separate,
credential-free convert service: the worker that holds the deployment's keys and
database hands the service a short-lived pre-signed URL (a D147 by-URL route)
and never reads or parses the customer's bytes itself. Metered v4 processing
(the token-priced receipts and sealed provider-cost proofs of
[the managed metering contract](docs/development/d123-managed-metering.md))
was built for local conversion only. It verified the bytes it was about to
count or convert against the version's recorded size and SHA-256, and each
paid request was recorded through a durable database slot that the provider
adapter opened in the worker's own process. Neither works when the reading
happens elsewhere, so the engine refused every injected route under
provider-cost evidence, and under a v4 PDF profile it turned by-URL reading
off. A hosted deployment could then either convert nothing or process without
cost proofs, which would make processing free.

**Decision.** A route may convert by URL under a v4 profile only if it
implements two engine protocols (`VerifiedUrlConverter` and, for paged
sources, `VerifiedUrlPageCounter` in `rememberstack.core`).

1. *Verified reads.* With every page count and every conversion the route
   returns the byte length and SHA-256 of the object it actually read. The
   worker compares them with the version's recorded size and content hash and
   fails the version with `d123_canonical_source_changed` on any difference,
   exactly as its own local verification does. The worker passes the expected
   hash, so the route can also refuse a different object before spending
   anything. The PDF profile's byte limit is applied before the route is asked
   to count, the page limit after, and the receipt's converter pin is the
   route's version. Text is still measured over the returned Markdown.
2. *Pre-issued provider-call slots.* The route declares every paid request one
   conversion may make (provider, model, billing unit). Before calling it, the
   worker commits one durable slot per declared request inside its ordinary
   dispatch custody, so admission, quote, tariff and lease checks run exactly
   as for a local request, and hands the route one random handle per slot. The
   service runs the engine's own adapters inside `capture_provider_calls`: the
   ordinary `issue_provider_call` hands out a matching handle or refuses the
   request before it is sent. The route reports what each adapter recorded —
   native identity, billable units and serving model, an explicit unbilled
   decision, or `unused` for a handle it never sent — and the worker resolves
   the durable slots from that evidence, including when the conversion fails
   after a billed request. A slot with no evidence (a timeout, a crash, a lost
   answer) stays unresolved, so the source's cost proof never closes on it: a
   lost answer is missing evidence, never zero. Each handle is good for one
   request: the capture refuses a second request for it and every request
   after the capture block ends. A retry therefore happens only as a new
   worker attempt with new slots, never by sending the same handles to the
   service again, because a second request would overwrite the first one's
   cost.
3. *Bounds.* A text or card conversion may declare no paid request
   (`d123_unadmitted_provider_calls`), and an admitted PDF exactly one, the
   one OCR request the managed profile allows
   (`d123_pdf_requires_one_ocr_request`). A PDF conversion that succeeds while
   its OCR handle comes back `unused` fails with
   `d123_paid_request_reported_unused`: `unused` is the service's own claim,
   and a success without OCR would mean the request went out where the
   capture could not see it, which would otherwise seal a zero-cost proof for
   real spend.
4. *Guard.* Under provider-cost evidence every injected route must be the
   engine's card or implement the verified protocol; the guard inspects only
   the route's type. The instrumented OpenRouter model binding and the Jev
   backup checks are unchanged. A verified route is only ever driven by URL
   under a v4 profile: if the deployment's raw store cannot pre-sign, or the
   version has no recorded size, the worker fails the version with
   `d123_verified_route_requires_url_reading` rather than handing the route
   bytes outside custody.
5. *Cards stay out of the worker.* A v4 profile still cards every image,
   audio and video file. If the deployment's route for that type is a verified
   by-URL card, the card is made there instead of by reading the bytes in the
   worker.

**Alternatives.** *The route opens its own slots in the worker before sending.*
Rejected: the engine could not tell whether a third-party route opened them,
so the guard could not admit any injected route. *The service reports costs
after the fact with no prior slot.* Rejected: a request whose answer is lost
would leave no record at all, and nothing would stop an unbudgeted second
request. *The worker downloads the object to verify it.* Rejected: it puts
customer bytes back into the process that holds the keys, which the separate
service exists to prevent. *Trust the route's page count.* Rejected: a stale
or mistaken object would be admitted and billed.

**Consequences.** No reuse key, converter version or component version changes
(CLAUDE.md Rule 4): local deployments behave as before, and a by-URL route's
representations record the route's own version as they always did. A slot the
route reports `unused` is resolved as unbilled, because no request left the
service. A route that rebuilds `ConversionResult` from a wire format must carry
`ocr_page_text`, which `model_dump` excludes, or every v4 PDF fails
`d123_incomplete_ocr_page_coverage`. The wire shapes are pinned by
[synthetic vectors](docs/development/d170-route-custody-vectors.json); the
operator contract is in the
[managed metering guide](docs/development/d123-managed-metering.md#by-url-routes-verified-reads-and-provider-call-custody)
and the binding rule in
[format conversion §2.1](plan/designs/format_conversion_design.md#21-configuration-is-an-overlay).

## D171. One entity per document and name

**Status:** accepted 2026-12-07 (owner: the same-document rule "must hold"),
binding when merged.
**Date:** 2026-12-07.
**Amends:** D167 (the valid-anchor condition for replay, the cascade fallback
in a same-name conflict), D151 (a match's exemption from a peer anchor in its
own document), D102 (a merged entity's row is ignored; replay needs a valid
source).

**Context.** D167 mints when recognition is unsure and bounds the cost with
one rule: inside one document, once a name has an entity, every later mention
of that exact name gets the same entity without a model call. Release 0.22.24
(`resolver-2026.12a`) did not keep it. In one LoCoMo conversation ingested in
parallel, the name of one speaker received 87 new entities over 29 documents,
up to 14 in one document; the previous release ended with one. Two mentions of
a name are resolved at the same time; the second commits a match to a
different entity without reading the document's bindings again (D151 allowed
that); the document then holds two entities for the name, which switched
replay off (D102, D167); and every later mention asked the model and minted
whenever it was unsure.

**Decision.** Every automatic decision for a (document, canonical name) pair
is made from the pair's **entities**: the active entities that its counted
binding rows (`document-t0-v2` or `explicit`) lead to, following merge
redirects to the live root. Nothing else gives a pair an entity.

1. **None: first decision.** The ordinary cascade; it may match or mint.
2. **One: replay**, with no provider call. A valid anchor is not required; it
   is cited as the source decision when there is one.
3. **Several: a choice among them, never a mint.** The pair's entities are
   the candidates: the default, then those with profile evidence, then the
   rest, cut at the blocking limit but never below two. T4 is asked when one
   of them other than the default has profile evidence. Its confident match
   is committed. `NEW`, `UNSURE` and a below-threshold answer, and the case
   where the model is not asked, commit the pair's default entity with the
   new `recognition_basis` `document_default` and confidence 0.0. The default
   is the entity with the most recent valid anchor, else the lowest id.
4. **Commit check.** An outcome reached outside the lemma lock commits only
   if the pair's set of entities equals what the attempt read; otherwise the
   next attempt starts from the current state. The first decision to commit
   wins and concurrent mentions replay it.

The invariant: an automatic decision for a pair that has entities resolves to
one of them, creates no entity and leaves the pair's entities as they were;
it gives a pair an entity only when the pair has none. It holds for every
order in which mentions and model answers arrive.

**Why.** The check runs where the decision commits, under the lock that
already serializes commits for the name, so the invariant does not depend on
timing. It does not bring back the repeated inference D151 removed: only a
change to the mention's own pair discards a match, and when a peer made the
pair's first decision, the attempt that follows replays without a model call.
A merged entity counts as its survivor because under D167 a merge is the
expected fate of a document's entity; ignoring the row would make each
document decide, and possibly mint, again after every merge, depending on
when the merge job ran. Replay cannot depend on anchor validity because a
sole row without a valid anchor (the anchoring claim's version was removed
while replays stay live) would take the cascade, mint, and leave the document
with two entities for the name for good.

**Alternatives** ([analysis §5](plan/analysis/one_entity_per_document_and_name.md#5-alternatives)).
Checking only the match path at commit (every other way into several entities
still mints once per mention); a lock across the model call (forbidden by D99
and D151); a "being decided" marker per pair (new state with an expiry rule);
a unique constraint (explicit decisions may give a document two same-name
entities); always committing the default without asking (two people with one
name in a document could never be told apart again); asking T4 about the
registry's candidates (an answer outside the pair cannot be committed);
closing the life-cycle races below inside the resolver (it needs changes to
unarchive, cycle finalization and the work ledger; the owner's standing rule
prefers a simple mechanism with stated residuals).

**Residuals.** D171 covers automatic recognition. These cases keep the
released resolver's behaviour; the bounded consequence of each is stated in
[identity design §3.1.2](plan/designs/entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167):

- A decision that races an archive or a version removal can commit for
  withdrawn testimony, and an unmerge can write an explicit decision for it.
  Each such decision gives its pair at most one entity that live testimony
  did not decide. An archived document's rows are cleared more than once,
  and each clear allows one more first decision. Whenever the pair has
  entities, later mentions replay or choose among them and never mint.
- A forget of another document can retire the entity that a live mention's
  match has just named. That mention stays on a retired entity, which no
  merge repairs. Its row gives the pair no entity, so the pair's next
  mention can make a first decision.
- An explicitly separated pair (one entity, and an effective explicit
  cannot-link between its closure and that of another entity bound to the
  document and name) is not replayed and takes the cascade: the released
  check, now applied whether or not the sole entity's anchor is valid. That
  cascade can add one entity, by a match or a mint; while the pair then has
  several, nothing more is added. The case recurs if a later merge reduces
  the pair to the separated entity again.
- The pair is read only at binding generation `document-t0-v2`, as before. A
  worker that runs during setup's pass or a repair decides by the cascade.
- Stores written by `resolver-2026.12a` are not repaired; while a pair has
  several entities it gains no further one. The rule binds processes that
  run this resolver generation; two releases writing to one store is not a
  supported state.

**Consequences.** Model calls of mentions that were in flight when a pair's
entities changed are paid and discarded. In a document that holds several
entities for a name, a mention the model cannot place goes to the default,
which can be the wrong one; such decisions are `document_default` with
confidence 0.0. Two different people with one exact name in one document
still end on the first entity (D102's accepted cost). How often a first
mention is answered "unsure" is unchanged and measured separately.

**Identity and reuse boundaries (Rule 4).** `RESOLVER_VERSION` becomes
`resolver-2026.12b` (a commit-policy change, as in D151); the registered
tiers, thresholds, pinned Jev release and question version are unchanged.
`commit_policy` becomes `document-pair-v1`, and `recognition_basis` gains
`document_default`. The binding contract stays `document-t0-v2`: no schema
change, no migration, no new setting, and nothing re-runs on an existing
store. No extraction, chunking, embedding or normalizer identity changes.
LoCoMo Full-v49 keeps its name with the `resolver_version` pin updated
([LoCoMo §8.2](plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification)).
D22's acceptance curves are keyed by resolver version. `judge_pair`, the
question, the thresholds and the pinned release are unchanged, so
`t4_match_accept` stands; recording the resolution suite under
`resolver-2026.12b` is a paid run outside this change.

**Design.** [Entity identity §3.1.2](plan/designs/entity_identity_and_retrieval_design.md#312-document-local-t0-anchor-d102-amended-by-d167)
and [§3.3.2](plan/designs/entity_identity_and_retrieval_design.md#332-parallel-resolution-commits-a-match-against-its-decision-snapshot-d151),
[registries §3](plan/designs/registries_design.md#3-resolution-cascade--t0t4-block-loose--decide-tight-d17).
**Analysis.** [One entity per document and name](plan/analysis/one_entity_per_document_and_name.md).
**Sequencing.** [Conservative recognition plan, WP-R.8](plan/plans/conservative_recognition.md).

## D172. Same-name pairs: their own merge bar, no hub guard, one order to refuse

**Status:** accepted 2026-12-08, binding when merged.
**Date:** 2026-12-08.
**Amends:** D166 (one merge bar for every pair; the hub guard on every pair;
both record orders asked for every pair; equal spelling candidates ordered by
entity id), D167 (the accepted residual that two same-name parts of one
referent that both passed the hub cap stay separate).

**Context.** D167 creates a new entity whenever recognition is unsure, and
relies on D166's periodic job to merge the duplicates later. Release 0.22.24
was the first to run both, and was measured on LoCoMo `conv-42` (29
documents, ingested on 2026-12-07) and on a private store of 85 documents. The job left most
duplicates in place. On `conv-42` the two speakers ended as 37 and 19 entities
instead of one each: at the end, 827 verdicts between two entities of the
same name said `same`, with a median `p_same` of 0.65, and 1 % reached the
0.80 merge bar. The hub guard recorded 5 refusals, all between entities of
one speaker judged `same` at 0.83 to 0.86, and all between entities the job
had itself built: the six entities in those pairs were the survivors of 72
of the run's 78 merges. Fewer than a quarter of the possible pairs among a
speaker's entities had a verdict at all. On the private store 670 names
were shared by 2,010 entities, and about half of the same-name `same`
verdicts led to no merge (recorded `no_action`, which the evaluation reads
as below 0.80). The identity checks had also become the largest
group of provider calls: 47,853 of 106,876 on the private store (9,709 in the
release before), with every pair asked in both record orders and four pairs
in five ending `different`.

**Decision.** A **same-name pair** is a pair of roots with equal, non-empty
`entities.normalized_name`, the canonical name in the resolver's match form.
Closures' aliases are not compared, and two roots with an empty normalized
name are not a same-name pair.

1. **Its own merge bar.** A same-name pair is merge-worthy when Jev answers
   `same` with `p_same` at or above the new setting
   `same_name_merge_threshold` (starting 0.60). Every other pair keeps
   `merge_threshold` (0.80).
2. **No hub guard.** The hub guard is not applied to a same-name pair. It
   stays for other pairs, and the closure guard stays for every pair.
3. **One order to refuse.** With `ask_both_orders`, the job asks the forward
   order and asks the reverse order only when the forward answer is `same`. A
   merge still needs both orders to answer `same`, with the smaller `p_same`
   at or above the pair's bar. A forward `different` or `insufficient` is the
   verdict, and a forward `different` at or above `different_threshold`
   writes the `pair_different` link.
4. **Equal spellings are ranked oldest first.** Among spelling candidates of
   equal similarity, nomination keeps the oldest roots (`created_at`, then
   entity id) instead of the lowest entity ids. Every root of one name ties
   at the top similarity, and the star rule merges into the oldest root, so
   the order prefers the roots that others merge into. It is a preference,
   not a guarantee (see the consequences).
5. **Nomination sources are unchanged.** The stores did not record `same`
   verdicts and merges per nomination source, so no cut can be justified. The
   design lists the counts the next evaluation captures.

**Why.** The two kinds of pair ask different questions. In a labelled sample
of pairs Jev judged `same` on the private store, same-name pairs at or above
0.60 held 35 right, none wrong and 7 the labeller could not decide, of 42;
the one wrong same-name row was below 0.60. Pairs of different names were
still wrong 3 times in 14 between 0.70 and 0.80. On the public calibration
fixture, none of the 62 constructed pairs of different things sharing a name
was judged `same` in either order, and all 75 same-name pairs at or above
0.60 are correct. 0.60 is above 0.34, the lowest cutoff the 2026-12-03
calibration record passed, which D166 sets as the floor for a default; it is
a provisional starting value that the calibration procedure has not selected.
On `conv-42` the same-name `same` verdicts between two entities of one
speaker that were still separate at the end have a median `p_same` of 0.65
where one side is an entity with one mention that absorbed nothing and 0.69
otherwise, and their stored `p_different` averages 0.01: they show little
doubt between two referents.

The hub guard was designed on the assumption that a fragment spans one
document; recognition joins an existing same-name entity about one time in
five, so fragments of a name that appears in 29 documents grow past the cap
before the job compares them, and then no verdict can merge them. No
calibration record covers the exemption, and the risk is accepted with that
stated: of the fixture's 31 same-name pairs the hub guard would refuse, all
synthetic, the 19 judged `same` in both orders at or above 0.60 are correct
and none of the 11 pairs of two established records sharing a name was judged
`same`; the five refusals on real data were all wrong; and a wrong merge is
reversed by an explicit unmerge.

The second record order exists to protect merges from order sensitivity. A
first answer other than `same` cannot lead to a merge, so its second call can
only decide whether a cannot-link is written.

A verdict on a pair that was waiting when one of its roots was absorbed is
never read again, by design: a merge needs a verdict on the two roots as they
are. Whether the root that was left is compared with the survivor depended on
entity ids, which are random; ranking oldest first makes it likely, because
the survivor is the oldest root of its group.

**Alternatives.** 0.60 for every pair (the sample has 7 wrong rows of 28
between 0.60 and 0.80 for different names); `guarded_merge_accept` as the
lower bar (it is read only above `merge_threshold`, after a guard refused);
a higher `hub_document_cap`, or a stricter bar for same-name hubs (any cap or
bar leaves a name that appears in enough documents split); shared aliases as
"same name" (weaker evidence, and not what was measured); bars by type of
name (needs a classifier; the sample is too small); skipping the reverse
order whenever the forward `p_same` is below the pair's bar (saves little
more, and a stored `same` would then rest on one order whenever a bar is
later lowered); both orders for a cannot-link (keeps the second call for
every pair that ends `different`), or no link from one order (known-different
neighbours would keep their candidate slots); carrying a waiting verdict over
to the survivor (a merge on a verdict about an entity that no longer exists
on its own); queueing again every root whose verdict against a changed
survivor is out of date, comparing every same-name root with every other, or
a larger candidate limit (new machinery or more calls at every check, for a
case not measured yet); cutting spelling nomination (no yield data); merging
entities that have no profile by name (the join by name alone that D167
removed).

**Consequences.** Same-name duplicates merge when Jev says `same` in both
orders at 0.60 or above, however many documents each side spans. Replaying
the calibration fixture's recorded answers with `guarded_merge_accept` unset,
145 pairs can merge under D172 where 112 could before, all labelled `same`
(by score alone, before any guard: 234 and 216). For given answers the order
rule leaves each pair's eligibility unchanged and cuts the fixture's calls
from 1,756 to 1,254; on the private store's stored verdicts it removes 40 %
to 45 % of their calls.

Costs and effects that are accepted:

- More automatic cannot-links rest on one order: 366 on the fixture where
  both orders wrote 346. The 20 added are all on pairs labelled `different`;
  one link, the same under both rules, is on a pair labelled `same`. A link
  keeps a pair out of nomination until either profile changes, also when an
  alias or a linking fact changed without one, which previously led such a
  pair to be asked again.
- More qualifying pairs change the order of merges. A same-name pair that
  qualifies at 0.60 can absorb a root before that root's other-name pair is
  applied; the other entity is then compared with the survivor afresh when
  one of the two nominates the other, and that verdict decides.
- The upgrade's reseed is not free of calls: the new order nominates pairs
  that were never asked (at most ten per root, where more eligible
  candidates tie than the limit keeps), and a merge normally leads to its
  survivor's pairs being asked again.
- Oldest first gives up some comparisons. By spelling, two roots that are
  both younger than the ten oldest of their name are mostly no longer
  compared with each other, where the order by id compared some of them; a
  merge whose only qualifying pair is between two such roots is found only
  through the vector candidates or where a cannot-link freed a slot. Older
  roots of other names that hold the name as an alias take
  slots too.
- A `guarded_merge_accept` set below `merge_threshold` would merge two large
  same-name groups on a `p_same` between the two bars. The setting is unset.
  The record that sets it counts a pair as accepted only at or above both
  the pair's own bar and the value, and reports how many accepted pairs are
  of this kind; no separate minimum is set for them.

What stays split: entities without a published profile, which the job never
compares; same-name pairs below 0.60 or `insufficient`, until a profile
changes; and, where more than eleven roots share a name, a younger root that
did not qualify against the oldest root is compared with the grown survivor
again only when its own profile changes or the survivor's candidates reach
it (stated in the design as a boundary, with no mechanism added). For pairs
of different names the bar and both guards are unchanged; which of them are
compared, and in which order they merge, can change as described above.

**Identity and reuse boundaries (Rule 4).** `IDENTITY_CONVERGENCE_VERSION`
becomes `identity-convergence-2026.12b` and `same_name_merge_threshold` joins
the convergence generation, so setup reseeds every profiled root once. The
verdict key, the state fingerprint (which contains `ask_both_orders`), the
question version and the pinned Jev release are unchanged, so no stored
verdict is asked again because of this decision: a nominated pair whose
stored verdict has a matching key and decision state costs **no provider
call**, and its outcome follows the ordinary rules (the star rule, the
closure guard and a pending evidence withdrawal still apply). Calls are made
for pairs that were never asked, for pairs whose aliases or linking facts
changed since their verdict, and for pairs of a root whose profile a merge
changed. A stored verdict whose pair is not nominated is not read. No table, column, index or
migration. LoCoMo Full-v49 keeps its name and pins the new threshold under
the one stated exception that also covers D171's pin (no Full-v49 result is
published; the protocol fingerprint hashes the identity pins, so a run
recorded with the earlier pins cannot be continued, and the current
checkout does not load a run that settled under the earlier generation).
No extraction,
chunking, embedding, normalizer or resolver identity changes; the only new
work is the merges themselves and the survivor refresh each merge already
causes.

**Design.** [Periodic identity convergence §2](plan/designs/periodic_identity_convergence_design.md#2-vocabulary),
[§5](plan/designs/periodic_identity_convergence_design.md#5-nomination),
[§7.2](plan/designs/periodic_identity_convergence_design.md#72-question),
[§8.1](plan/designs/periodic_identity_convergence_design.md#81-outcomes),
[§8.2](plan/designs/periodic_identity_convergence_design.md#82-merges-direct-one-step-at-a-time-guarded),
[§11](plan/designs/periodic_identity_convergence_design.md#11-calibration-d22);
[entity identity §3.3.1](plan/designs/entity_identity_and_retrieval_design.md#331-profile-publication-queues-identity-convergence-d166);
[LoCoMo §5.1 and §8.2](plan/designs/locomo_benchmark_design.md#51-identity-settlement-d166).
**Analysis.** [Same-name merge bar](plan/analysis/same_name_merge_bar.md).
**Sequencing.** [Periodic identity convergence plan, slice 8](plan/plans/periodic_identity_convergence.md#8-same-name-merge-bar-hub-guard-exemption-and-one-order-refusal-d172).

## D173. A forgotten document leaves nothing a storage capture must match

**Date.** 2026-12-08. **Amends.** [D152](#d152-engine-owned-storage-capture-consumes-complete-provider-evidence).
**Design.** [Storage capture §4.1](plan/designs/storage_capture_consumer_design.md#41-a-capture-during-and-after-a-forget).
**Analysis.** [Storage capture during and after a forget](plan/analysis/storage_capture_after_forget_20261208.md).

**Context.** A forget (D159) retires the `content_objects` row of an original
that no surviving version uses: it sets `purged_at` and rewrites the locator
to `forgotten/<content hash>`, under which nothing is stored. The capture's
reference catalog read that row as a required reference to a stored object,
so every capture of a deployment with a completed forget refused with
`capture_native_reference_unmatched`. The capture test had only modelled a
soft-deleted document. Reading what a forget leaves for every other catalog
seed found one more gap. When a sweep's object delete fails and waits for its
retry, the document's objects are stored with no row, and three
engine-written artifact keys were missing from the grammar that classifies
such objects.

**Decision.**

1. A retired original is not a reference. The catalog seeds a raw original
   unless its row is retired and no surviving version uses its content, which
   is the sweep's own condition for retiring a row. A retired row that a
   surviving version still uses is a lost original and still refuses the
   capture.
2. An object that a sweep has not deleted yet is classified by the writer
   grammar like any other object that no row names: observed, in no
   component. The grammar names every file the engine writes under a
   version's artifact prefix, which adds the structure sidecar, its location
   before D79 and the supplied reference body.
3. A capture tells its receiver nothing about a forget. A committed ingest
   outcome of the forgotten version stays a terminal member, unchanged.

**Alternatives.** *Seed the retired row as a non-required reference.*
Rejected: nothing can ever match it. *Delete the row in the sweep.* Rejected:
a later ingest of the same bytes locks that row, which decides its race with
the sweep. *Let a capture skip unmatched references or unknown keys.*
Rejected: a lost object would be measured as zero. *Subtract the keys that
the forget record lists.* Rejected: it couples the capture to the sweep's
bookkeeping; the capture reads from `forgets` only whether a document has a
record. *Skip every row whose `purged_at` is set.* Rejected: data upgraded
from the earlier forget (D74) can hold a retired row that an archived
document still uses, and that loss must not pass.

**Consequences.** A deployment that has forgotten documents is captured. A
row that is not retired and whose object is missing still refuses the
capture, and so does a store item whose key the grammar does not name. A
capture can still be unavailable when a sweep deletes objects in the minutes
after its cut, because the consumer reads object names and manifest bodies
from the stores after the cut; the next cut is taken (design §6). K is
outside this decision: no shipped composition runs a K worker, and what a
forget would leave of a K row or transcript refuses the capture. No native
class is added or renamed. The profile's digests change with the source digest, as
for every release. The installed catalog function changes, pins `forgets`
with its other relations, and is reinstalled with the release. No wire
contract, member kind or digest domain changes. No reuse key, component
version or ingestion identity changes (CLAUDE.md Rule 4).

## D174. Surface document provenance to entity recognition, identity convergence, and fact adjudication

> **Amended in part by [D176](#d176-remove-t3-auto-accept-in-entity-recognition-decision-api-only-matching) (2026-12-09).**
> After D174's paid D22 calibration caught a cross-container T3 canary bypass,
> D176 removes T3 auto-accept (`t3_accept` / `t3_match`), keeps T3 strictly for
> candidate ranking, and advances `RESOLVER_VERSION` from the unqualified
> `resolver-2026.12c` to `resolver-2026.12d`. Everything else in D174 stands.

> **Superseded in part by [D175](#d175-decision-api-only-adjudication) (2026-12-08).**
> Because D175 removes the generative fact-adjudication prompt engine and
> `fallback_to_prompt` before D174 implementation:
> - `fact-prompt-v2` and dual-engine fact-prompt wording / `snapshot_hash()`
>   prompt-mode clauses below are removed; fact adjudication advances only
>   `PROMPT_RENDERER_VERSION = concise-handles-3` and
>   `JEV_ADJUDICATOR_VERSION = jev-adjudicator-2026.12a:choice-match-4`.
> - OpenRouter chat debug-capture suppression (`adapters/openrouter.py`
>   `_capture_invalid_completion` / `_capture_accounting_failure`) is no longer
>   required for fact adjudication, T4 recognition, or D166 convergence because
>   all three provenance-carrying stages run exclusively on `SystemOnePort`
>   (`TypeSafeSystemOneClient` and optional `OpenAIDecisionsClient`), neither of
>   which calls `OpenRouterModelProvider`.
> - D174's content-free provider and validation diagnostics contract remains
>   binding in full and explicitly covers `TypeSafeSystemOneClient`,
>   `OpenAIDecisionsClient`, `FactAdjudicator`, exception chains (capturing
>   typed status/error fields inside `except` and raising the sanitized
>   exception **outside** the `except` block so Python attaches **neither**
>   `__cause__` **nor** `__context__`), logs, `processing_state.last_error`,
>   and trusted `cost_ledger.model_name` validation against the
>   requested/configured route model (`jev_served_as_requested` / strict
>   `typesafe/jev-*` family grammar on `TypeSafeSystemOneClient`; exact or
>   dated `backup_model` on `OpenAIDecisionsClient`), while carrying a typed
>   `model_unknown` / error-code attribute on `ProviderCallError` (populated
>   before redaction) so D166/D167 `jev_model_unknown` 400/404 classification
>   stays exact.
> Everything else in D174 stands.

**Date.** 2026-12-08.
**Amends.** [D156](#d156-caller-tags-on-documents-filter-every-grain-through-their-documents) (item 3),
[D166](#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log),
[D167](#d167-conservative-recognition-split-early-merge-late),
[D121](#d121-present-concise-evidence-while-retaining-full-database-validation),
and [D126](#d126-configurable-system-one-jev-fact-adjudication-engine).
**Design.** [Entity identity §3.2–§3.4, §9, §11](plan/designs/entity_identity_and_retrieval_design.md#32-same-lemma-two-idsor-one-confidently-selected-candidate);
[periodic identity convergence §6, §7.1–§7.2, §11–§15](plan/designs/periodic_identity_convergence_design.md#71-state);
[concise adjudication inputs](plan/designs/concise_adjudication_inputs_design.md);
[Jev fact adjudication §3, §5, §7](plan/designs/jev_adjudication_design.md#3-state-construction-and-question-design);
[document tags §2, §3.4](plan/designs/document_tags_design.md#34-tags-never-enter-ingestion-reuse-keys-tag-writes-cause-no-processing-amended-by-d174);
[registries](plan/designs/registries_design.md);
[LoCoMo §8.2](plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification).
**Analysis.** [Source metadata in adjudication](plan/analysis/source_metadata_in_adjudication.md).

**Context.** PostgreSQL already stores rich document provenance across
`documents` (`source_kind`, `source_ref`, `source_uri`, `title`),
`document_metadata` (`source_path`, `file_name`, `title`), `document_people`
(`role = 'author'`), and `document_tags`/`tags`, yet model-decided identity and
adjudication stages barely see it: T4 entity recognition receives zero document
metadata on either the mention or its candidates; D166 identity convergence
passes only `{claim, document: title, date}`; and D121/D126 fact adjudication
passes bare source handles `[{"handle": "S1"}, ...]`. When one deployment
ingests multiple repositories or containers (for example
`repo-a:design/decisions.md` and `repo-b:design/decisions.md`, tagged
`project:repo-a` and `project:repo-b`), both files share basename `decisions.md`
and fallback title `decisions`, so local or project-scoped referents (`D12`,
`API`, `worker`) cannot be reliably distinguished during recognition, merging,
or fact adjudication.

**Decision.**

1. **One canonical, bounded document provenance shape.** All three downstream
   stages load and format document provenance through one shared helper for
   non-tombstoned lineages (`documents.deleted_at IS NULL`) and non-tombstoned
   versions (`document_versions.deleted_at IS NULL`), with deterministic
   ordering, control-character collapsing, URL sanitization, strict per-field
   and per-request caps, and omission of empty optional fields:
   - `source_kind`: `documents.source_kind` (max 64 chars).
   - `title`: first non-blank of `(document_metadata.title, documents.title)`
     (max 200 chars; omitted when absent).
   - `location`: first non-blank of (a) `document_metadata.source_path`, (b)
     `documents.source_ref` **only when `documents.source_kind != 'upload'`**
     (one-shot uploads store a 64-char SHA-256 `content_hash` in `source_ref`),
     (c) `documents.source_uri`, (d) `document_metadata.file_name`, with
     **URL sanitization** (if `<scheme>://` authority **or** scheme-relative
     `//<authority>` prefix, strip userinfo, query string, and fragment before
     clipping), max 256 chars; omitted when absent.
   - `tags`: distinct `tags.name` rows for `doc_id` from `document_tags`,
     sorted by `(lower(name), name)`, capped at 16 (each max 128 chars; omitted
     when empty).
   - `authors`: distinct formatted strings from `document_people`
     (`role = 'author'`) on the resolved carrying version, ordered by
     `ordinal ASC` (`"{display_name} <{address}>"` when both are non-blank and
     distinct, else whichever is present), capped at 5 (each max 128 chars;
     omitted when empty).
   **Visible carrying version.** For each claim, version-level metadata
   (`document_metadata`, `document_people`) resolves from its origin chunk
   (`chunks.version_id`) when that version is live and visible
   (`document_versions.deleted_at IS NULL`, ready current representation), else
   a deterministically selected eligible carrying occurrence in `chunk_claims`
   (`document_versions.deleted_at IS NULL`, ready current representation,
   ordered by `version_no DESC, version_id DESC LIMIT 1`). Never fall back to
   `documents.current_version_id` when a lineage or version is tombstoned.
   **Aggregate per-request provenance budget.** Total provenance string chars
   per request are capped at **4,000** in T4 (`mention.source` prioritized
   first, then `C1`, `C2`, …), **4,000** in D166 (**2,000 per side** for
   forward/reverse swap symmetry), and **8,000** in fact adjudication (incoming
   assertion's source prioritized first, then `S1`, `S2`, …). When exceeded,
   fields trim deterministically from lowest-priority sources backward without
   dropping any candidate, claim, or `S`-handle: (1) drop `authors`, (2) trim
   `tags` from the tail to empty, (3) drop `title`, (4) drop `location`, and
   (5) if still above budget (for example at `blocking_limit = 21` in T4 or
   extreme source counts in fact adjudication), drop `source_kind`, then `date`
   and trailing candidate `sources[]` entries in T4 (preserving
   `mention.source` first and never dropping any candidate itself) so total
   provenance is strictly within budget for every valid limit.
2. **Surface `document_people` authors; exclude `ingest_principals`; enforce
   content-free diagnostics.** `document_people` (`role = 'author'`) is
   human-readable content provenance already erased by D159 document forget.
   `ingest_principals` (`kind` and `external_ref`) is **never** surfaced to any
   model-decided stage: `external_ref` is opaque, erasable caller PII (D101),
   automated syncs use `api_credential`/`service`, and principal deletion does
   not run `_CLEAR_APPLICATION_INPUTS` on `fact_applications.prepared`.
   Outbound provenance follows each stage's configured provider retention
   policy (System One route/ZDR including account-level Safety Retention
   settings, optional `openai_decisions` backup, or `ModelProviderPort` in
   prompt/fallback mode). Provider error exceptions, validation/translation
   errors, exception chains, warning logs, and persisted
   `processing_state.last_error` must be **content-free** (status code, typed
   error code, field name/expected constraint, route, and provider request ID
   only — never raw HTTP response bodies or rejected provider output values;
   in-memory `jev_model_unknown` classification runs before redaction), so an
   upstream error or invalid HTTP 200 answer echoing document B's metadata
   while processing document A never persists B's data outside forget
   ownership. OpenRouter's opt-in debug capture (`adapters/openrouter.py`)
   writes raw completion content and full responses on accounting failure
   outside D159's sweep, so it must **suppress writing raw completion/response
   artifacts** (or redact all response content) on provenance-carrying
   adjudication calls.
3. **Three model-decided stages updated; E2 extraction unchanged.**
   - **T4 entity recognition (`recognition_question.py`, `resolver.py`):**
     adds `mention.source` (with `date` from `claim.asserted_at`) and, for each
     selectable candidate, up to 3 distinct live, unarchived source documents
     (`candidates[].sources`, ordered by salient-fact rank, tie-broken by
     `doc_id`; when multiple salient facts of a candidate cite one `doc_id`,
     the highest-ranked salient fact's first eligible supporting `claim_id`
     supplies `date` and carrying version; loaded in one batched query only
     when T4 runs; no duplicated claim text). T4 instructions frame all
     provenance fields as untrusted data and state that distinct repositories,
     projects, workspaces or containers weigh against identity for
     local/project-scoped names, whereas different files, folders, document
     kinds or authors within the same project commonly refer to the same
     entity; shared people, external organizations, shared tools or explicitly
     cross-referenced items may match across projects; and sharing a project,
     folder or tag is never proof of identity. `request.state` is never
     persisted in `resolution_decisions.features`. T3
     (`entity-profile-v3:dated-history`) is unchanged.
   - **D166/D172 periodic identity convergence (`identity_convergence.py`):**
     replaces `{claim, document, date}` in `entity_a.sources[]` /
     `entity_b.sources[]` with `{claim, source_kind, title, location, tags,
     authors, date}` (respecting `min(field_cap, max_chars_per_text)` and the
     2,000-char-per-side budget), updates `identity_question()` instructions
     with the same container-scoped provenance and untrusted-data framing, and
     keeps `sources[]` as ask-time context outside `decision_state_hash`.
     Separates the lightweight `_fact_sources` / `_awaiting_withdrawal`
     eligibility check (used on cache hits and inside `_merge_pair`'s exclusive
     identity-epoch lock) from full provenance hydration, which runs **only for
     cache-miss pairs (`to_ask`)** about to be sent to Jev.
   - **D118/D121/D126 fact and observation adjudication
     (`fact_application_inputs.py`, `concise_adjudication.py`,
     `fact_adjudication.py`):** populates each `S`-handle in
     `presentation["sources"]` once per distinct live `doc_id` with
     `{handle, source_kind, title, location, tags, authors}` (lineage-level
     fields `source_kind` and non-empty `tags` are eligible for emission on
     live lineages subject to the aggregate provenance budget; version-level
     fields are omitted whenever any attached claim for that `doc_id` lacks an
     eligible live carrier — including when zero attached claims resolve to
     one — or whenever multiple live carrying versions disagree on that field;
     tombstoned lineages emit bare `{"handle": "S<n>"}` during D159's
     hide-to-sweep interval), and updates both the Jev `match` and generative
     prompt instructions to use `sources` as untrusted context. Durable
     `adjudicator_version` and `active_flush_version()` stay unchanged; only
     the attempt contract (`PROMPT_RENDERER_VERSION`, `JEV_ADJUDICATOR_VERSION`,
     prompt question identity) advances inside `snapshot_hash()`, which both
     `prepare()` and `apply()` compute over the **budgeted** provenance
     projection. Applied receipts, reused claims, queued flush work, and
     pending heads remain compatible. D174 requires **quiescent worker
     replacement** at rollout (stop old fact workers before starting new ones);
     if old and new workers briefly overlap on one head, CAS protects committed
     facts while repeated attempt replacement (`prepare()` / publish loss
     retry) can occur until only one worker version remains. `drain()` caps
     consecutive hash-driven retries — covering **both** publish losses before
     `apply()` and `apply()` hash mismatches — at **3 per head per delivery**,
     deferring via `defer_fact_stream` (preserving attempt identity and retry
     allowance on ordinary deliveries, including the final ordinary delivery,
     up to the work ledger's existing `smallint` ceiling `max_attempts = 32767`,
     where `attempts = max_attempts = 32767` cannot be claimed again — an
     existing ledger-wide deferral ceiling outside D174). D159 forget's `_CLEAR_APPLICATION_INPUTS` scrubs
     `prepared` automatically with no new forget SQL.
   - **E2 extraction (`workers/e2.py`, `workers/e1.py`) — deliberate non-goal:**
     `_header_text`, `_undated_header_facts`, `extraction_input_hash`,
     `reuse_identity_hash`, `E2_EXTRACTOR_VERSION`, and the D32 grounding union
     are unchanged. Adding `source_path`, `source_ref`, or `tags` to E2 would
     violate D56/D156, hit Rule 4 Known Gap #5 (re-extracting unchanged chunks
     and shifting `text_origin_at`), and pollute D32 Layer-2 grounding with
     connector identifiers.
4. **D156 amendment and tag mutability.** Tags are read as ambient provenance
   context when T4, D166 (on cache misses), or fact adjudication runs, but
   still never enter E0/E1/E2 reuse keys or D166's `decision_state_hash`. Tag
   writes still create no version, enqueue zero background jobs, and never
   re-run completed recognitions, cached `identity_pair_verdicts`, or
   already-applied facts (for an unapplied in-flight fact attempt, both
   `prepare()` and `apply()` compute `snapshot_hash()` over the **budgeted**
   provenance projection, and the cutoff is that provenance read inside
   `apply()`'s final locked `application_snapshot()`: a visible tag change to
   the final budgeted provenance projection triggers a hash-driven retry,
   capped at 3 consecutive retries per head per delivery across publish losses
   and `apply()` mismatches before deferring via `defer_fact_stream`; tag
   edits leave `input_hash` unchanged whenever the entire final budgeted
   provenance projection is unchanged, such as description-only edits).
5. **Mandatory D22 calibration before shipping thresholded stages.** Fresh
   calibration records in `benchmarks/d167.md` (`recognition-t4-2026.12b`) and
   `benchmarks/d166.md` (`identity-pair-2026.12a`, `identity-state-2026.12a`),
   extended with four provenance strata — (a) same-container,
   different-file/path/kind positives, (b) cross-container same-name hard
   negatives (measured through production routing including T3; because
   same-lemma negatives are hard canaries in D22, any measured cross-container
   T3 bypass fails D22's pooled zero-canary gate and **blocks release** of
   D174's T4 threshold until T3 is adjusted or D22's pooled gate itself is
   amended by a reviewed design decision), (c) cross-container same-referent
   positives, and (d) same-container same-name hard negatives — are required
   to set `t4_match_accept`, `same_name_merge_threshold`, `merge_threshold`,
   `different_threshold`, `ask_both_orders`, and (if passing)
   `guarded_merge_accept`.

**Alternatives.** *Send `source_path`, `source_ref`, `source_uri`, and
`file_name` separately.* Rejected: duplicates paths and leaks opaque upload
SHA-256 digests and Drive IDs into prompts. *Surface `ingest_principals`.*
Rejected: opaque erasable PII, false human attribution for `api_credential`,
and principal deletion does not scrub `fact_applications.prepared`. *Bump
durable `adjudicator_version` and `active_flush_version()` for fact
adjudication.* Rejected: strands queued flush units and pending heads, and
breaks receipt reuse for carried `claim_id`s across versions; versioning only
the attempt contract inside `snapshot_hash()` isolates pre-cut and post-cut
attempts cleanly with no schema migration or receipt re-keying, relying on
standard quiescent worker replacement. *Include provenance/tags in D166
`decision_state_hash` and queue checks on tag writes.* Rejected: breaks D166
§6 cache lookup without state rebuild and turns tag edits or renames into
deployment-wide paid re-asks. *Add `source_path`/`tags` to E2 `_header_text`.*
Rejected: breaks D56/D140/D156 reuse and pollutes D32 grounding.

**Consequences and stated boundaries.** Cross-container homonyms (`D12`, `API`,
`worker` across repositories) become distinguishable at recognition,
convergence, and fact adjudication with no schema migration, zero stranded
fact work, and zero E0/E1/E2 re-extraction or re-embedding. Stated bounded
residuals (no speculative machinery added):
- Post-hoc tag edits (`update_document_tags`, `update_tag`, `delete_tag`) do
  not invalidate cached `identity_pair_verdicts` or re-run settled T4/fact
  decisions; for D166, a reseed with the same verdict key still reuses cached
  answers, so updated tags reach Jev for a pair only on a later cache miss
  (profile, alias, linking-fact, or verdict-key change).
- D134 same-byte renames append only to `document_names` and do not update
  `document_metadata` or `documents.title`, so they remain invisible even on a
  fresh ask until a new version writes new `document_metadata`.
- T3 (`entity-profile-v3:dated-history`) remains text-only, so a sole
  candidate with nearly identical wording (`cosine >= t3_accept`) from another
  container can still accept without reaching T4 (measured and reported in D22
  pooled results).
- In fact adjudication, `S`-handles are lineage-grained (`doc_id`), so when a
  snapshot spans multiple live carrying versions of one lineage with
  conflicting version-level metadata, those conflicting version-level fields
  are omitted rather than misattributed.
- Multi-repository callers get the full benefit when supplying stable
  container-qualified `source_ref` (and optional container-qualified
  `source_path`) plus registered lineage tags at ingest time.

**Identity and reuse boundaries (Rule 4).**
- **Changed versions:**
  - Recognition: `RECOGNITION_QUESTION_VERSION = recognition-t4-2026.12b`,
    `RESOLVER_VERSION = resolver-2026.12c` (newly recognized mentions only;
    existing `resolution_decisions` and `document-t0-v2` bindings are not
    rewritten).
  - Identity convergence: `IDENTITY_STATE_RENDERER_VERSION =
    identity-state-2026.12a`, `IDENTITY_PAIR_QUESTION_VERSION =
    identity-pair-2026.12a`, `IDENTITY_CONVERGENCE_VERSION =
    identity-convergence-2026.12c`. **Declared one-time paid re-key:** setup
    reseeds every profiled root once and every nominated pair is asked once
    under the provenance-bearing state and question (no pre-D174 blind verdict
    is silently reused).
  - Fact adjudication (attempt-only): `PROMPT_RENDERER_VERSION =
    concise-handles-3`, `JEV_ADJUDICATOR_VERSION =
    jev-adjudicator-2026.12a:choice-match-4`, and prompt question identity
    `fact-prompt-v2` (all inside `snapshot_hash()`). Durable
    `RELATION_APPLICATION_VERSION*`, `OBSERVATION_APPLICATION_VERSION*`, and
    `active_flush_version()` are **unchanged**; already-applied facts are not
    re-adjudicated and pending/queued work drains cleanly.
- **Unchanged (zero paid re-work):** `E0_CONVERT_VERSION`,
  `E0_STRUCTURE_VERSION`, `BLOCKIZER_VERSION`, `CHUNKER_VERSION`,
  `REUSE_IDENTITY_VERSION`, `EXTRACTION_ELIGIBILITY_POLICY_VERSION`,
  `E2_EXTRACTOR_VERSION`, `REFERENCE_POLICY_VERSION`,
  `EMBEDDING_INPUT_POLICY_VERSION`, `E1_EMBED_VERSION`,
  `E3_NORMALIZER_VERSION`, `ENTITY_INPUT_POLICY`
  (`entity-profile-v3:dated-history`), `document_binding_generation`
  (`document-t0-v2`), `RELATION_APPLICATION_VERSION*`,
  `OBSERVATION_APPLICATION_VERSION*`, and `active_flush_version()`. No table,
  column, index, or migration. LoCoMo Full-v49 stays frozen at D171/D172
  (including `concise-handles-2` and the fact flush component); D174 defines a
  new protocol identity when qualified.

## D175. Decision-API-only adjudication

**Date.** 2026-12-08.
**Status.** Accepted (owner-approved scope; design-only PR — implementation follows).
**Supersedes in part.** [D43](#d43-two-canonical-layers--typed-relations-for-the-graph-an-untyped-entity-anchored-observation-layer-for-non-graph-facts-supersession-by-entity-blocking--adjudication),
[D120](#d120-clear-processing-prompts-preserve-the-assertion-being-made),
[D126](#d126-configurable-system-one-jev-fact-adjudication-engine),
[D128](#d128-glm-ingest-variant-of-the-v38-locomo-protocol),
and [D174](#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication).
**Amends.** [D118](#d118-immutable-claims-mutable-facts-one-world-time-window),
[D121](#d121-present-concise-evidence-while-retaining-full-database-validation),
[D140](#d140-declared-effective-periods-section-keys-and-version-aware-references),
[D167](#d167-conservative-recognition-split-early-merge-late),
and [D170](#d170-metered-conversion-by-url-proves-what-it-read-and-runs-paid-requests-only-against-pre-issued-slots).
**Design.** [System One fact adjudication](plan/designs/jev_adjudication_design.md);
[concise adjudication inputs](plan/designs/concise_adjudication_inputs_design.md);
[mutable fact windows](plan/designs/mutable_fact_windows_design.md);
[processing prompt clarity](plan/designs/processing_prompt_clarity_design.md);
[effective time §8.2](plan/designs/effective_time_and_section_references_design.md#82-adjudication-input-and-window-review);
[entity identity §3.2](plan/designs/entity_identity_and_retrieval_design.md#32-same-lemma-two-idsor-one-confidently-selected-candidate);
[LoCoMo §2, §8.2](plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification);
[observations](plan/designs/observations_design.md);
[observation rank embedding cache pointer](plan/designs/observation_rank_embedding_cache_design.md).
**Analysis.** [Decision-API-only adjudication](plan/analysis/decision_api_only_adjudication.md).

**Context.** All three model-decided classification stages in RememberStack
already run on the Decision API (`SystemOnePort`): T4 entity recognition
(D167), periodic identity convergence (D166/D172), and fact/observation
adjudication (D126, default since 2026-11-25). Both the published 94.09% Nov 16,
2026 LoCoMo run and Full-v49 were configured to run Jev exclusively with
`fallback_to_prompt=false`. Yet the codebase still carried two dormant
generative LLM decision paths: `FactAdjudicator`'s `engine="prompt"` and
`fallback_to_prompt` machinery, and the retired `ObservationAdjudicator`
pair-verdict ladder (`observation_adjudication.py`, `eval/contradiction.py`).
Maintaining those paths forced D174 to carry dual-engine prompt versioning
(`fact-prompt-v2`), dual ZDR checks, and OpenRouter chat debug-capture
suppression, while `src/tests/conftest.py` kept pinning the test suite onto the
retired `prompt` engine. Pre-launch, outright deletion without deprecation
shims is cleaner and safer.

**Decision.**

1. **Keep the Decision API (`SystemOnePort`) primary and availability backup.**
   - `TypeSafeSystemOneClient` (`adapters/typesafe.py`) remains the primary Jev
     client across OpenRouter `/systemone` (default, ZDR-capable) and direct
     TypeSafe routes.
   - `OpenAIDecisionsClient` (`adapters/openai_decisions.py`) and
     `AvailabilityFallbackSystemOne` (`adapters/systemone.py`) remain the
     opt-in Decision API availability backup
     (`REMEMBERSTACK_TYPESAFE_BACKUP=openai_decisions`) for fact adjudication
     only (still refused under ZDR or provider-cost tariffs, and never used for
     T4 recognition or D166 convergence). When `backup == "openai_decisions"`,
     `OpenAIDecisionsSettings` (including HTTPS `base_url`, custom-endpoint
     `pricing_multiplier`, and non-blank native API key) is validated at
     profile build via `validate_systemone_routing` so readiness can never
     advertise an enabled backup whose credential is missing or invalid.
   - All non-decision generative LLM stages (E0 structure fallback, skeleton
     check, roles, summaries, vision/image description; E2 Selection and
     Claimify; E3 normalization; D140 §8.2 post-hoc `FactWindowReviewer`; query
     answering; knowledge compilation) remain untouched on `ModelProviderPort`.
   - PostgreSQL tables `observation_adjudications` and `relation_adjudications`
     stay untouched (they are the live append-only audit tables written by
     `FactAdjudicator`, `FactWindowReviewer`, `LifecycleCatalog`, and
     `ReviewQueue`).
2. **Delete `FactAdjudicator`'s generative LLM path outright (no compat flags).**
   - Remove `_FACT_PROMPT`, `_IN_FORCE_GUIDANCE`, `render_fact_prompt()`,
     `_adjudicate_prompt()`, and `core/concise_adjudication.py:translator_rejection_note()`.
   - Remove `model`, `engine`, and `fallback_to_prompt` from
     `FactAdjudicationSettings` (and their env vars `REMEMBERSTACK_FACT_MODEL`,
     `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE`, `REMEMBERSTACK_FACT_ENGINE`,
     `REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT`,
     `REMEMBERSTACK_TYPESAFE_FALLBACK_TO_PROMPT`), leaving only
     `confidence_floor: float = 0.75` (`env_prefix="REMEMBERSTACK_FACT_"`,
     `extra="ignore"`). Remove the orphaned `TypeSafeSettings.fallback_to_prompt`
     field (`adapters/typesafe.py`). Remove the three deleted env passthroughs
     from `compose.yaml`.
   - Remove `model_provider: ModelProviderPort` from `FactAdjudicator.__init__`
     and make `systemone_provider: SystemOnePort` required (fail closed if
     missing/`None`, matching D166/D167). Preserve both empty-candidate
     zero-network short-circuits (`_sole_new_fact` in `prepare()` for undated
     claims and `_jev_new_fact()` in `_adjudicate_jev()` for single-interval
     periodised claims). `ProviderCallError` propagates directly to the worker
     boundary for single metering and retry/DLQ.
   - In `profiles/selfhost.py`, unconditionally run `validate_systemone_routing`
     (including `OpenAIDecisionsSettings` validation when `backup == "openai_decisions"`)
     and the tariff backup check at profile build; remove the OpenRouter
     `fallback_to_prompt` ZDR check and `_checked_fact_settings()`;
     unconditionally wire `_jev_systemone_provider()` and `_model_bindings()`.
   - Remove `FACT_ENGINE_TEST_PIN` and `pin_prompt_fact_engine` from
     `src/tests/conftest.py` so tests exercise `SystemOnePort` directly while
     preserving full `CLAUDE.md` Rule 4 reuse and text-origin proofs
     (`test_reuse_lifecycle.py`, `test_d140_text_origin_pg.py`), retiring
     prompt-retry assertions in `test_fact_rejection_retry.py` (keeping
     provider-error non-retry and single-CAS proofs), and updating D66 operator
     docs (`models`, `configuration`, `facts`, `upgrades`) in the
     implementation PR.
   - Decouple D140 §8.2 `FactWindowReviewer` (`spine/fact_window_review.py`)
     from `FactAdjudicationSettings.model` onto `E3Settings.normalize_model`
     (`REMEMBERSTACK_E3_NORMALIZE_MODEL`, default `openai/gpt-6-luna`),
     inheriting the deployment's chat provider and ZDR routing, keeping
     `FactAdjudicationSettings.confidence_floor` and successful
     `tier="fact_adjudication"` metering, preserving cached answers in
     `fact_window_review_attempts` via their existing `digest`, and removing
     duplicate failed-usage metering from `FactWindowReviewer._infer()` so
     propagated `ProviderCallError`s are metered once at `workers/base.py`.
3. **Delete retired `ObservationAdjudicator` and its legacy callers.**
   - Delete `src/rememberstack/spine/observation_adjudication.py`
     (`ObservationAdjudicator`, `OBSERVATION_ADJUDICATOR_VERSION`, `_date_text`,
     `_VERDICT_PROMPT`, `_ladder`) and remove its exports from
     `src/rememberstack/spine/__init__.py`.
   - Delete `src/rememberstack/eval/contradiction.py` and remove its lazy
     exports from `src/rememberstack/eval/__init__.py`, explicitly superseding
     D43's legacy bare-pair contradiction eval gate (live adjudication is
     qualified by `FactAdjudicator` / `apply_fact_decision` unit and PostgreSQL
     integration tests, D120 assertion-preservation scenarios, and LoCoMo
     regression benchmarks).
   - Delete dead companions `ObservationOutcome` / `ObservationVerdict`
     (`model/adjudication.py`, `model/__init__.py`) and orphaned
     `RankEmbedCache` (`spine/rank_embed_cache.py`,
     `tests/spine/test_rank_embed_cache.py`).
   - Delete the dead `_date_text` unit test in
     `tests/spine/test_canonical_bounds_sql.py` (keep all SQL `canonical_bounds`
     tests) and the legacy `run_contradiction_suite` test in
     `tests/spine/test_observation_adjudication.py` (keep the live D118
     `WriterCase` tests).
   - `SupersessionAdjudicator` / `PipelineStage.ADJUDICATE_SUPERSESSION`
     (`spine/supersession.py`, zero LLM calls, carries live follow-up work and
     Full-v49 stage pins) stays out of scope and untouched.
4. **Preserve durable Jev keys and harden/simplify D174.**
   - Delete the prompt-mode durable version strings
     (`RELATION_APPLICATION_VERSION` / `OBSERVATION_APPLICATION_VERSION`
     `2026.09d:...`) and `fact-prompt-v1`/`fact-prompt-v2`. Keep
     `RELATION_APPLICATION_VERSION_JEV = "relation-adjudicator-2026.09a:jev-choice-match-3"`
     and `OBSERVATION_APPLICATION_VERSION_JEV = "obs-adjudicator-2026.09a:jev-choice-match-3"`
     unchanged; point `FACT_FLUSH_VERSION` / `OBS_FLUSH_VERSION` and
     parameterless `active_adjudicator_versions()`, `active_question_identity()`,
     and `active_flush_version()` (including `FactApplicationCatalog.admit_head()`
     in `fact_applications.py:506`) at those exact Jev strings.
   - Simplify `snapshot_hash(*, snapshot: Mapping[str, Any], question_identity: str)`
     to drop `engine` and the legacy `"fact-prompt-v1"` branch, requiring
     `question_identity` explicitly (avoiding a circular import from
     `fact_adjudication.py`) while retaining
     `f"{PROMPT_RENDERER_VERSION}:jev:{question_identity}"` so already-applied
     Jev receipts, reused claims, and Jev fingerprints stay 100% compatible with
     zero schema migration.
   - Reconcile D174 before implementation: drop `fact-prompt-v2` and OpenRouter
     chat debug-capture suppression (neither `TypeSafeSystemOneClient` nor
     `OpenAIDecisionsClient` calls `OpenRouterModelProvider`); explicitly cover
     `TypeSafeSystemOneClient`, `OpenAIDecisionsClient`, `FactAdjudicator`,
     sanitized exception chains (capturing typed status/error fields inside
     `except` and raising the sanitized exception **outside** the `except`
     block so Python attaches **neither** `__cause__` **nor** `__context__`),
     logs, `processing_state.last_error`, and trusted `cost_ledger.model_name`
     validation against the requested/configured route model
     (`jev_served_as_requested` / strict `typesafe/jev-*` family grammar on
     `TypeSafeSystemOneClient`; exact or dated `backup_model` on
     `OpenAIDecisionsClient`) under D174's content-free diagnostics contract
     while carrying a typed `model_unknown` / error-code attribute on
     `ProviderCallError` (populated before redaction) so D166/D167
     `jev_model_unknown` classification remains exact.

**Alternatives.** *Keep `engine="prompt"` / `fallback_to_prompt` behind a
deprecation flag.* Rejected: pre-launch, production targets Jev exclusively,
and keeping it saddles D174 with dual prompts and OpenRouter capture
suppression. *Add dual-digest or re-admission machinery for in-flight managed
v4 admissions across the D170 digest change.* Rejected (YAGNI): pre-launch,
quiescent cutover (draining in-flight managed v4 admissions before worker
replacement) is simpler and avoids dead settings or multi-digest branches in
`provider_cost.py`. *Remove `OpenAIDecisionsClient` too.* Rejected: it is a
typed Decision API backup behind `SystemOnePort`, not a generative chat
fallback. *Move D140 `FactWindowReviewer` to `SystemOnePort`.* Rejected: window
review synthesizes arbitrary canonical UTC bounds across multi-interval
periodised claims rather than selecting from closed candidates. *Retire
`ADJUDICATE_SUPERSESSION` / `SupersessionAdjudicator` now.* Rejected: that
stage shell makes no LLM calls and is pinned in Full-v49's stage list.

**Consequences and stated boundaries.**
- **Zero schema migrations; zero E0/E1/E2 rework.** Already-applied Jev
  `fact_applications` receipts, reused claims, and `fact_adjudication_jev`
  receipts stay 100% compatible.
- **D170 `provider_dispatch_profile` digest & quiescent managed v4 cutover.**
  Removing obsolete fields from `FactAdjudicationSettings` and `TypeSafeSettings`
  changes the serialized JSON hashed by `_provider_dispatch_profile()`, changing
  the SHA-256 digest on release. Because `provider_cost.py` raises non-retryable
  `ProviderDispatchDenied` on digest mismatch, managed v4 deployments must
  drain/quiesce in-flight managed v4 admissions and their fact work before
  replacing workers with D175 and updating the hosted control plane's pinned
  digest (distinguishing already-applied receipts, which are 100% preserved,
  from in-flight managed v4 admissions under the old digest, which must drain
  before cutover).
- **Readiness & LoCoMo Full-v49.** `_model_bindings()` and
  `_expected_components()` stay byte-identical for Jev deployments, and
  `FactAdjudicationSettings` (`extra="ignore"`) ignores leftover deleted env
  vars. The published 94.09% Nov 16, 2026 baseline is unaffected. Historical
  Full-v49 (and earlier pre-D175) backups replay against their recorded
  historical engine image **and** matching historical `compose.yaml` revision,
  keeping `store_backup.py`'s legacy no-profile restore branch intact. When D175
  removes the three retired variables from current `compose.yaml` and
  `run_shard.sh`, the next executable LoCoMo protocol identity (qualified with
  D175/D174) omits them from `INGEST_ENVIRONMENT`.
- **Pre-launch prompt-mode assumption.** D175 assumes deployments already run
  `engine="jev"` with no active prompt-mode heads requiring migration; any
  leftover unapplied prompt-mode row is simply not admitted by `admit_head()`.
- **`FactWindowReviewer` override cutover.** Deployments that previously set a
  distinct `REMEMBERSTACK_FACT_MODEL` now route new window reviews through
  `REMEMBERSTACK_E3_NORMALIZE_MODEL` (default `openai/gpt-6-luna`); completed
  answers in `fact_window_review_attempts` remain reused via their `digest`.

**Identity and reuse boundaries (Rule 4).**
- **Unchanged (zero paid re-work):** `E0_CONVERT_VERSION`,
  `E0_STRUCTURE_VERSION`, `BLOCKIZER_VERSION`, `CHUNKER_VERSION`,
  `REUSE_IDENTITY_VERSION`, `EXTRACTION_ELIGIBILITY_POLICY_VERSION`,
  `E2_EXTRACTOR_VERSION`, `REFERENCE_POLICY_VERSION`,
  `EMBEDDING_INPUT_POLICY_VERSION`, `E1_EMBED_VERSION`,
  `E3_NORMALIZER_VERSION`, `FACT_NORMALIZER_VERSION`,
  `RELATION_APPLICATION_VERSION_JEV`, `OBSERVATION_APPLICATION_VERSION_JEV`,
  `active_flush_version()`, `PROMPT_RENDERER_VERSION` (advanced by D174 only),
  and `JEV_ADJUDICATOR_VERSION` (advanced by D174 only).
- **Changed:** `_provider_dispatch_profile()` SHA-256 digest (settings schema
  cleanup only; zero document/claim/fact reprocessing). No table, column,
  index, or migration.

## D176. Remove T3 auto-accept in entity recognition (Decision-API-only matching)

**Date.** 2026-12-09.
**Status.** Accepted after D174 calibration failed the pooled zero-canary
gate on T3 auto-accept. The D176 resolver passed D22 on 2026-12-09 with
`t4_match_accept = 0.51` on OpenRouter. See the
[recognition record](benchmarks/d167.md#calibration-run-2026-12-09) and the
[identity convergence record](benchmarks/d166.md#calibration-run-2026-12-09).
**Amends.** [D167](#d167-conservative-recognition-split-early-merge-late),
[D174](#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication),
and [D175](#d175-decision-api-only-adjudication).
**Design.** [Entity identity §3.1.1, §3.3, §3.4](plan/designs/entity_identity_and_retrieval_design.md#311-who-actually-decides-t3-ranking-t4-decision);
[LoCoMo §8.2](plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification).

**Context.** D174 surfaced document provenance (`source_kind`, `title`,
`location`, `tags`, `authors`, `date`) to T4 entity recognition while leaving
T3 (`entity-profile-v3:dated-history`) text-only, and added a binding pooled
zero-canary D22 gate covering cross-container same-name negatives
(`entity_identity_and_retrieval_design.md` §3.4). In the 2026-12-09 pre-D176
paid D174 calibration run over OpenRouter (`typesafe/jev-1.14-20261014`), T4 itself was
perfect (151 / 151 committed matches correct at `t4_match_accept = 0.50`,
Wilson 95% LB `0.9752`, zero canary false matches, and 3 / 3 on the provenance
strata that reached T4), and D166 identity convergence passed (4 / 4 provenance
strata in both orders, zero hard-negative false merges). However, the T3
auto-accept shortcut (`t3_accept = 0.88`) bypassed T4 on two negatives —
including the `cross_container_same_name` hard canary (`D12` across distinct
repositories, cosine `0.9076`) and a real LoCoMo session pair (`conv-41`
session D18 vs D14, cosine `0.9109`) — failing D22's pooled zero-canary gate
and blocking release. In prior evaluations, `t3_match` fired in only 34 of
16,256 recognition decisions (0.21%, saving roughly $0.0015 per 85 documents)
on a multi-document store and zero times on `conv-42`. Raising `t3_accept`
cannot close the gap when two containers share near-identical claim text
(cosine approaches `1.0`).

**Decision.**

1. **Remove T3 auto-accept; keep T3 strictly for candidate ranking.**
   `CascadeResolver._decide` and `judge_pair` no longer auto-accept a sole
   profiled candidate on embedding cosine (`t3_accept` / `t3_accepts()` /
   `t3_match`). Every candidate snapshot that **reaches inference under D171**
   — i.e., after same-document T0 replay, the names-only mint rule, and D171's
   provider-free `document_default` branch (when a document already holds
   several entities for a name and none besides the default carries profile
   evidence) — is decided by one provenance-aware Jev T4 call. T3 embeddings
   (`entity-profile-v3:dated-history`, `_t3_scores`, `t3_score`, `t3_gate`)
   remain unchanged and are used solely to order candidates presented to T4
   (and `t3_reject` remains the query surface's candidate floor). Aggregate
   `t3_outcome` records `"scored"` for a scored sole candidate sent to T4
   (`"accepted"` and `"below_threshold"` remain historical values on older
   decisions).
2. **Clean threshold schema and historical compatibility.**
   - Remove `t3_accept` from `ResolutionThresholds` and delete `t3_accepts()`
     from `recognition_question.py`.
   - Keep `"t3_match"` in `document_bindings.py`'s `ANCHOR_BASES` and the
     existing PostgreSQL trigger allowlist as a historical anchor basis so
     already-committed `t3_match` decisions from earlier releases remain valid
     historical bindings with zero schema migration or backfill.
   - Advance `RESOLVER_VERSION` from the unqualified `resolver-2026.12c` to
     `resolver-2026.12d`, preventing any collision with earlier
     `resolver_versions` rows (`resolver-2026.12a`, `resolver-2026.12b`) and
     ensuring fresh D22 qualification records the T4-only cascade.
3. **Calibration and unpublished `RS-LoCoMo-Full-v50` pins.**
   - The D167 calibration harness (`benchmarks/d166_calibration/recognition.py`)
     routes every evidence-bearing case to T4 (zero `T3` accepts) and
     supports both `openrouter` and `typesafe` System One routes with official
     endpoint checks, `--max-calls`, and single-build `jev_served_as_requested`
     verification.
   - Unpublished `RS-LoCoMo-Full-v50` (`full-v50`) updates its `resolver_version`
     pin to `resolver-2026.12d` and pins `REMEMBERSTACK_TYPESAFE_ROUTE=openrouter`
     (`systemone_route=openrouter` in readiness bindings), matching the engine's
     default System One route. No Full-v50 result was published under the
     unqualified `resolver-2026.12c` pin.
   - Because `benchmarks/d167.md` records verdict differences across System One
     routes, qualifying D176 and publishing any `Full-v50` result requires a
     passing `benchmarks/d167.md` record identifying `resolver-2026.12d`,
     `recognition-t4-2026.12b`, the pinned **OpenRouter** route, and the
     verified served build (alongside a passing `benchmarks/d166.md` record for
     `identity-pair-2026.12a` / `identity-state-2026.12a` on the same OpenRouter
     route and verified served build).

**Rejected alternatives.**
- *Raise `t3_accept` from `0.88` to `0.92`.* Clears both observed negatives
  (`0.9076` and `0.9109`), but still permits a cross-container bypass whenever
  two containers carry near-identical wording for a local name.
- *Embed document provenance into T3.* Forces a new `ENTITY_INPUT_POLICY`,
  re-embedding every entity profile, and tag-mutation re-embedding — rejected
  by D174 Rule 4 when Jev T4 already costs ~$0.000043/call and `t3_match`
  saved only 0.21% of calls.
- *Gate T3 auto-accept on matching container provenance.* Still fails on
  same-container negatives (such as `conv-41` session D18 vs D14 at cosine
  `0.9109`) and re-introduces heuristic container parsing outside the model.

**Identity and reuse boundaries (Rule 4).**
- **Changed:** `RESOLVER_VERSION = resolver-2026.12d` (new recognition
  decisions only; existing `resolution_decisions` and `document-t0-v2` bindings
  are not rewritten). No schema migration, no `_provider_dispatch_profile()`
  digest change (threshold lives in `ResolutionThresholds`, not provider
  settings).
- **Unchanged (zero paid re-work):** `RECOGNITION_QUESTION_VERSION`
  (`recognition-t4-2026.12b`), `IDENTITY_CONVERGENCE_VERSION`
  (`identity-convergence-2026.12c`), `IDENTITY_PAIR_QUESTION_VERSION`
  (`identity-pair-2026.12a`), `IDENTITY_STATE_RENDERER_VERSION`
  (`identity-state-2026.12a`), `ENTITY_INPUT_POLICY`
  (`entity-profile-v3:dated-history`), `document_binding_generation`
  (`document-t0-v2`), `E0/E1/E2/E3` extraction/embedding/normalizer versions,
  and all fact-adjudication versions. D166's paid `identity-pair-2026.12a`
  calibration record is unaffected.

## D177. Storage captures identify original files and their corpus copies

**Status.** Accepted on reviewed merge, 2026-12-09.
**Design.** [Original-file breakdown](plan/designs/storage_capture_consumer_design.md#original-file-breakdown-d177).

**Context.** The four storage component totals combine native resource
classes. Canonical source files share a component with conversion outputs.
The corpus component includes both copies of original files and material
created for readers. Consumers need byte counts for those two subsets of the
same verified cut.

**Decision.** Add a manifest format that reports the included canonical raw
bytes and the included corpus-original copy bytes. Use the existing native
classification, publication witness, and once-per-origin accounting. The new
manifest carries both explicit counts in its digest. v2 pages still report
exact terminal membership. An immutable operator mapping selects the
manifest format and binds it to the request through the mapping digest.

**Alternatives.** A second filesystem scan cannot prove the same cut. A sum of
reference lengths counts shared origins repeatedly. Directory names or an
equal content hash cannot identify all native resource classes or collapse
separate physical resources.

**Consequences.** The extension exposes byte counts only. Capture and replay
keep the existing authority and retention rules. Consumers can check the
attested subsets against their component bounds and manifest digest. The
provider API, corpus publication, and inference reuse identities continue
on their existing contracts.

## D178. A new TypeScript client version on main publishes itself to npm

> **Retry amended by [D179](#d179-only-the-push-run-that-changed-the-sdk-version-publishes-it) (2026-12-11).**
> Only the push run of the commit that changed the SDK version publishes it.
> `release-completed` re-runs that run for the released commit instead of
> starting a run at the `main` tip, and a failed publish is retried by
> re-running it, not by running the workflow from `main`. The rest of D178
> remains binding.

**Date.** 2026-12-10. **Status.** Accepted on reviewed merge. **Authority.**
Owner instruction, 2026-12-10: releases are automatic, not human-approved.
**Amends.** D141 (publication), marked in its entry.
**Design.** [TypeScript client design](plan/designs/typescript_client_design.md),
[RELEASING.md](RELEASING.md#typescript-client-on-npm).

**Context.** `@rememberdev/client` first reached npm through staged publishing.
A staged version goes live only after a maintainer approves it with 2FA, and
0.1.0 waited two days for that approval. Until a later version publishes, npm's
`latest` tag stays on the `0.0.0-stage` placeholder npm created, and 0.1.0 is
on the `bootstrap` tag. The standing workflow also only ran when someone
dispatched it with a version, and nothing ever raised the SDK version, so even
with trusted publishing in place npm would have stayed at 0.1.0.

**Decision.** Publishing works like the PyPI release, which runs when
`pyproject.toml` changes on `main`. Each prepared engine release pull request
takes the next SDK patch version, because the SDK's CLI runs that engine
release through `uvx remember==VERSION` for `setup`, `doctor` and `mcp`. A push
to `main` that changes `packages/typescript-client/package.json` starts
`typescript-client-publish.yml`, and so does the release workflow's
`release-completed` event. The workflow publishes only a version npm does not
have, only once PyPI has the engine version the CLI runs, and only after the
TypeScript client checks pass on the same commit. It publishes through npm
trusted publishing (a GitHub Actions identity the npm package trusts, so no
token is stored), which may run `npm publish` directly instead of staging. The
SDK keeps its own version numbers (D141).

**Alternatives.** Staged publishing for every version keeps a human 2FA step
in each release. A long-lived npm token in GitHub is what trusted publishing
replaces, and npm is removing direct publishing with such tokens in January
2027. Publishing as soon as the release pull request merges would offer, for
the hour the engine release takes, a CLI whose Python commands cannot install.
Raising the SDK version only when its own code changed misses that every
release changes the engine version the CLI runs.

**Consequences.** Merging a reviewed release pull request is the only approval
an SDK release needs; npm gets the SDK about an hour later, after PyPI. A
release pull request written without the prepared branch carries no SDK
version, so npm keeps the previous SDK and its earlier, installable engine pin.
Changing npm's trust settings still needs the account holder's 2FA. A version
npm already has is never published again; a failed publish is retried by
running the workflow from `main`.

## D179. Only the push run that changed the SDK version publishes it

**Date.** 2026-12-11. **Status.** Accepted on reviewed merge. **Amends.** D178
(how a deferred or failed npm publish is retried), marked in its entry.
**Design.** [TypeScript client design](plan/designs/typescript_client_design.md),
[RELEASING.md](RELEASING.md#typescript-client-on-npm).

**Context.** Under D178, the push run for a release merge commit finds that
PyPI does not have the engine release yet and publishes nothing. The release
workflow's `release-completed` event then started a new publish run. GitHub
runs a repository dispatch at the current `main` tip, not at the released
commit. If another pull request merged during the hour the engine release
takes, that run would check, pack and publish the later commit under the
released SDK version. For example, SDK changes merged without a version bump
would have shipped as `0.1.2`. Its npm provenance would also name the later
commit, because npm records the run's own commit (`GITHUB_SHA`) as the source.
And a later push that edited `package.json` without changing the version could
publish the still-unpublished version from its own commit.

**Decision.** Only a push run publishes, and only when that push changed the
SDK `version` in `packages/typescript-client/package.json`. The release
workflow's `release-completed` event carries the released commit as
`source_sha`. The publish workflow looks up the push run for that commit and
re-runs it instead of publishing from its own run. A missing or malformed
`source_sha` fails the retry. A release merge commit that changed no SDK
manifest has no push run, so the retry does nothing. A person retries a failed
publish the same way, with `gh run rerun`. The manual `workflow_dispatch`
trigger is removed. Only the publishing job holds the workflow's concurrency
group, so the retry run and a push that publishes nothing never hold it.
Waiting publishes queue in order (`queue: max`), and none replaces another.
A publish holds the queue until npm serves the version it accepted. npm's
`latest` follows the SDK version on the `main` tip. Inside the queue, the
publish job reads that version from Git, which is always current, rather than
from npm's registry metadata, which can be cached for minutes. Every publish
comes from a `main` push and versions only rise on `main`, so a higher version
that published first is always on the tip. A version below the tip, such as
the release's `0.1.2` after an SDK-only `0.1.3` merged during the release
hour, still publishes, under the `superseded` dist-tag, and `latest` stays on
`0.1.3`. Otherwise the workflow passes no tag and npm applies `latest` itself;
the workflow never passes `latest` explicitly, so npm's own refusal to tag a
lower version `latest` also stays in force.

**Why a re-run.** A re-run keeps its original commit and event. The CI gate,
the packed tarball and the npm provenance therefore all name the released
commit, whatever has merged since. Example: release commit A merges, then
pull request B merges ten minutes later. When the engine release finishes,
the re-run of A's push run publishes A, and B never enters that version.

**Alternatives.** Packing the released commit from the dispatch run gives the
right tarball, but its provenance names the `main` tip. Letting the push run
wait for PyPI would hold a runner for the hour the release takes.

**Consequences.** No human step is added. If the push run for the released
commit is still running when the release finishes, the retry fails and names
that run; re-run it once it finishes. The release workflow needs no new
permission; the publish workflow's retry job needs `actions: write` to start
the re-run.

## D180. Reads do work proportional to the page, not to the deployment

**Date.** 2026-12-11. **Status.** Accepted on reviewed merge. **Authority.**
Owner approval of the read-performance policy, 2026-12-11.
**Amends.** D44 (recursive endpoint resolution), D89 (clarified), D149
(scaling strategy), D153 (persisted flags, read-time counts), D159 (the
hide's writes and locks) and D163 (the per-row survivor walk), marked in
their entries; reconciles open query space §3.3 and §9 gate 4, P1 search
§8.2, §8.6 and §8.7, shared retrieval eligibility §3, §4.1, §4.3 and §8, the
P2 graph design's survivor closure, provenance and one-hop guard, the D140
design's historical belief check and filter-only document walk, the open
query space design's bound examples, the archive and forget design's forget
list, the registries design's redirect rule and document inventory §4 in
place. Beyond these marks, where any earlier design prescribes how a
supported read executes and that execution grows with the deployment, D180
governs the execution and the earlier design's semantics stay binding; rule
0 review and the baseline find such cases, and each is marked when its fix
lands.
**Design.** [Read performance](plan/designs/read_performance_design.md).
**Analysis.** [Why reads must do work proportional to the page](plan/analysis/read_performance_growth_policy.md).
**Delivery.** [Plan](plan/plans/read_performance.md).

**Context.** On the 40-document WriteIt Brain, remember.dev console screens
time out (observations sorted by mentions or by update time, Board T2
`c096c716`; entity detail, T3 `c62a80c2`) or take about half the deadline
(the heaviest document's detail, T4 `7af9a852`). On the same deployment,
aggregate counts over `claim_occurrences_live`, `fact_claim_evidence_live`
and `evidence_lineage` do not finish in five seconds. Individual queries have been patched every few
days (D149, D153, D163, #816, UMC #1630). The cause is structural: the
`memory_v1` views compute derived values per row at read time (lateral
counts over mentions and evidence lineages, recursive merge-survivor walks,
provenance joins). A read that sorts or filters on such a value must compute
it for every row of the deployment, and no index can help. The working
stance, "measure first; build only when a real miss proves it", let users
find these defects. The views are also the public surface customers' agents
query, so the fix belongs in the engine.

**Decision.**

0. Growth reasoning is enough to act. A supported read that by construction
   does work proportional to the deployment's size is a defect now, whatever
   current timings say. Measurement confirms the prediction and guards
   against regressions; it is not a gate before acting.
1. Every supported read does work proportional to the page: index lookups
   or range scans, bounded keyset-paged pages, and per-row work that does
   not grow with the deployment.
2. Values that reads filter, sort or join on (counts, liveness, survivor IDs,
   current-version pointers) are stored at write time and indexed, updated
   in the same transaction as every change that affects them so D48 stays
   immediate, proven equal to the view definition by parity tests, and
   reconciled on a schedule that repairs and reports drift as a bug. A
   stored value never depends on the reading instant: currency at the
   statement clock (D41) stays a read-time comparison over stored, indexed
   inputs, and ranked search keeps D142's query-dependent scoring (BM25
   scores, vector distances for the request's own query) over indexed
   inputs and bounded candidate sets. Other read-time computation remains
   only for displayed values whose input cannot grow with the deployment.
   Materialized views are not used: refresh
   lag would show forgotten content.
3. `memory_v1` stays the contract, with unchanged semantics, and reads the
   stored values. D89 is clarified: engine-maintained stored values under
   this contract are part of the single authority, not application code
   reconstructing counts.
4. An engine-owned workload catalog lists every supported read: the
   console's statements (exported from UMC and kept in sync by a UMC check;
   each filter alone with every order), the four assured operations and the
   documented examples. Other SQL, including console statements that combine
   several filters, is best effort under the existing limits.
5. A deterministic synthetic dataset at 10,000 and 100,000 documents, with
   fan-out from the Brain's real ratios, tests growth: per pattern, database
   work (shared buffers hit plus read) at 100,000 must be at most twice the
   work at 10,000, and interactive p95 at 100,000 at most 1,000 ms. It runs
   nightly and as a release gate; pull requests that change read paths run
   the growth gate on a smaller pair, ten times apart.

   > **Amended 2026-12-12 (owner, when it runs):** the growth workflow runs
   > only when dispatched by hand, on GitHub-hosted runners: never on pull
   > requests, nightly or as a release gate. It defaults to the smaller pair;
   > the 100,000-document reference run happens only when the owner asks.
6. In production the engine recognises catalog patterns by the executor's
   statement hash (SQL), namespace and name (saved queries) or route (other
   HTTP reads, including the assured operations), and logs a coded ERROR when a pattern's hourly p95, as one
   engine process observes it for a deployment, exceeds 2,500 ms. The WriteIt
   Brain checks stay the post-release smoke test.
7. Review checks new reads and schema changes against rules 0–2
   (`CLAUDE.md` Rule 5).

**Alternatives.** Keep patching single queries (no guard; the next screen
fails the same way). Raise the deadline (hides growth). More read-time
pruning (cannot help a sort, filter or hub value). Scheduled materialized
views (refresh lag breaks D48 and D159). A cache in UMC (fixes only the
console; stale entries break D48). Time-based CI gates alone (too noisy on
shared runners). A plan-shape check on pull requests (a second, weaker
definition of growth).

**Consequences.** Writes do more bounded work; reads on hubs and sorted
lists stop growing with the deployment. The measured-miss trigger draft
PR #820 first proposed for a stored survivor mapping no longer applies; the
mapping is the expected remedy for per-row survivor walks. The first baseline records every
failing pattern with a Board ticket in a known-violations list; fixes remove
entries, and adding one needs the owner's approval. A console statement that
itself aggregates across the deployment changes in UMC once the engine
exposes the stored value it needs. The
reference job runs on GitHub-hosted runners because the repository is public;
if it does not fit, a larger runner is an owner decision and the scale is not
reduced.

## D181. Entity survivors are stored at write time

> **Amended by [D182](#d182-data-rows-carry-no-deployment_id-only-the-deployments-own-row-does) (2026-12-11).** `entity_survivors` has no
> `deployment_id` column; its keys and foreign keys name only the entity
> columns, and its functions take no deployment argument.

**Date.** 2026-12-11. **Status.** Accepted on reviewed merge. **Authority.**
D180 rule 0 (owner-approved read-performance policy, 2026-12-11).
**Amends.** D163 (its per-row survivor walk and reverse member walks are
replaced; marked in its entry). Relies on D166 §12's forget lock pass,
unchanged (marked in its entry). Reconciles shared retrieval eligibility
§4.1 and §4.3, the P2 graph design's survivor map, P1 search's entity
membership, the registries design's redirect rule and the read performance
design's §15 in place.
**Design.** [Stored entity survivors](plan/designs/entity_survivor_mapping_design.md).
**Analysis.** [Indexed entity membership](plan/analysis/indexed_current_entity_membership.md).
**Delivery.** [Read performance plan, step 3](plan/plans/read_performance.md#step-3--fixes).

**Context.** A merge never rewrites stored entity IDs (D21): the absorbed
entity gets a redirect, and readers follow the redirect chain to the
survivor. `v_memory_entity_survivor` walked that chain recursively for every
row a `memory_v1` view returns, and scoped retrieval, `entities_current` and
the graph node view walked the redirect index backwards from a survivor to
find its members. No index holds the result of a walk, so a read that filters
or joins on a survivor column had to walk every row of the deployment; under
D180 rule 0 that is a defect now. Draft PR #820 had proposed storing the
survivor but recommended waiting for a measured budget miss; D180 replaced
that trigger.

**Decision.**

1. A private table `entity_survivors (deployment_id, member_entity_id,
   terminal_entity_id)` holds one row for each entity whose redirect chain
   ends in a terminal entity, a terminal naming itself, keyed by entity and
   indexed by terminal, with same-deployment foreign keys. Entities in a
   redirect cycle have no row, exactly as the walk gives them no survivor.
2. Row triggers on `entities` (a changed `merged_into`, or a new entity)
   recompute the changed entity's subtree from the redirects in the
   same transaction, so every writer, including a previous release, keeps it
   exact. One set of private SQL functions is the only derivation, used by
   the triggers, the backfill and the reconciliation.
3. Merges and un-merges exclude every other redirect change through the
   exclusive identity epoch. Forget sweeps, which only clear redirects and
   can run together, already lock the old redirect chain of every entity they
   retire in their existing ordered lock pass, so overlapping sweeps on one
   chain run one after the other. Every redirect writer runs at `READ
   COMMITTED` (the sweep now forces it, as merges and un-merges already do),
   and the trigger refuses any other level. Only the engine writes
   redirects; other writes are unsupported and are repaired by the
   reconciliation.
4. `v_memory_entity_survivor` becomes a plain read of the table. Its
   columns, meaning and grants are unchanged; both lookup directions, and
   joins from facts and mentions, become index probes. Scoped retrieval's member sets, `memory_v1.entities_current` and
   the graph node view read the same view instead of walking, and the graph
   catalog repair replays and checks that definition.
5. The migration installs the table and triggers, backfills every
   deployment in short batches that each hold the identity epoch exclusive
   like a merge, within D161's lock budget, each step its own revision. The
   last revision waits for every snapshot that could predate the backfill
   to end, then switches the views. No reader carries a fallback to the walk. A previous-release
   `ops inspect` fails on the new stage label until it is replaced, as
   for D165; returning to the previous release starts with the downgrade.
6. A new periodic stage, `reconcile_stored_values`, runs daily per
   deployment and keeps a week of future runs seeded. It is D180 §5.2.3's
   reconciliation for every stored value; the survivor reconciler is the
   first. It compares each batch with the redirects in one statement,
   repairs only real differences under the exclusive identity epoch, and
   logs `stored_value_drift` with the batch's count, never an entity ID,
   before the repair commits.

**Alternatives.** Keep the walk (a survivor filter can never use an index).
Rewrite only the statements (fewer repeated walks, still no index for a
survivor filter). Store members only and add the terminals from `entities`
through a `UNION ALL` (PostgreSQL cannot probe such a view from a join, so a
page of one fact read every terminal). A survivor column on every entity row
(rewrites full entity rows). Canonical endpoints on fact rows (a merge rewrites every fact
of the absorbed side; D180 §5.1 prefers bounded maintenance). A materialized
view (refresh lag breaks D48). Maintenance in application code (a previous
release would write redirects without maintaining it during an upgrade).

**Consequences.** Survivor lookups are index-served in both directions, and a
read filtered by survivor does work proportional to the group instead of the
deployment. A merge, un-merge or forget cut rewrites the rows of the subtree
it moves, in its own transaction, and creating an entity writes its own row;
nothing else pays. Facts and mentions keep
their stored IDs, so reads of one group still grow with the group (a page of
its facts orders every candidate of the group before the limit), and mentions
filtered by survivor and the graph node view still grow with the deployment
for other reasons; the design lists each pattern and axis, and those that fail
D180's gates follow its known-violations rules. Changing the views'
definitions rolls the query-space manifest hash; semantics do not change, so
`memory_v1` stays.

## D182. Data rows carry no deployment_id; only the deployment's own row does

**Date.** 2026-12-11. **Status.** Accepted on reviewed merge. **Authority.**
Owner decision, 2026-12-11: "do it now … release it with a breaking change
warning … nobody is using it atm". **Amends.** D68 (the column on every table
and the composite keys), D69 (bootstrap key shapes), D160 (a direct switch for
this one release) and the key shapes spelled in D41, D67, D90, D93, D102 and
D181 (`entity_survivors` carries no `deployment_id`); each is marked in its
entry.
**Analysis.** [Dropping the constant deployment_id](plan/analysis/drop_deployment_id_20261211.md).
**Plan.** [Delivery plan](plan/plans/drop_deployment_id.md).

**Context.** Under D68 one PostgreSQL database holds exactly one deployment.
Self-host setup refuses a second one, although the bootstrap API still
accepted one when not asked to refuse, and a few tests used that to put two
deployments in one database. D68 still kept
`deployment_id` on 98 tables as a "stable identity and defense in depth": every
row repeats the same 16-byte value, 34 primary keys and 37 unique keys start
with it, 140 foreign keys are composite only because of it, and 175 indexes
lead with it. It guards nothing, because no other deployment's rows can be in
the same database. It does cost:

- **Reads.** A query that does not bind the column, for example a customer's
  agent writing its own SQL against `memory_v1`, cannot use an index that
  leads with it for ordering or pagination, and its filters on the following
  columns fall back to a skip scan or a full scan.
  UMC #1648 had to add `deployment_id = $1` to the console's document list to
  keep it bounded.
- **Storage.** An extra 16-byte key in every row and every index entry.
- **Complexity.** Every key, join, view and query carries an extra column that
  never varies.

remember.dev is not in production and has no customers (Board project
attributes), so this is the cheapest moment to remove it.

**Decision.**

1. **Where the column stays.** `deployment_id` remains only on `deployments`,
   the one row that says which deployment this database serves and holds its
   configuration (slug, buckets, binding generation). A new unique index on a
   constant makes that table hold at most one row. Every other table loses the
   column, together with its place in primary keys, unique keys, foreign keys
   and indexes. Partition keys never used it. The five tables that hold one
   row of deployment-level state (`deployment_processing_layers`,
   `perimeter_state`, `saved_query_registry_state`,
   `surface_cost_meter_state`, `identity_convergence_generations`) are keyed by
   a `singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton)` column
   instead. Bootstrap refuses a deployment ID other than the stored one in
   every call; its `sole_deployment` switch goes.
2. **Where the deployment's identity is still real**, it comes from the
   deployment's settings or its `deployments` row, never from a data row:
   - routing in a host that serves several deployments from one process (D147:
     `EngineSettings`, `deployment_context`, `run_task`, `TaskQueuePort`
     announcements);
   - the check that a deployment context is connected to its own database.
     Each context (D147's `SelfHostProfile`) reads the `deployments` row once,
     before its first request, task claim or other entry point (standalone
     projection, meter receipts, identity convergence), and refuses
     to serve when the row is missing or carries a different ID. Every engine
     the context holds (main, graph, retrieval) is checked. The SQL sandbox
     connects to the main engine's database name as that database's own
     query role, possibly on another host or port (D147, for example
     PostgreSQL itself behind a pooler); every connection it opens must reach
     the same cluster and database as the main engine (`pg_control_system()`'s
     system identifier and the database OID) before it runs any SQL, which
     no grant change needs. The local `remember ops … --deployment` commands
     refuse unless the flag names the database's `deployments` row.
     This replaces the per-row comparison
     `run_task` makes today, so a host that hands a context the wrong database
     gets an error, not another deployment's data;
   - telemetry, metering and cost export, which report which deployment they
     describe;
   - browse-cursor scopes (D154), which bind the deployment so that a cursor
     issued by one deployment's API is refused by another's;
   - object-store buckets, which the `deployments` row names, and the object
     keys that include the ID today (the knowledge planner and writer
     transcript keys). Their format and stored locators stay;
   - persisted identifiers derived from it, such as the forget source identity
     hash and the deterministic discard, canary and identity-slot IDs. Their
     inputs stay the same, so stored values keep matching;
   - UMC's control plane, which keeps `deployment_id` as its own key.
3. **Everything else stops carrying it.** Engine SQL no longer binds or joins
   on it, and Python functions that only passed it to the database lose the
   parameter. Transaction-scoped advisory-lock keys drop the deployment
   prefix, because PostgreSQL advisory locks are already scoped to one
   database. Session-held locks, which span object-store, git or model-provider
   calls (corpus publication, the knowledge commit lease, the fact-label locks
   and the D140 belief watermark), keep their key text with the ID, and so
   does any transaction lock that shares a key with one. A previous-release
   process that still holds such a lock during the switch therefore still
   excludes this release (item 6).
4. **Public contract.** Every `memory_v1` view loses its `deployment_id`
   column; their row and join keys lose it too. The `memory_v1` functions
   (`effective_intervals`, `versions_in_scope`, `fact_in_scope_support`,
   `graph_neighborhood`, `graph_path`, `graph_citation_path`) lose their first
   `deployment_id` argument, and `facts_as_of` loses that output column. The
   schema keeps its name and the manifest hash rolls in place. Like D98, this
   is a clean cut that the `memory_v2` rule
   ([open query space §3.2](plan/designs/open_query_space_design.md)) allows
   only because there are no consumers. HTTP, MCP and SDK fields that identify
   the deployment itself stay; fields and filters that only repeated it on
   data rows go.
5. **Migration.** One new head migration upgrades an existing database in one
   transaction and keeps every row. It first locks `deployments` and every
   table it changes against writes, then refuses a database with more than
   one `deployments` row, and one where any data row's `deployment_id`
   differs from that row's ID: several tables had no foreign key to
   `deployments`, so nothing else proved that their rows belong to it. It drops the views and functions that read the column,
   the foreign keys that include it and then the column itself, which also
   drops the keys and indexes containing it. It then recreates the keys,
   foreign keys and indexes without the column, and recreates the views and
   functions with their owners and grants. A key that becomes identical to the
   primary key, such as `UNIQUE (deployment_id, doc_id)` beside
   `PRIMARY KEY (doc_id)`, is not recreated; foreign keys reference the primary
   key instead. Earlier migrations stay as history. The downgrade refuses:
   recovery is a restore from a backup taken before the upgrade.
6. **Rollout is a direct switch (D160 exception).** As with D167, the
   previous release does not work against the new schema: between the
   migration and the new serving code, its reads and writes fail and its work
   is retried by the new release. The migration waits for the previous
   release's open transactions. A previous-release process in the middle of
   object-store or provider I/O fails at its next statement; until then its
   session-held lock (item 3) keeps this release from the same work, and an
   object it wrote is left unreferenced, as after any failed attempt. No stop
   step is needed. This is acceptable only because the engine has no
   production customer. The release is 0.23.0 and its changelog opens with a
   breaking-change warning.

**Alternatives.**

- *Keep the column and only rebuild the indexes without it in the lead.* This
  fixes the index order but keeps the storage, the composite keys and the
  trap of a column every caller must remember to filter on.
- *Keep the column but out of every key, or keep it in the views as a
  constant.* Both are compatibility layers for consumers that do not exist.
- *A `memory_v2` schema.* Correct once there are consumers; with none, it would
  only duplicate every view.

**Consequences.** Every data-table key, index and view is narrower, and a
query is index-friendly without knowing about deployments. A database holds
one deployment by construction instead of by convention. Tests that put two
deployments into one database to prove they cannot see each other are
removed: that topology no longer exists, and D147's two-database test still
proves separation. Saved queries that name the removed column fail
revalidation and must be saved again. The binding designs drop the column from
their DDL, keys, signatures and examples together with this decision.

## D183. The CLIs and SDKs send files over 100,000,000 bytes through the host's large-file upload

**Date.** 2026-12-14. **Status.** Accepted on reviewed merge. **Authority.**
Autoboard ticket cdb41cb7; AGENTS.md and Autoboard D55 require the CLIs and
SDKs to cover every public API operation. **Amends.** D141's safety clause
(no repeated writes) for the large-file path only, marked in its entry.
**Design.** [Large-file uploads from the CLIs and SDKs](plan/designs/large_file_client_upload_design.md).
**Analysis.** [Sending files over 100,000,000 bytes](plan/analysis/large_file_client_uploads.md).
**Proposal.** [Lineage and tags for large uploads](plan/proposals/large_upload_lineage_and_tags.md).

**Context.** remember.dev refuses a request body over 100,000,000 bytes. That
is both its engine cap and Cloudflare's 100 MB proxy limit. Its runtime
already serves a large-file upload on each deployment's API, under D147 items
4–5: a client starts a multipart upload, sends the parts straight to storage
with pre-signed URLs, and the host completes the upload and registers the
object, up to 5 GiB. Neither SDK nor either CLI used it, so `remember ingest`
could not send a file over 100 MB to remember.dev. The docs told users to
split such a file, which stores the pieces as separate documents.

**Decision.**

1. **The same call, two paths.** `remember ingest <file>` and the SDKs'
   `ingest`/`ingest_file` (`ingestFile`) send a body of at most
   `MAX_SINGLE_REQUEST_BYTES` (100,000,000) in one `POST /ingest`, as before.
   A larger body starts the host's large-file upload.
2. **Self-hosted engines are unchanged.** If the start answers the engine's
   exact JSON `404` (`{"detail": "Not Found"}`), the host has no such route. That is the stock self-hosted
   engine, which has no body cap. The client then sends one `POST /ingest`
   with every option.
3. **One-shot uploads only.** The upload carries filename, title, source
   path, MIME type and `allow_forgotten`. A call that also asks for lineage,
   version, effective-period or tag options aborts the upload it started and
   is refused with an input error that names the options. For tags, the error
   points to `remember documents tag` after the upload. Carrying those options
   is an unchosen proposal with an adoption trigger.
4. **Bounded and repeatable.** At most four parts are in flight at once. The
   whole file is never held in memory. Only these requests are repeated:
   - a part, after a temporary failure (up to 5 attempts). Storage replaces a
     part number's earlier bytes.
   - the complete, after `429` (for up to 30 minutes), and after an unknown
     outcome (up to 4 more attempts). The host registers only the object its
     upload ID names, and registering it again answers the same version.

   The start, the abort and `POST /ingest` are still sent once.
5. **Abort on failure or cancellation.** After a successful start, a
   failure, Ctrl-C or an aborted signal stops the client's own part requests.
   The client then sends one `DELETE` for the upload. The error says whether
   anything may have been stored.
6. **Progress, credentials and timeouts.**
   - SDK callers can pass a progress callback, which counts bytes stored. The
     CLIs print progress on stderr in human mode only.
   - Part uploads never carry the API key or a caller's client headers, and a
     pre-signed URL is never printed.
   - In TypeScript, `timeoutMs` bounds each request of the large-file path,
     not the whole call. The abort has its own 30-second deadline.
   - The CLIs' and MCP's shared error mapping keeps the upload's error codes,
     so an unknown outcome is never reported as safe to retry and a storage
     refusal never blames the API key.

**Alternatives.**

- *Raise the single-request limit with a Cloudflare plan.* It still caps
  below 5 GiB except on Enterprise, and a single request cannot retry part of
  itself.
- *Split the file into documents.* This changes what is stored.
- *Resume across processes.* Needs a journal for a rare case.
- *Large-upload routes in the self-hosted engine.* There is no cap there to
  work around. This is a non-goal.
- *Carry every option through the complete.* Needs coordinated engine and
  runtime changes; this is the proposal.
- *Add tags with a second call.* Breaks the rule that an unknown tag stores
  nothing.

**Consequences.**

- No engine or runtime change. Reuse keys (Rule 4) and reads (Rule 5) are
  untouched.
- The clients now depend on the host's upload wire shape, which the design
  states and the clients' tests pin. A change to it needs a coordinated
  client release.
- **Proxy timeout risk.** A complete that takes longer than Cloudflare's
  125-second proxy read timeout answers `524` while the registration finishes.
  The client then reports an unknown outcome after its retries. The live check
  with a file over 100 MB measures registration time. If the largest files
  exceed the timeout, the hosted runtime needs a complete that answers before
  registration finishes.

---

## D184. Managed sources-to-full layer upgrades use a separate immutable upgrade measurement scope

**Date.** 2026-12-15. **Status.** Proposed for reviewed merge on `feat/managed-layer-upgrade`.
**Authority.** Owner approval of the two-mode (`sources` / `full`) + separate paid one-way
upgrade milestone (UMC PR #1772).
**Extends.** D143 (processing layers) and D150/D170 (managed metering and provider-cost custody),
marked in those entries.
**Design.** [Managed layer upgrades: sources to full](plan/designs/managed_layer_upgrade_design.md).
**Analysis.** [Separately authorized managed layer upgrades](plan/analysis/managed_layer_upgrade_analysis.md).

**Context.** Managed deployments can ingest files under `-sources-v1` (`claims` and `facts`
disabled), leaving open D143 gaps while closing the original ingest measurement, terminal outcome,
and sealed provider-cost attestation. Upgrading such a deployment one-way to full processing
(`claims` and `facts`) without re-uploading files or repeating source work was deliberately
blocked: `managed_ingest_measurements` allowed only one row per version, `processing_layers.py`
confined managed versions to their original `-sources-v1` profile, `provider_cost.py` closed
provider calls at the sources outcome, and `_VersionState.settled` treated an unadmitted earlier
snapshot version as settled so a new full upload could race ahead of historical editions waiting
for upgrade funding.

**Decision.**

1. **Separate immutable cost scope on `managed_ingest_measurements` (D160-safe).** Add
   `measurement_scope` (`'ingest'` default, `'layer_upgrade'`), `upgrade_version_id`,
   `parent_measurement_id` (FK to the parent measurement), and `upgrade_request_id` in migration
   `p9_85_0106_managed_layer_upgrades`. Make `version_id` nullable (`NULL` on `'layer_upgrade'`
   rows) so `managed_ingest_measurements_one_per_version UNIQUE (version_id)` stays untouched for
   previous-release `INSERT ... ON CONFLICT (version_id) DO NOTHING` and `version_id` joins
   during rolling deploys. Enforce `UNIQUE (upgrade_version_id) WHERE upgrade_version_id IS NOT
   NULL`, `UNIQUE (parent_measurement_id) WHERE parent_measurement_id IS NOT NULL`, and
   `UNIQUE (opaque_lineage_id, opaque_source_version_id, measurement_scope)`. Original `'ingest'`
   rows, outcomes, provider calls, and cost attestations are never mutated.
2. **Explicit wire receipt.** Emit `rememberstack.layer_upgrade_measurement.v1`
   (`role="layer_upgrade"`) binding `upgrade_request_id`, `parent_measurement_id`,
   `parent_measurement_digest`, `parent_outcome_digest`, `from_layers=("sources",)`,
   `target_layers=("claims", "facts")`, the parent's frozen token operands, and the current
   runtime's `-standard-v1` profile pin. Reuse `MeterAdmissionResult`,
   `ManagedDispatchAuthorization`, `ManagedDocumentVersionOutcomeV4`, and
   `ProviderCostAttestation` unchanged under the upgrade's `measurement_id`.
3. **Fail-closed eligibility and atomic enrollment.** `inspect_layer_upgrade_eligibility`
   reports eligible versions (live, non-archived, snapshot oldest-first, living current-only,
   completed v4 `-sources-v1` measurement with verified conversion proof, active `E1_EMBED_VERSION`
   chunks) and explicit skipped counts (`archived`, `superseded_living`, `card_or_unmetered`,
   `sources_incomplete_or_failed`, `incompatible_representation`, `already_full`).
   `begin_managed_layer_upgrade` enrolls deterministic `uuid5` upgrade rows (enforcing snapshot
   chronological prefix closure and forbidding late enrollment after a newer snapshot edition has
   entered `claims` or ahead of an older edition still completing `sources`) and enables
   `(claims_enabled=true, facts_enabled=true)` atomically under the exclusive layer fence.
4. **Two-stage D160 rollout and reservation lifecycle.** This release ships only the migration,
   scope-aware readers, and explicit library entrypoints with zero automatic callers so running
   `v0.24.3` workers never encounter `'layer_upgrade'` rows during a rolling deploy; live UMC
   enrollment is gated until deployments run this scope-aware release. Whenever an upgrade
   reservation ends (cancellation, quarantine, or accepted dispatch expiry with no active work),
   `ManagedMeterCatalog` re-verifies state under the canonical `layer fence -> lineage ->
   measurement` lock order and advances `CLAIMS` and `FACTS` so waiting snapshot successors wake
   up promptly without risking stale cancellation of a funded upgrade. All readiness and
   provider-cost lookups avoid `COALESCE` in filter predicates to preserve D180 B-tree index paths.
   Toggling `deployment_processing_layers` alone still refuses historical `-sources-v1` versions.
4. **Snapshot ordering reservation and living cancellation.** A pending or parked upgrade
   prevents `_VersionState.settled` from treating the version as settled, keeping newer snapshot
   uploads behind historical editions until funded and finished (or cancelled/deleted). Living
   lineages still discharge superseded gaps and cancel unadmitted upgrades with `gap_discharged`
   at zero cost.
5. **Stage-scoped provider custody (Rule 4).** `provider_cost.py`, `fact_applications.py`,
   `work_ledger.py`, and `readiness.py` resolve source stages against `'ingest'` only and
   claims/facts stages against `'layer_upgrade'` when present (otherwise `'ingest'`).
   `_profile_allows_stage` structurally refuses `convert`, `structure`, `chunk`, and
   `embed_chunk` under a `'layer_upgrade'` scope, guaranteeing zero repeated source work and exact
   cost attribution even across shared entities.

**Alternatives.** Parallel upgrade custody tables (duplicates six tables and breaks shared-entity
fact application attribution); mutating the closed `-sources-v1` receipt in place (corrupts
accounting and storage capture matching); re-ingesting historical files as new versions (violates
Rule 4 by repeating conversion, OCR, and chunk embedding and alters version history).

**Consequences.** Additive D160-safe migration with no manual steps and no new `public` tables
(native storage capture exports upgrade outcomes automatically). No reuse boundary changes
(Rule 4) and no `memory_v1` view or catalog read regressions (Rule 5). Unmetered self-hosted
deployments are unaffected. Controlled cloud billing and owner authorization live in UMC.


## D185. Per-file processing levels and explicit per-version promotion

**Status:** accepted (owner-approved direction, 2026-12-16); binding design in
[file_processing_levels_design.md](plan/designs/file_processing_levels_design.md).
**Date:** 2026-12-16.

**Context.** Teams store mixed workloads in one deployment and one read-only mount: audit
transcripts or raw binaries that should stay stored without AI processing, manuals that need
passage search without entity/fact extraction, and decisions that need full claims and fact
memory. Splitting a single task across separate deployments solely to vary processing depth
fragments browsing, access control, and agent context. D143's deployment-wide layer toggles
already define the stage boundaries and D184 already provides a separate immutable
`layer_upgrade` scope for sources-to-full promotion; D185 extends them to per-file processing
levels while keeping deployment-wide layers as the hard ceiling.

**Decision.**

1. **Three per-file processing levels on `document_versions.processing` (migration `p9_86_0107`).**
   Add nullable `document_versions.processing text CHECK (processing IS NULL OR processing IN
   ('files_only', 'sources', 'full'))` and nullable `documents.corpus_pinned_path text`
   for stable mount paths across promotion. Legacy rows stay `NULL` and preserve pre-D185
   behavior; every newly created version records its exact processing level.
2. **File policy, explicit override safety, and duplicate/conflict rules.**
   - New uploads without an explicit `processing` override use the configured default
     (`ManagedMeterScope.default_processing`, `SelfHostSettings.default_processing`, or the
     deployment layer ceiling when unset).
   - Named-source revisions (`source_kind`, `source_ref`) inherit the lineage's stored file
     policy rather than following later default changes.
   - An explicit override matching the existing duplicate or lineage policy is an idempotent
     no-op/continuation; an explicit conflict fails closed with HTTP `409 processing_level_conflict`
     before storing bytes or dispatching work.
   - Explicit overrides use dedicated `POST /ingest/with-processing?processing=...` (reusing
     `/ingest` auth, body-size guard, spend gate, and principal headers) plus
     `GET /ingest/processing-levels` preflight so older engines fail closed with `404` rather
     than silently ignoring a query parameter and triggering unintended AI processing. Existing
     clients calling `POST /ingest` keep unchanged behavior.
3. **`files_only` registration and managed storage-only admission.**
   - A `files_only` version writes durable bytes, `document_versions` (`processing='files_only'`,
     `status='ready'`, `current_representation_id=NULL`), `document_metadata`, advances
     `documents.current_version_id`, and enqueues `publish_corpus` atomically — with zero
     `convert` work, zero `processing_layer_gaps`, and zero `managed_ingest_measurements` rows.
   - Self-hosted deployments allow `files_only` directly. Managed deployments (`meter_scope`
     configured) fail closed unless both `ManagedMeterScope.allow_storage_only` is true and the
     trusted host wrapper marks the request/call as synchronously storage-admitted
     (`STORAGE_ONLY_ADMITTED_STATE_KEY` on ASGI `scope["state"]` or
     `storage_only_admitted=True` on Python entry points), preventing unfunded storage without
     generating fake AI ingest measurements.
4. **Mixed-project enforcement, readiness, and honest search boundaries (Rule 5).**
   - `ConvertHandler` refuses `files_only` versions, selects `-sources-v1` or `-standard-v1`
     from `document_versions.processing`, enforces the deployment layer ceiling, and re-verifies
     that accepted v4 measurements match `document_versions.processing`.
   - `claims_boundary_on`, `advance_on`, `ProcessingLayerCatalog.seed`, `layer_states_on`,
     `BackfillSeeder`, and `PipelineReadinessCatalog.inspect` evaluate each version against its
     recorded level so deliberate `files_only` and `sources` files never leak into automatic
     backfill, never keep `GET /processing-layers` stuck in `backfilling`, and report ready once
     their own target stages finish.
   - `admit_layers_on` adds zero search-time queries, indexes, or counters: on configured
     file-level capable deployments it records a conservative static partial-coverage boundary
     (`LayerAdmission.partial`) so empty answers become `NegativeKind.BOUNDARY` ("no matching
     indexed evidence") rather than claiming deployment-wide absence, while hit-returning reads
     remain completely unchanged.
5. **Explicit per-version promotion (`rememberstack.spine.file_promotion`).**
   - Promotion is exposed only through explicit internal Python entry points
     (`inspect_file_promotion`, `promote_versions`) — never via default changes, `setup`,
     re-upload, or unmanaged public HTTP routes.
   - `files_only -> sources|full` validates eligibility (live, non-archived, current if living,
     chronological snapshot predecessor ordering, deployment ceiling, routable MIME), keeps
     `documents.current_version_id` pointing at the version so the mounted original stays live,
     updates `processing` and `status='converting'`, and enqueues `convert` (reusing ordinary
     v4 ingest metering when managed).
   - `sources -> full` preserves paid source work (Rule 4): managed deployments delegate to
     D184 `begin_managed_layer_upgrade(..., version_ids=..., enable_deployment_layers=False)`
     without flipping `deployment_processing_layers` (updating `document_versions.processing` to
     `'full'` only when the upgrade succeeds), while unmetered self-hosted deployments advance
     the version's claims gap directly (refusing any version that carries a managed measurement).

**Alternatives.** Encoding `files_only` as a synthetic managed measurement profile (creates
fake zero-token AI receipts and collides with the single `ingest` measurement key); exposing
`?processing=` on `POST /ingest` alone (older FastAPI servers silently ignore unknown query
parameters and charge AI credits); counting excluded files on every search query (violates
Rule 5 / D180).

**Consequences.** Additive D160-safe migration (`p9_86_0107`), zero reuse-boundary changes
(Rule 4), zero extra read-path SQL queries or indexes (Rule 5), and clean separation between
engine invariants, mount publication/capture, and UMC billing/control-plane authorization.

---

## D186. Tool descriptions state facts and never instruct the model

**Date.** 2026-12-22. **Status.** Accepted on reviewed merge. **Authority.** Ticket 0aa9dc7b
(submit remember.dev to Claude's Connectors Directory). **Amends.** D136's shared tool
catalogue (its descriptions) and the agent-retrieval-surface rule that each description states
when to reach for the tool.

**Decision.** The description of an MCP tool, and of each of its parameters, says only what the
tool does, what it returns, what its parameters mean and its limits and side effects. It never
tells the model how to behave: no "must", "should", "never", "do not call", "before calling",
"confirm with the user", "call X first" or "stop polling". A fact such as "returns `ready=false`
until every stage has finished" or "requires `confirm=true`" stays. Guidance on when and in what
order to use tools lives in the Remember skill (`skills/remember`), the docs (`/docs/reference/mcp`)
and the `agent_action` text of error results, which are tool results rather than descriptions.
`test_descriptions_state_facts_and_never_instruct_the_model` rejects instructing phrases in
any of the 28 tools' descriptions. Every parameter also carries a JSON-schema `type`
(`decision` of `decide_identity_pair` and `confirm` of `forget_document` did not).

**Context.** Anthropic's Connectors Directory review ("Avoid prompt-injection patterns") rejects
descriptions that tell Claude how to behave, call other tools, or follow outside instructions,
and its submission form asks for an acknowledgment that none do. Other directories apply the same
rule. Our descriptions carried polling schedules, "STOP polling and report", "confirm with the
user first" and "call `list_tags` before filtering".

**Consequences.** The four assured operations' descriptions are hashed into the query-space
manifest, so `memory_v1_manifest.json` was regenerated and `surface_manifest_hash` moved to
`7e13f28543536bfaac3c6b5a1888301f9afa01e6b87bc20750cd5f46c54445d7`; the LoCoMo protocol pin,
its tests and the docs that print the hash moved with it. No stage, schema constraint or
`tool_version` changed. **Benchmark impact.** The LoCoMo MCP arm (`benchmarks/locomo/ablation.py`)
and WorkspaceBench render these descriptions to the answering model, so the model-visible
catalogue differs from the one behind the recorded LoCoMo score. The recorded score is a measured
run of the earlier protocol revision and stays valid for that revision; the claim is not
re-measured by this change, and no benchmark was run for it. The next LoCoMo run measures the new
text.
