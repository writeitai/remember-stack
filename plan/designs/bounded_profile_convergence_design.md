# Batched converging profile refresh (D164)

**Status** Accepted (design). [Analysis, SQL plans, exactness proofs, and cost model](../analysis/bounded_profile_convergence_analysis.md).

**Problem in plain language.** When a document adds or updates facts, the engine updates each affected entity's text profile and embedding (*profile refresh*, D95) and then checks each of those entities' name spellings against similar entities in the registry to merge duplicates or queue review proposals (*neighborhood convergence*, D21/D99). Today both paths query PostgreSQL one entity and one spelling at a time, bypass both existing blocking indexes on `aliases` (causing a full table scan per spelling), and cannot use the stale partial salience indexes on `observations` and `relations`. On a large document over a WAN database connection, one worker task issues hundreds of thousands of round trips, hits the 1,800-second hosted task ceiling, discards all work on kill, and dead-letters.

D164 fixes those root causes directly inside `EntityProfileRefresher` and `EntityClusterer` — identically on self-host and hosted deployments — with zero changes to callers, worker stages, payloads, component versions, or observable identity/retrieval behaviour.

---

## 1. Batched incremental profile refresh (`EntityProfileRefresher`)

[`EntityProfileRefresher.refresh_many`](../../src/rememberstack/spine/profile_refresher.py#L233-L306) processes sorted target entity IDs in chunks of **`PROFILE_EMBED_BATCH_SIZE` (64, existing constant)**, completing each chunk's **prepare → embed → commit** cycle before starting the next chunk. A cut-off attempt therefore preserves already-committed chunks, never clears profiles of later chunks prematurely, and on retry skips already-current chunks with zero embedding calls.

Each chunk executes:

1. **Batched prepare (`_prepare_batch`, one transaction):**
   - Pin timeouts in one statement: `SELECT set_config('statement_timeout', '15s', true), set_config('idle_in_transaction_session_timeout', '15s', true)`.
   - Acquire `{deployment_id}:identity-epoch` shared via `_acquire_profile_lock`.
   - Load the union of redirect-closure member IDs for all entities in the chunk in one recursive query (`_SELECT_PROFILE_MEMBER_IDS_MANY`).
   - Acquire `{deployment_id}:obs:{member_id}` for every distinct closure member in strict ascending `str(member_id)` order in one SQL statement (`FunctionScan` over `unnest(CAST(:member_ids AS uuid[]))`, passed pre-sorted; `pg_advisory_xact_lock` is `PARALLEL UNSAFE`, guaranteeing sequential acquisition in exact array order). SQLSTATE `57014` on either fixed lock statement continues to translate to `ProfileRefreshContendedError` (D157).
   - Lock and read all `entities` rows in the chunk in one statement with `ORDER BY entity_id FOR UPDATE`.
   - Load salient facts for all `active`/`merged` rows in one call to the existing [`_load_salient_facts_many`](../../src/rememberstack/spine/profile_refresher.py#L666-L712) (deduplicating input IDs).
   - Classify each entity identically to `_prepare`: missing, inactive/empty (clear), already current (no-op), or stale/missing vector (clear and queue for embed).
   - Execute one batched `_CLEAR_PROFILE_MANY` (`WHERE entity_id = ANY(...) AND num_nonnulls(...) > 0`) for all empty and stale rows in this chunk before committing (omitted when no row needs clearing). **Fail-closed semantics are preserved:** no stale vector remains readable while the unlocked embedding call is in flight.
2. **Unlocked embedding call:** Embed the chunk's stale inputs (≤ 64 texts) outside any transaction and meter with `call_key = f"{call_key}:batch:{batch[0][0]}:optimistic:{attempt}"`. Because chunks are disjoint and attempts increment monotonically, `(deployment_id, processing_id, attempt, call_key)` remains unique on `cost_ledger` (D67).
3. **Batched revalidation and commit (`_commit_batch_if_current`, one transaction):** Reacquire timeouts, `identity-epoch` shared, closures, sorted `:obs:` locks, `entities ... ORDER BY entity_id FOR UPDATE`, and `_load_salient_facts_many`. Discard any vector whose reconstructed `input_hash` changed (retry up to `PROFILE_REFRESH_MAX_ATTEMPTS = 3`, raising `ProfileRefreshContendedError` on exhaustion), clear any entity that became empty/inactive, and write all still-current profiles in one batched `UPDATE entities ... FROM unnest(...)`.

## 2. Indexed batched neighborhood gather and attestation (`EntityClusterer`)

### 2.1 SQL plan fix for `_GATHER_NEIGHBORHOOD` and salience indexes

- **`_GATHER_NEIGHBORHOOD_MANY` (zero new `aliases` indexes):** Pin `SELECT set_config('pg_trgm.similarity_threshold', '0.3', true)` once per clustering transaction (matching [`query_engine.py:6017-6019`](../../src/rememberstack/surfaces/query_engine.py#L6017-L6019), overriding any prior session setting and reverting automatically on commit/rollback for PgBouncer transaction pooling) and gather neighborhoods for a batch of lemmas (`unnest(CAST(:lemmas AS text[]))`) via `CROSS JOIN LATERAL` over a `UNION` of two GIN-indexable branches:
  1. Trigram branch: `aliases.deployment_id = :deployment_id AND aliases.normalized_lemma % input_lemmas.lemma AND similarity(aliases.normalized_lemma, input_lemmas.lemma) >= 0.3` — uses existing `ix_aliases_lemma_trgm` (`gin_trgm_ops`, [`p0_02_0003:69`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L69)).
  2. Phonetic branch: `aliases.deployment_id = :deployment_id AND daitch_mokotoff(aliases.normalized_lemma) && daitch_mokotoff(input_lemmas.lemma)` — uses existing `ix_aliases_lemma_dm` ([`p0_02_0003:70`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L70)).
  Each branch feeds `reached` (`entities.status IN ('active', 'merged')`) and the existing recursive redirect-root walk `up` keyed by `(lemma, origin_id)`. The [analysis](../analysis/bounded_profile_convergence_analysis.md#21-_gather_neighborhood-bypasses-both-existing-gin-indexes-on-aliases) proves exact row-set equivalence with today's [`_GATHER_NEIGHBORHOOD`](../../src/rememberstack/spine/clustering.py#L836-L878) across IEEE-754 `float4` boundary values around `0.3`, arbitrary prior `pg_trgm.similarity_threshold` session state, `NULL` and empty/punctuation lemmas, 1–2 char lemmas, and the phonetic branch.
- **Salience partial indexes (online additive migration):** The three partial indexes created in [`p9_16_0037_entity_profile_projection.py:43-68`](../../src/rememberstack/spine/migrations/versions/p9_16_0037_entity_profile_projection.py#L43-L68) carry `WHERE invalidated_at IS NULL AND valid_until IS NULL AND evidence_count > 0`, whereas [`_SELECT_SALIENT_FACTS`](../../src/rememberstack/spine/profile_refresher.py#L852-L894) filters only `WHERE invalidated_at IS NULL AND evidence_count > 0` (so completed world periods stay in profiles; quoted verbatim in [analysis §2.2](../analysis/bounded_profile_convergence_analysis.md#22-stale-partial-salience-indexes-on-observations-and-relations)). Add three matching partial indexes (`WHERE invalidated_at IS NULL AND evidence_count > 0`) online via `CREATE INDEX CONCURRENTLY`:
  - `ix_observations_profile_salience_v2` on `observations (deployment_id, subject_entity_id, evidence_count DESC, updated_at DESC, observation_id)`
  - `ix_relations_profile_subject_salience_v2` on `relations (deployment_id, subject_entity_id, evidence_count DESC, updated_at DESC, relation_id)`
  - `ix_relations_profile_object_salience_v2` on `relations (deployment_id, object_entity_id, evidence_count DESC, updated_at DESC, relation_id)`

### 2.2 Batched neighborhood attestation and decision transactions

[`EntityClusterer.recluster_entities`](../../src/rememberstack/spine/clustering.py#L58-L83) evaluates the sorted touched lemmas in transactions bounded by two starting code constants (to be measured, no new config knobs): **`RECLUSTER_TXN_LEMMAS = 64`** lemmas and **`RECLUSTER_TXN_ENTITIES = 256`** distinct neighborhood entities (a single lemma whose own neighborhood exceeds 256 members still runs atomically as one 1-lemma transaction so joint re-decision is never split).

Within one transaction over pending lemmas $\ell_1, \dots, \ell_k$ ($k \le 64$):

1. Pin `SELECT set_config('pg_trgm.similarity_threshold', '0.3', true)`.
2. Acquire the neighborhood lock and `identity-epoch` lock according to mutation policy (unchanged from D99):
   - **`auto_merge_enabled=True`**: blocking `{deployment}:cluster` exclusive, then `{deployment}:identity-epoch` exclusive.
   - **`auto_merge_enabled=False`** (default): batched nonblocking `pg_try_advisory_xact_lock` on `{deployment}:cluster:{lemma}` for $\ell_1, \dots, \ell_k$ in one statement (dropping any lemma already owned by another worker, identical coalescing), then `{deployment}:identity-epoch` shared.
3. Run `_GATHER_NEIGHBORHOOD_MANY` for the acquired lemmas in one statement. Discard lemmas with `< 2` members. Walk the remaining lemmas in ascending order, keeping the prefix whose union of member IDs $U$ stays $\le 256$ (always keeping at least the first lemma); any trailing lemmas carry over to the next transaction.
4. **Batched attestation (eliminates the ~27× per-entity reload):**
   - Load closures $M(e)$ for all $e \in U$ in one `_SELECT_PROFILE_MEMBER_IDS_MANY` query; let $C = \bigcup_{e \in U} M(e)$.
   - Lock every $m \in \text{sorted}(C, \text{key=str})$ in one statement:
     - `auto_merge_enabled=True`: blocking `pg_advisory_xact_lock` over pre-sorted `unnest(C)`, followed by `SELECT ... FROM entities WHERE ... ORDER BY entity_id FOR UPDATE`.
     - `auto_merge_enabled=False`: nonblocking `pg_try_advisory_xact_lock` over pre-sorted `unnest(C)` returning `(member_id, acquired)`, followed by `SELECT ... FROM entities WHERE ... ORDER BY entity_id FOR SHARE SKIP LOCKED`. Any lemma $\ell$ touching an unacquired closure member or a skipped `entities` row defers independently (`NeighborhoodReport(members=len(N(l)))`) without aborting uncontended lemmas in the batch.
   - Let $U_{\text{ok}}$ be the distinct entities of all surviving lemmas. Load salient facts once per entity via `_load_salient_facts_many` (in chunks of 64 if $|U_{\text{ok}}| > 64$), compute `current_profile_ids` in Python once per entity, fetch vectors once via `self._entity_index.entity_vectors(...)` (preserving the D61 port), and load `resolution_exclusions` once for $U_{\text{ok}}$.
5. **Decision loop in ascending `normalized_lemma` order:** For each surviving lemma $\ell$ in order, slice `vectors` and `exclusions` to $N(\ell)$, run the unchanged `_hac_pieces`, `_split_disagreeing_members` (when `auto_merge_enabled=True`), `_proposals`, and `_queue_for_review`.
   - When `auto_merge_enabled=False`, no identity mutation occurs, so every lemma in the batch finishes in the single transaction.
   - When `auto_merge_enabled=True`, if lemma $\ell_j$ produces any split or merge (`changed_entity_ids` non-empty), stop the batch immediately after $\ell_j$, compute `refresh_entity_ids = profile_refresh_targets(changed_entity_ids)`, commit, run the non-recursive base `self._profile_refresher.refresh_many(entity_ids=refresh_entity_ids)` outside the transaction (identical to today), and open a fresh transaction starting at $\ell_{j+1}$.

All callers — worker handlers (`AdjudicateSupersessionHandler`, `ReconcileHandler`, `LabelFactsHandler`, `AdjudicateObservationsHandler`, `ForgetHandler`) and synchronous callers (`DocumentArchiver`, `ReviewQueue`, `EntityClusterer.unmerge`, `EntityProfileRefresher.backfill`) — keep their existing call sites, work stages, payloads, and component versions unchanged and automatically inherit §1–§2 through `EntityProfileRefresher` and `EntityClusterer`.

## 3. Lock hierarchy, fail-closed invariants, and behavioural equivalence

| Lock | Mode & order | What it still protects |
|---|---|---|
| `{dep}:cluster` / `{dep}:cluster:{lemma}` | 1st. Blocking exclusive (`auto_merge=True`) / nonblocking try-lock (`auto_merge=False`) | Serializes auto-merge mutations globally; coalesces concurrent proposal passes per lemma. |
| `{dep}:identity-epoch` | 2nd. Exclusive (`auto_merge=True`, `unmerge`, `apply_merge`) / shared (refresh, `auto_merge=False`, `application_block`, `resolver`) | Freezes `entities.status` and `merged_into` redirect topology across closure reads and mutations. |
| `{dep}:obs:{member_id}` | 3rd. Strict ascending `str(member_id)` order (blocking in refresh/`auto_merge=True`; nonblocking try-lock in `auto_merge=False`) | Serializes fact/profile mutations per closure member; identical global total order prevents advisory-lock cycles. |
| `entities` row lock | 4th. `ORDER BY entity_id` (`FOR UPDATE` in refresh/`auto_merge=True`; `FOR SHARE SKIP LOCKED` in `auto_merge=False`) | Serializes against [`enqueue_fact_projection_repair`](../../src/rememberstack/spine/apply_fact_decision.py#L498-L517) clearing a relation's `object` profile under `:obs:{subject_root}`; ascending PK order prevents row-lock deadlocks. |

**Equivalence analysis:**

- **Isolated execution (same inputs, no concurrent writers — benchmarks, deterministic tests):**
  1. `EntityProfileRefresher`: identical target set, identical `_SELECT_SALIENT_FACTS` ranking (`PARTITION BY profile_entity_id`), identical `profile_summary`, `profile_input`, `input_hash`, and vectors.
  2. `EntityClusterer`: `_GATHER_NEIGHBORHOOD_MANY` returns the exact same member sets as `_GATHER_NEIGHBORHOOD`; lemmas run in the exact same ascending `normalized_lemma` order; `vectors`, `exclusions`, `_hac_pieces`, `_proposals`, and `_queue_for_review` receive identical inputs; in `auto_merge_enabled=True`, any split or merge immediately ends the transaction, commits, and runs base `refresh_many` before the next lemma re-gathers, so every subsequent lemma sees the exact post-merge, post-refresh state.
- **Concurrent writers:** Holding locks for up to 64 lemmas / 256 entities (~100–150 ms locally, ~200–300 ms WAN) is shorter than the previous single-lemma unindexed transaction (~200–600 ms) and preserves the identical lock hierarchy; in `auto_merge_enabled=False`, nonblocking `try_lock` + `FOR SHARE SKIP LOCKED` defers only lemmas touching a busy member, preserving D99's nonblocking coalescing contract.
- **Reuse boundary (D56):** No extraction, chunking, embedding-input policy, normalizer, or resolver version or identity key changes. No re-embedding or re-extraction is triggered.

## 4. Residual bound

With §1–§2 in place, the [cost model](../analysis/bounded_profile_convergence_analysis.md#3-cost-model-measured-shape-1133-entities-3862-lemmas) for the measured production job (1,364 active / 1,133 profiled entities, 3,862 touched lemmas, neighborhoods mean 7.9 / max 76) drops from **~287,052 queries / 893 s locally / ~3,766 s over a 10 ms-RTT WAN** to:

- **0% profiles changed:** **~1,000 queries** (~1,950 worst-case with zero inter-lemma overlap), **~8–11 s locally**, and **~17–21 s over a 10 ms-RTT WAN** (~85–105× below the 1,800 s hosted cap).
- **100% profiles changed** (18 embed batches at ~2 s/batch): **~1,180 queries**, **~45–48 s locally**, and **~56–60 s over a 10 ms-RTT WAN** (~30× below the 1,800 s hosted cap).

Because `ConvergingProfileRefresher` still completes inside the calling worker task, one task's wall time remains linear in touched lemmas $L$ (and changed entities $E$):

- At the modelled **~4.5–5.0 ms/lemma** WAN cost (0%-changed / proposal-only path: ~0.22–0.25 RTT/lemma plus ~2.1–2.5 ms/lemma DB and Python work), a single task reaches the 1,800 s hosted cap at **~360,000–400,000 touched lemmas** (~95–105× the measured 3,862-lemma document).
- When 100% of touched entities also require fresh embeddings (~15 ms/lemma WAN at 3.4 lemmas/entity and 2 s per 64-text embed batch), one attempt reaches 1,800 s at **~120,000 touched lemmas** (~35,000 newly changed entities in one task); if killed mid-refresh, §1's per-64-entity chunk commits keep completed chunks so retries only pay the remaining chunks.
- Under `auto_merge_enabled=True`, each actual merge stops the current batch and adds one base-refresh embed round (~2 s), reducing the single-task ceiling linearly with merge count.

**Documented follow-up (not part of D164):** *Ledger continuation of converging refresh* (splitting very large refresh/recluster runs across chained work-ledger tasks). **Trigger:** Observed hosted or benchmark worker tasks whose converging refresh approaches the 1,800 s ceiling (e.g., sustained > 300 s single-task convergence time, single documents exceeding ~50,000 touched lemmas, or recurring `auto_merge_enabled=True` merge-storm retries near the cap).

## 5. Rollout

1. **Online migration (D160/D161):** Create `ix_observations_profile_salience_v2`, `ix_relations_profile_subject_salience_v2`, and `ix_relations_profile_object_salience_v2` via `CREATE INDEX CONCURRENTLY` with bounded DDL lock retry. Retain the legacy `p9_16_0037` indexes in this release for D160 compatibility (drop in a subsequent cleanup release). No enum, table, or column DDL is required.
2. **Zero stage/payload/caller changes:** Existing worker handlers, `PipelineStage` routing, work-ledger payloads, readiness inspection, and component versions (`ADJUDICATOR_VERSION`, `RECONCILE_VERSION`, `FACT_LABEL_VERSION`) stay identical to `main`. Any in-flight or previously timed-out `adjudicate_supersession` or `label_relation` row picked up after deploy runs immediately on the batched, indexed §1–§2 path, and rolling back requires no draining of new stage rows.

## 6. Acceptance

1. **SQL plan and gather equivalence (PostgreSQL 18 integration):**
   - Verify `_GATHER_NEIGHBORHOOD_MANY` returns identical `(lemma, entity_id, canonical_name, first_seen, current_root)` sets to the pre-D164 `_GATHER_NEIGHBORHOOD` across boundary trigram similarities around `0.3`, 1–2 char lemmas, accented/Unicode lemmas, numeric/empty/punctuation lemmas, `NULL` lemmas, and multi-hop merged redirect chains, including when session `pg_trgm.similarity_threshold` is set to a non-default value (`0.8`) before the call.
   - Verify `EXPLAIN (ANALYZE, FORMAT JSON)` on a ≥ 1,364-entity / ≥ 3,862-lemma store uses `ix_aliases_lemma_trgm` and `ix_aliases_lemma_dm` (zero `Seq Scan on aliases`) and uses the three `*_v2` salience indexes for `_SELECT_SALIENT_FACTS`.
2. **Profile refresher unit + PostgreSQL integration:**
   - Exact equivalence of `profile_summary`, `embedding`, `embedding_model`, `embedding_input_policy_version`, `embedding_text_hash`, and `salient_facts` on batched vs single-entity refresh, including merged-member local prose, dated history windows, and optimistic revalidation conflicts.
   - Kill/failure mid-refresh (fail provider on chunk 2 of 4): assert chunk 0–1 rows remain durably committed, chunk 2 rows are fail-closed cleared (`NULL`), chunk 3 rows remain untouched, and retry makes **zero** embedding calls for chunks 0–1 while completing chunks 2–3.
   - Verify `57014` on `_LOCK_ENTITIES_BATCH` raises `ProfileRefreshContendedError`, non-lock timeouts remain `OperationalError`, and `cost_ledger` records unique `(processing_id, attempt, call_key)` across multi-chunk retries.
3. **Clusterer unit + PostgreSQL integration:**
   - Exact equivalence in `auto_merge_enabled=False` (including partial-batch busy `:obs:` lock and locked `entities` row deferring only affected lemmas while deciding uncontended lemmas in the same batch).
   - Exact equivalence in `auto_merge_enabled=True` (including mid-batch split and merge stopping the batch immediately, refreshing mutated entities via base refresher, and re-gathering for the next lemma; also test `RECLUSTER_TXN_ENTITIES` trimming and single lemma > 256 members staying atomic).
4. **Frozen corpus replay (behaviour equivalence):**
   - Replay converging profile refresh (both `auto_merge_enabled=False` and `auto_merge_enabled=True`, using recorded/deterministic embeddings — zero live provider calls) on a private clone of a frozen LoCoMo Full-v45 retained store (from the [D162 backup archive](../../benchmarks/d162.md)) or the repository's storage-capture fixture ([`live_corpus_profile.json`](../../src/tests/fixtures/storage_capture/live_corpus_profile.json) / PostgreSQL capture store), comparing pre-D164 vs D164 across every row and column of `entities` (`status`, `merged_into`, `profile_summary`, `embedding`, `embedding_model`, `embedding_input_policy_version`, `embedding_text_hash`), `aliases`, `merge_events` (modulo fresh UUIDs/timestamps), and `review_queue` (`review_id`, `status`, `candidate`, `blast_radius`, `verdict_note`). Require **zero behavioural diffs**.
5. **Measured-shape timing and query-budget test:**
   - Build a synthetic PostgreSQL 18 corpus matching the measured production shape (**1,364 active / 1,133 profiled entities**, **3,862 distinct lemmas**, neighborhoods **mean ~7.9 / max 76**) in both 0%-changed and 100%-changed modes.
   - Run the full converging refresh (`ConvergingProfileRefresher.refresh_many`) end-to-end and assert:
     - **Query budget:** the whole converging refresh issues **≤ 2,500 SQL queries** in both 0%-changed and 100%-changed modes (vs ~287,052 baseline).
     - **Local wall time:** **≤ 20 s** in 0%-changed mode (vs 893 s baseline).
     - **Simulated WAN budget (10 ms injected per-query latency):** **≤ 60 s** in 0%-changed mode (30× below the 1,800 s hosted cap), and **≤ 60 s** DB+RTT (≤ 120 s with simulated 2 s/batch embedder latency) in 100%-changed mode.
