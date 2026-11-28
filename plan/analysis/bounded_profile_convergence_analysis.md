# Bounded converging profile refresh (D164) — analysis

## 1. Production evidence (hosted remember.dev, 2026-11-28)

Hosted workers execute one `processing_state` row per HTTP request on Cloud Run behind Cloud Tasks. Both Cloud Tasks dispatch deadline and Cloud Run request timeout have a hard ceiling of **1,800 s**. PostgreSQL sits behind PgBouncer on a separate host, so every SQL statement pays a WAN round trip (~10 ms observed at ~100 queries/s).

Ingesting one 253-chunk document (302 claims) into a project with 1,364 active entities (1,133 profiled entities) produced two timeout failures:

- `adjudicate_supersession` ([`AdjudicateSupersessionHandler`](../../src/rememberstack/workers/e3.py#L682-L781)) was killed at 1,800 s on all three attempts and dead-lettered. Re-run once directly next to the database (local socket, no WAN), it finished in **893 s**.
- The downstream version-level `label_relation` ([`LabelFactsHandler`](../../src/rememberstack/workers/p1.py#L147-L265)) also exceeded 1,800 s.

Both handlers invoke [`ConvergingProfileRefresher.refresh_for_facts`](../../src/rememberstack/spine/profile_convergence.py#L57-L75), which runs [`EntityProfileRefresher.refresh_many`](../../src/rememberstack/spine/profile_refresher.py#L233-L306) followed by [`EntityClusterer.recluster_entities`](../../src/rememberstack/spine/clustering.py#L58-L83). In this run **zero profiles actually changed** — every entity already had a current attested profile, so all wall time went into re-verifying profiles and re-deciding neighborhoods.

Read-only measurements on the live database host (local socket):

- Touched entities resolved to **3,862 distinct alias lemmas** (`_SELECT_ENTITY_LEMMAS`). `recluster_neighborhood` ran once per lemma, serially (acquiring `{deployment}:cluster` when `auto_merge_enabled=True` or `{deployment}:cluster:{lemma}` when `False`).
- `_GATHER_NEIGHBORHOOD` averaged **83.6 ms per lemma** locally. Neighborhoods had mean **7.9** members, median **4**, max **76** — **30,603 member evaluations** across 1,133 profiled entities (**~27.0× reload per entity**).
- `current_profile_entity_ids` and `_prepare` loaded evidence one entity at a time via `_locked_profile_state`: **~60 ms/entity** locally (advisory lock wait ~33 ms, `_SELECT_SALIENT_FACTS` ~14.5 ms including ~8 ms planning, `SET LOCAL` ×2, entity selects, recursive member lookup). Calling the already-written [`_load_salient_facts_many`](../../src/rememberstack/spine/profile_refresher.py#L666-L712) over 64 IDs cost **0.3 ms/entity** (~19.2 ms total, a **48×** speedup).
- From Cloud Run through PgBouncer the same path sustained ~100 queries/s (round-trip-bound), exceeding 1,800 s, with cost growing with corpus size.
- `refresh_many` runs `_prepare` (which clears stale profiles via `_clear_profile`) for **all** targets before embedding or committing any batch; a killed attempt loses all progress and leaves cleared profiles empty.

## 2. SQL plans and index audit

### 2.1 `_GATHER_NEIGHBORHOOD` bypasses both existing GIN indexes on `aliases`

[`_GATHER_NEIGHBORHOOD`](../../src/rememberstack/spine/clustering.py#L836-L878) filters `aliases` with:

```sql
WHERE aliases.deployment_id = :deployment_id
  AND entities.status IN ('active', 'merged')
  AND (similarity(aliases.normalized_lemma, :lemma) >= 0.3
       OR daitch_mokotoff(aliases.normalized_lemma)
          && daitch_mokotoff(:lemma))
```

[`p0_02_0003_entities_evaluation_e0_e1.py`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L69-L72) already defines both blocking GIN indexes (single-column under D68's one-deployment-per-database contract):

- `ix_aliases_lemma_trgm ON aliases USING gin (normalized_lemma gin_trgm_ops)`
- `ix_aliases_lemma_dm ON aliases USING gin (daitch_mokotoff(normalized_lemma))`

**Why the planner cannot use either index:**

1. PostgreSQL's `gin_trgm_ops` operator class indexes the `%` operator (`normalized_lemma % :lemma`, which compares `similarity(...) >= pg_trgm.similarity_threshold`), **not** the function predicate `similarity(normalized_lemma, :lemma) >= 0.3`.
2. Because the first branch of the `OR` is unindexable, PostgreSQL cannot construct a `BitmapOr` combining `ix_aliases_lemma_trgm` and `ix_aliases_lemma_dm`.
3. Under D68 `aliases.deployment_id = :deployment_id` matches 100% of rows in `aliases`. The planner therefore falls back to a **`Seq Scan on aliases`**, computing `similarity()` and `daitch_mokotoff()` on every alias row in the deployment for every lemma ($O(L \cdot |\text{aliases}|)$). That explains the 83.6 ms/lemma local cost.

**Fix (SQL-only, no new `aliases` index justified):** Pin `SET LOCAL pg_trgm.similarity_threshold = 0.3` once per transaction (PgBouncer transaction-pool safe) and rewrite the alias lookup as a `UNION` of the two GIN-indexable branches (`normalized_lemma % :lemma AND similarity(normalized_lemma, :lemma) >= 0.3` on `ix_aliases_lemma_trgm`, and `daitch_mokotoff(normalized_lemma) && daitch_mokotoff(:lemma)` on `ix_aliases_lemma_dm`), batched across up to 64 lemmas via `unnest` + `CROSS JOIN LATERAL`.

**Exactness proof for `%` vs `similarity >= 0.3`:** In `pg_trgm`, `similarity()` returns IEEE-754 `float4` (`real`) and `a % b` executes the same `cnt_sml` calculation followed by `res >= pg_trgm.similarity_threshold` (also `float4`). For `threshold = 0.3`, `0.3::real` is `0.300000011920928955...` and the next smaller representable `float4` is `0.299999982118606567...`, which is strictly below `0.3` in `real`, `double precision`, and `numeric`. Thus for every `float4` value $s$, $s \ge 0.3\text{::real} \iff s \ge 0.3\text{::double precision} \iff s \ge 0.3\text{::numeric}$. Empty/punctuation strings yield 0 trigrams (`similarity = 0 < 0.3`, GIN returns 0 rows), and empty `daitch_mokotoff()` arrays yield `false` under `&&` in both sequential and GIN scans. Adding the redundant `AND similarity(...) >= 0.3` check on the small heap-recheck set guarantees identical semantics.

*(Note: `_T1_T2_BLOCK` in [`resolver.py`](../../src/rememberstack/spine/resolver.py#L1440) and [`query_engine.py`](../../src/rememberstack/surfaces/query_engine.py#L6029) also use `similarity(...) >= :floor`; they are outside D164's scope and remain unchanged.)*

### 2.2 Stale partial salience indexes on `observations` and `relations`

[`p9_16_0037_entity_profile_projection.py`](../../src/rememberstack/spine/migrations/versions/p9_16_0037_entity_profile_projection.py#L43-L68) created three partial ranking indexes (`ix_observations_profile_salience`, `ix_relations_profile_subject_salience`, `ix_relations_profile_object_salience`) with predicate `WHERE invalidated_at IS NULL AND valid_until IS NULL AND evidence_count > 0` so `_SELECT_SALIENT_FACTS` could perform top-16 index prefix scans (`entity_identity_and_retrieval_design.md` §3.3). D118/D140 subsequently removed `AND valid_until IS NULL` from [`_SELECT_SALIENT_FACTS`](../../src/rememberstack/spine/profile_refresher.py#L853-L894) so completed world periods remain visible in profiles, making all three partial indexes unusable by any query in the engine. `_SELECT_SALIENT_FACTS` currently falls back to `ix_observations_block`, `ix_relations_live`, and `ix_relations_block_obj` (unfiltered by `invalidated_at`) and sorts every fact per entity in memory.

**Justified index change:** Add three matching partial indexes (`*_v2`) online via `CREATE INDEX CONCURRENTLY` (D160/D161) with `WHERE invalidated_at IS NULL AND evidence_count > 0`, restoring $O(\text{limit})$ prefix scans for hub entities without breaking previous-release compatibility.

### 2.3 Redundant per-entity queries in `current_profile_entity_ids` and `refresh_many`

- [`EntityProfileRefresher._prepare`](../../src/rememberstack/spine/profile_refresher.py#L131-L168) opens 1 transaction per entity and runs ~8 SQL statements (`SET LOCAL` ×2, `_LOCK_IDENTITY_SHARED`, `_SELECT_ENTITY`, `_SELECT_PROFILE_MEMBER_IDS`, `_LOCK_ENTITY` × $|members|$, `_SELECT_ENTITY_FOR_UPDATE`, `_SELECT_SALIENT_FACTS`, plus optional `_CLEAR_PROFILE`) = **10 round trips per unchanged entity** (22 per changed entity including `_commit_if_current`).
- [`current_profile_entity_ids`](../../src/rememberstack/spine/profile_refresher.py#L440-L495) runs per neighborhood: `_LOCK_IDENTITY_SHARED` (1), `_SELECT_PROFILE_MEMBER_IDS` ($M$), `_LOCK_ENTITY`/`_TRY_LOCK_ENTITY` ($\ge M$), and then calls `_locked_profile_state` in a loop — which re-acquires `_LOCK_IDENTITY_SHARED` ($M$), `_SELECT_ENTITY` ($M$), `_SELECT_PROFILE_MEMBER_IDS` again ($M$), `_LOCK_ENTITY` again ($\ge M$), `_SELECT_ENTITY_FOR_UPDATE` ($M$), and `_SELECT_SALIENT_FACTS` ($M$). That is **$1 + 8M$ queries inside `current_profile_entity_ids` alone**, plus `BEGIN`/`COMMIT`, neighborhood lock, identity-epoch lock, `_GATHER_NEIGHBORHOOD`, `entity_vectors` (on a second connection), and `_SELECT_RESOLUTION_EXCLUSIONS` = **$8 + 8M$ round trips per lemma**!

## 3. Cost model (measured shape: $E = 1{,}133$, $L = 3{,}862$, $\sum M_\ell = 30{,}603$)

Assumptions: WAN RTT = 10 ms/round-trip (~100 queries/s through PgBouncer); local query overhead ~0.25 ms; embedding HTTP call ~2 s per 64-text batch.

### Current engine (0 profiles changed)

| Phase | Formula | Queries / RTTs | Local time | WAN time (10 ms RTT) |
|---|---|---:|---:|---:|
| `refresh_many` ($E=1{,}133$) | $2 + 10E$ | 11,332 | ~68 s (60 ms/entity) | ~181 s |
| `_GATHER_NEIGHBORHOOD` ($L=3{,}862$) | $L$ | 3,862 | **323 s** (83.6 ms/lemma) | ~362 s |
| `_SELECT_SALIENT_FACTS` ($\sum M_\ell=30{,}603$) | $\sum M_\ell$ | 30,603 | **444 s** (14.5 ms/eval) | ~750 s |
| Remaining cluster queries (locks, members, entity selects, vectors, exclusions, BEGIN/COMMIT) | $7L + 7\sum M_\ell$ | 241,255 | ~60 s | ~2,473 s |
| **Total (one handler task)** | | **~287,052** | **~895 s** *(measured: 893 s)* | **~3,766 s** *(killed at 1,800 s)* |

The model reproduces the measured **893 s** local runtime within 0.2% and explains why Cloud Run cannot finish within 1,800 s.

### D164 engine (batched queries + GIN gather + bounded ledger slices)

With `PROFILE_EMBED_BATCH_SIZE = 64`, `PROFILE_REFRESH_SLICE_LIMIT = 256` (4 chunks/task), `RECLUSTER_TXN_LEMMAS = 64` (capped at `RECLUSTER_TXN_ENTITIES = 256`), and `RECLUSTER_SLICE_LEMMAS = 256` (4 batches/task):

- **One `refresh` chunk (64 entities):** `BEGIN`, `set_config` ×1, `_LOCK_IDENTITY_SHARED`, `_SELECT_PROFILE_MEMBER_IDS_MANY`, `_LOCK_ENTITIES_BATCH`, `SELECT ... FOR UPDATE`, `_load_salient_facts_many`, optional `_CLEAR_PROFILE_MANY`, `COMMIT` = **8 RTTs** (0 changed) or **16 RTTs + 1 embed HTTP call** (changed).
- **One `recluster` transaction (64 adjacent sorted lemmas, ~60–180 distinct entities instead of ~505 duplicate evaluations because alphabetical lemma order clusters shared prefixes):** `BEGIN`, `set_config` + lock lemmas/cluster, `_LOCK_IDENTITY_*`, `_GATHER_NEIGHBORHOOD_MANY`, `_SELECT_PROFILE_MEMBER_IDS_MANY`, `_LOCK_ENTITIES_BATCH`, `SELECT ... FOR UPDATE / FOR SHARE SKIP LOCKED`, `_load_salient_facts_many` (1–2 queries), `entity_vectors`, `_SELECT_RESOLUTION_EXCLUSIONS`, `COMMIT` = **~11 RTTs** (~100–250 ms WAN, ~50–100 ms local).

| Workload (measured shape: $E=1{,}133$, $L=3{,}862$) | Tasks | Queries / task | Total queries | Max task time (WAN) | Total time (Local / WAN) |
|---|---:|---:|---:|---:|---:|
| **0% profiles changed** | 5 refresh + 16 recluster (21) | 32–44 | **~815** *(352× fewer)* | **~1–2 s** | **~5–8 s / ~19 s** |
| **100% profiles changed** (18 embed calls) | 5 refresh + 16 recluster (21) | 44–64 | **~960** | **~10 s** | **~42 s / ~66 s** |
| **10× corpus** ($E=11{,}330$, $L=38{,}620$, 100% changed) | 45 refresh + 151 recluster | 44–64 | ~9,500 | **~10 s** *(O(1) per task!)* | scales linearly in task count, never per-task time |
| **Worst-case single task** (256 changed + 3× optimistic retries + slow 10 s embedder, or auto-merge storm capped at 64 refreshes) | 1 | ≤ 192 | — | **~45–125 s** | **≥ 14× headroom below 1,800 s** |

## 4. Options considered and rejected

1. **Skip `recluster_entities` when `result.updated == False`.** Rejected: breaks behavioural equivalence. If a worker crashes after committing updated profiles and before clustering, a retry sees `updated == False` and would skip clustering permanently. Likewise, a proposal-only pass that earlier deferred on a busy or unprofiled peer relies on a later nomination (`has_evidence == True`) once peers are profiled.
2. **Raise timeouts or add a hosted-only async bypass.** Rejected: 1,800 s is Cloud Tasks' hard platform limit, unbounded loops still fail on larger corpora, and hosted-only divergence violates D60/D61.
3. **Self-chain `adjudicate_supersession`, `label_relation`, and `reconcile` in place using `component_version` suffixes.** Rejected: duplicates continuation state across four handlers and breaks [`PipelineReadinessCatalog.inspect`](../../src/rememberstack/spine/readiness.py#L113-L395) on terminal `label_relation`, whose fixed `(version_id, label_relation, component_version)` row would mark `succeeded` (and report `ready=True`) while later slices are still pending or dead-lettered.
4. **Always enqueue a separate `REFRESH_PROFILE` task from every caller.** Rejected: single-entity `adjudicate_observations` and `fact_application` `label_relation` tasks run hundreds of times per document and complete inline in ~20 ms; always offloading would add ~1,000 extra tasks per document for zero benefit. Running slice 0 inline and overflowing to `REFRESH_PROFILE` only when work exceeds one slice gives zero overhead on small units and strict bounds on large ones.
5. **Wall-clock deadline inside handlers to decide when to yield.** Rejected: violates the no-timing-dependent-correctness constraint and causes slice boundaries to vary with network jitter or host speed, complicating replay verification. Pure deterministic count caps guarantee identical slice boundaries everywhere.
6. **New coordination table, lock, gate, or scheduler for convergence cursors.** Rejected: unnecessary machinery. `processing_state` already provides atomic completion + follow-up enqueue (`WorkLedger.complete`), retries, DLQ, and `FORGOTTEN_WORK` scrubbing (D159).
7. **Re-query a SQL scope (`version_relations` / `document_facts`) with recursive `merged_into` expansion on every `recluster` slice.** Rejected: under `auto_merge_enabled=True`, an auto-merge in slice $k$ redirects an endpoint to a survivor whose aliases were not in the initial `_SELECT_ENTITY_LEMMAS` set; re-walking `merged_into` in slice $k+1$ would nominate extra lemmas not nominated by the current single-pass code (breaking strict replay equivalence and violating `registries_design.md` §6's rule against recursive merge nomination). Freezing sorted `entity_ids` once in step 1's `payload` and pointing steps $2 \dots K$ at step 1's `processing_id` achieves both exact set equivalence and $O(1)$ (~300-byte) payloads on steps $2 \dots K$.
8. **Drop `FOR UPDATE` / `FOR SHARE` row locks on `entities` during profile attestation.** Rejected: [`enqueue_fact_projection_repair`](../../src/rememberstack/spine/apply_fact_decision.py#L498-L517) clears a relation's `object` entity profile while holding only `:obs:{subject_root}`, not `:obs:{object_root}`. Row locks on `entities` in `ORDER BY entity_id` remain required to prevent a concurrent relation write from clearing an entity's profile mid-attestation or mid-commit.
9. **Fan out `recluster` slices in parallel for one document.** Rejected: under `auto_merge_enabled=True`, parallel slices serialize on `{deployment}:cluster` and break deterministic ascending `normalized_lemma` order. Sequential chaining preserves exact order and needs no fan-in barrier.
10. **Remove `refresh_for_facts` from `adjudicate_supersession` or `label_relation`.** Rejected: `adjudicate_supersession` refreshes relation `object` endpoints not covered by per-subject `adjudicate_observations`, and version-level `label_relation` converges the full document after reconciliation and fact labeling complete. Changing which stages trigger convergence could alter timing of merge proposals or profiles.
