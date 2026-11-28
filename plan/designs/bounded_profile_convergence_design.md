# Bounded converging profile refresh (D164)

**Status** Accepted (design). [Analysis, SQL plans, cost model and rejected options](../analysis/bounded_profile_convergence_analysis.md).

**Problem in plain language.** When a document adds or updates facts, the engine updates each affected entity's text profile and embedding (*profile refresh*, D95) and then checks each of those entities' name spellings against similar entities in the registry to merge duplicates or queue review proposals (*neighborhood convergence*, D21/D99). Today both run inside one unbounded worker task, checking one entity and one spelling at a time with an unindexed scan on `aliases`. On a large document over a WAN database connection, that single task issues hundreds of thousands of round trips, hits the 1,800-second task ceiling, discards its work on kill, and dead-letters.

D164 fixes both the per-unit cost and the unbounded task lifetime using the existing work ledger (`processing_state`) and existing `refresh_profile` stage, identically on self-host and hosted deployments, with zero behavioural change on the same inputs.

---

## 1. Batched incremental profile refresh (`EntityProfileRefresher`)

[`EntityProfileRefresher.refresh_many`](../../src/rememberstack/spine/profile_refresher.py#L233-L306) processes sorted target entity IDs in chunks of **`PROFILE_EMBED_BATCH_SIZE` (64, existing constant)**, completing each chunk's **prepare → embed → commit** cycle before starting the next chunk. A killed attempt therefore never discards completed chunks, never clears profiles of later chunks prematurely, and on retry skips already-committed chunks with zero embedding calls.

Each chunk executes:

1. **Batched prepare (`_prepare_batch`, one transaction):**
   - Pin timeouts in one statement: `SELECT set_config('statement_timeout', '15s', true), set_config('idle_in_transaction_session_timeout', '15s', true)`.
   - Acquire `{deployment_id}:identity-epoch` shared via `_acquire_profile_lock`.
   - Load the union of redirect-closure member IDs for all entities in the chunk in one recursive query (`_SELECT_PROFILE_MEMBER_IDS_MANY`).
   - Acquire `{deployment_id}:obs:{member_id}` for every distinct closure member in strict ascending `str(member_id)` order in one SQL statement (`FunctionScan` over `unnest(CAST(:member_ids AS uuid[]))`, passed pre-sorted; `pg_advisory_xact_lock` is `PARALLEL UNSAFE`, guaranteeing sequential acquisition in exact array order). SQLSTATE `57014` on either fixed lock statement continues to translate to `ProfileRefreshContendedError` (D157).
   - Lock and read all `entities` rows in the chunk in one statement with `ORDER BY entity_id FOR UPDATE`.
   - Load salient facts for all `active`/`merged` rows in one call to the existing [`_load_salient_facts_many`](../../src/rememberstack/spine/profile_refresher.py#L666-L712) (deduplicating input IDs).
   - Classify each entity identically to `_prepare`: missing, inactive/empty (clear), already current (no-op), or stale/missing vector (clear and queue for embed).
   - Execute one batched `_CLEAR_PROFILE_MANY` (`WHERE entity_id = ANY(...) AND num_nonnulls(...) > 0`) for all empty and stale rows in this chunk before committing. **Fail-closed semantics are preserved:** no stale vector remains readable while the unlocked embedding call is in flight.
2. **Unlocked embedding call:** Embed the chunk's stale inputs (≤ 64 texts) outside any transaction and meter with `call_key = f"{call_key}:batch:{batch[0][0]}:optimistic:{attempt}"`. Because chunks are disjoint and attempts increment monotonically, `(deployment_id, processing_id, attempt, call_key)` remains unique on `cost_ledger` (D67).
3. **Batched revalidation and commit (`_commit_batch_if_current`, one transaction):** Reacquire timeouts, `identity-epoch` shared, closures, sorted `:obs:` locks, `entities ... ORDER BY entity_id FOR UPDATE`, and `_load_salient_facts_many`. Discard any vector whose reconstructed `input_hash` changed (retry up to `PROFILE_REFRESH_MAX_ATTEMPTS = 3`, raising `ProfileRefreshContendedError` on exhaustion), clear any entity that became empty/inactive, and write all still-current profiles in one batched `UPDATE entities ... FROM unnest(...)`.

## 2. Indexed batched neighborhood gather and attestation (`EntityClusterer`)

### 2.1 SQL plan fix for `_GATHER_NEIGHBORHOOD` and salience indexes

- **`_GATHER_NEIGHBORHOOD_MANY` (zero new `aliases` indexes):** Pin `SET LOCAL pg_trgm.similarity_threshold = 0.3` once per clustering transaction and gather neighborhoods for a batch of lemmas (`unnest(CAST(:lemmas AS text[]))`) via `CROSS JOIN LATERAL` over a `UNION` of two GIN-indexable branches:
  1. Trigram branch: `aliases.deployment_id = :deployment_id AND aliases.normalized_lemma % input.lemma AND similarity(aliases.normalized_lemma, input.lemma) >= 0.3` — uses existing `ix_aliases_lemma_trgm` (`gin_trgm_ops`).
  2. Phonetic branch: `aliases.deployment_id = :deployment_id AND daitch_mokotoff(aliases.normalized_lemma) && daitch_mokotoff(input.lemma)` — uses existing `ix_aliases_lemma_dm`.
  Each branch feeds `reached` (`entities.status IN ('active', 'merged')`) and the existing recursive redirect-root walk `up`. As proven in the [analysis](../analysis/bounded_profile_convergence_analysis.md#21-_gather_neighborhood-bypasses-both-existing-gin-indexes-on-aliases), `%` at threshold `0.3` is exact over IEEE-754 `float4` `similarity()` outputs.
- **Salience partial indexes (online additive migration):** Add three partial indexes matching [`_SELECT_SALIENT_FACTS`](../../src/rememberstack/spine/profile_refresher.py#L853-L894) (`WHERE invalidated_at IS NULL AND evidence_count > 0`, without the obsolete `valid_until IS NULL` filter from `p9_16_0037`):
  - `ix_observations_profile_salience_v2` on `observations (deployment_id, subject_entity_id, evidence_count DESC, updated_at DESC, observation_id)`
  - `ix_relations_profile_subject_salience_v2` on `relations (deployment_id, subject_entity_id, evidence_count DESC, updated_at DESC, relation_id)`
  - `ix_relations_profile_object_salience_v2` on `relations (deployment_id, object_entity_id, evidence_count DESC, updated_at DESC, relation_id)`

### 2.2 Batched neighborhood attestation and decision transactions

[`EntityClusterer`](../../src/rememberstack/spine/clustering.py#L41) evaluates a sorted lemma slice in transactions bounded by two starting code constants: **`RECLUSTER_TXN_LEMMAS = 64`** lemmas and **`RECLUSTER_TXN_ENTITIES = 256`** distinct neighborhood entities (a single lemma whose own neighborhood exceeds 256 members still runs atomically as one 1-lemma transaction so joint re-decision is never split).

Within one transaction over pending lemmas $\ell_1, \dots, \ell_k$ ($k \le 64$):

1. Pin `SET LOCAL pg_trgm.similarity_threshold = 0.3`.
2. Acquire the neighborhood lock and `identity-epoch` lock according to mutation policy (unchanged from D99):
   - **`auto_merge_enabled=True`**: blocking `{deployment}:cluster` exclusive, then `{deployment}:identity-epoch` exclusive.
   - **`auto_merge_enabled=False`** (default): batched nonblocking `pg_try_advisory_xact_lock` on `{deployment}:cluster:{lemma}` for $\ell_1, \dots, \ell_k$ in one statement (dropping any lemma already owned by another worker, identical coalescing), then `{deployment}:identity-epoch` shared.
3. Run `_GATHER_NEIGHBORHOOD_MANY` for the acquired lemmas in one statement. Discard lemmas with `< 2` members. Walk the remaining lemmas in order, keeping the prefix whose union of member IDs $U$ stays $\le 256$ (always keeping at least the first lemma); any trailing lemmas carry over to the next transaction.
4. **Batched attestation (eliminates the ~27× per-entity reload):**
   - Load closures $M(e)$ for all $e \in U$ in one `_SELECT_PROFILE_MEMBER_IDS_MANY` query; let $C = \bigcup_{e \in U} M(e)$.
   - Lock every $m \in \text{sorted}(C, \text{key=str})$ in one statement:
     - `auto_merge_enabled=True`: blocking `pg_advisory_xact_lock` over pre-sorted `unnest(C)`, followed by `SELECT ... FROM entities WHERE ... ORDER BY entity_id FOR UPDATE`.
     - `auto_merge_enabled=False`: nonblocking `pg_try_advisory_xact_lock` over pre-sorted `unnest(C)` returning `(member_id, acquired)`, followed by `SELECT ... FROM entities WHERE ... ORDER BY entity_id FOR SHARE SKIP LOCKED`. Any lemma $\ell$ touching an unacquired closure member or a skipped `entities` row defers independently (`NeighborhoodReport(members=len(N(l)))`) without aborting uncontended lemmas in the batch.
   - Let $U_{\text{ok}}$ be the distinct entities of all surviving lemmas. Load salient facts once per entity via `_load_salient_facts_many` (in chunks of 64 if $|U_{\text{ok}}| > 64$), compute `current_profile_ids` in Python once per entity, fetch vectors once via `self._entity_index.entity_vectors(...)` (preserving the D61 port), and load `resolution_exclusions` once for $U_{\text{ok}}$.
5. **Decision loop in ascending `normalized_lemma` order:** For each surviving lemma $\ell$ in order, slice `vectors` and `exclusions` to $N(\ell)$, run the unchanged `_hac_pieces`, `_split_disagreeing_members` (when `auto_merge_enabled=True`), `_proposals`, and `_queue_for_review`.
   - When `auto_merge_enabled=False`, no identity mutation occurs, so every lemma in the batch finishes in the single transaction.
   - When `auto_merge_enabled=True`, if lemma $\ell_j$ produces any split or merge (`changed_entity_ids` non-empty), stop the batch immediately after $\ell_j$, compute `refresh_entity_ids = profile_refresh_targets(changed_entity_ids)`, commit, run the non-recursive base `self._profile_refresher.refresh_many(entity_ids=refresh_entity_ids)` outside the transaction (identical to today), and open a fresh transaction starting at $\ell_{j+1}$.

## 3. Bounded ledger continuation via `PipelineStage.REFRESH_PROFILE`

### 3.1 Deterministic task budgets (no wall-clock branching, no new config knobs)

Every ledger task executes at most one bounded convergence slice defined by pure deterministic code constants (starting points to be measured; no runtime knobs added):

| Constant | Starting value | Governs | Worst-case WAN time |
|---|---:|---|---:|
| `PROFILE_REFRESH_SLICE_LIMIT` | **256** entities (4×64 chunks) | `refresh` phase per task | ~0.5 s (0 changed), ~10 s (256 changed), ~125 s (3× retries + slow 10 s embedder) |
| `RECLUSTER_SLICE_LEMMAS` | **256** lemmas (4×64 batches) | `recluster` phase per task | ~1–3 s (0 merges) |
| `RECLUSTER_SLICE_MERGE_REFRESH_LIMIT` | **64** merge-refreshed entities | early lemma-boundary stop in `recluster` | ~25–45 s (auto-merge storm) |

Worst-case per-task latency stays **≤ 125 s** (typical **1–10 s**) — more than **14× below** the 1,800 s Cloud Tasks / Cloud Run ceiling — regardless of corpus size, with identical slice boundaries on local, self-host, and hosted runs.

### 3.2 Inline-first slice 0 and `REFRESH_PROFILE` continuation chain

`PipelineStage.REFRESH_PROFILE` (`"refresh_profile"`) already exists in the PostgreSQL `pipeline_stage` enum (`p0_02_0001`), [`PipelineStage`](../../src/rememberstack/model/queue.py#L36), and [`UNLANED_STAGES`](../../src/rememberstack/spine/catalog_contract.py#L336). D164 registers `RefreshProfileHandler` for `PipelineStage.REFRESH_PROFILE` and adds it to `_SUPPORTED_WORKER_STAGES` in [`profiles/selfhost.py`](../../src/rememberstack/profiles/selfhost.py#L109-L140), placing it in `WORKER_CLASSES["llm"]` and `run_task(context, processing_id)` identically on self-host and hosted deployments.

**Callers (`AdjudicateSupersessionHandler`, `ReconcileHandler`, `LabelFactsHandler`, `AdjudicateObservationsHandler`, `ForgetHandler`):**

1. Resolve the sorted target set `targets = profile_refresh_targets(...)` (same SQL as today).
2. Run **slice 0 inline**:
   - Refresh `targets[:256]` (committing each 64-entity chunk).
   - If `len(targets) <= 256` and `converge=True`: also run up to 256 lemmas of `recluster` over the evidence-bearing refreshed entities (stopping early at `RECLUSTER_SLICE_MERGE_REFRESH_LIMIT = 64`).
3. If all work finished in slice 0 (all single-entity and small-document work): return the handler's ordinary `HandlerOutcome` with **zero** `REFRESH_PROFILE` rows created.
4. If work remains (either `len(targets) > 256` or more lemmas remain after slice 0): return a `follow_up` `EnqueueWork` for `PipelineStage.REFRESH_PROFILE` step 1 (committed atomically with the caller's completion in `WorkLedger.complete`), deferring any downstream pipeline stages (`RECONCILE` from `AdjudicateSupersessionHandler`; `REVIEW_FACT_WINDOWS` + `LABEL_RELATION` from `ReconcileHandler`) into `on_complete_follow_up` so downstream stage order is preserved. `AdjudicateObservationsHandler` keeps its `EntityObsFlushBarrier` on its own completion and `ForgetHandler` keeps its next quiet-period sweep on its own completion (`converge=False`, `on_complete_follow_up=()`).

Synchronous non-worker callers (`DocumentArchiver`, `ReviewQueue`, `EntityClusterer.unmerge`, `EntityProfileRefresher.backfill`, and direct calls to `ConvergingProfileRefresher.refresh*`) automatically use the Layer 1/2 batched implementations and loop slices to completion synchronously.

### 3.3 Work key, O(1) continuation payload, readiness, and contention

- **Idempotency key (`processing_state` uniqueness):**
  - `target_kind`, `target_id`, `content_hash`: inherited from the originating work row.
  - `stage`: `PipelineStage.REFRESH_PROFILE`; `lane`: `None` (unlaned per D67/`UNLANED_STAGES`).
  - `component_version`: `f"profile-convergence-v1:{origin_processing_id.hex}:{phase}:{step}"` (`phase` ∈ `{"refresh", "recluster"}`, 1-based `step`). Distinct originating stages (`adjudicate_supersession`, `reconcile`, `label_relation`) on the same `version_id` have distinct `origin_processing_id` values and never collide; retries of any step produce the exact same key and deduplicate via `ON CONFLICT DO NOTHING`.
- **Frozen target set with O(1) continuation payloads:**
  - **Step 1** stores the frozen sorted `entity_ids` (all `targets` if continuing in `refresh`, or only `has_evidence` IDs if entering directly in `recluster`), plus `origin_processing_id`, `call_key_prefix`, `converge`, `phase`, `step`, `after_entity_id`, `after_lemma`, and serialized `on_complete_follow_up` (`EnqueueWork` dicts).
  - **Steps $k \ge 2$** omit `entity_ids` and store `"entity_ids_from_processing_id": str(step1_processing_id)` (~300 bytes/row regardless of entity count), reading `payload->'entity_ids'` once by primary key on `processing_state`.
  - When the last `refresh` slice finishes and `converge=True`, it transitions to `phase = "recluster", step = 1, after_lemma = None`. Each `recluster` slice selects the next `256 + 1` distinct `normalized_lemma` (`> after_lemma`, `ORDER BY normalized_lemma` under the column's database collation) from `aliases` joined to `entities` for the frozen `entity_ids` where `entities.status IN ('active', 'merged') AND entities.embedding IS NOT NULL`. In isolation this matches `result.has_evidence == True` exactly (because `_terminal_profile_result` clears `embedding` whenever `has_evidence == False`); under concurrency, if another writer cleared an entity's profile between phases, `current_profile_entity_ids` would already exclude its unprofiled row and that concurrent writer's own profile refresh owns the subsequent nomination.
  - When the final slice finishes, `RefreshProfileHandler` returns `HandlerOutcome(follow_up=on_complete_follow_up)` after validating that every follow-up matches `work.deployment_id` and its stage is in `{RECONCILE, LABEL_RELATION, REVIEW_FACT_WINDOWS}` (rejecting malformed payloads with `NonRetryableHandlerError`).
- **D159 Forget interaction:** Version-targeted `REFRESH_PROFILE` rows carry `target_kind = 'document_version'` and `target_id = version_id`, matching [`FORGOTTEN_WORK`](../../src/rememberstack/spine/work_ledger.py#L2121-L2146) automatically: a forget skips pending rows and scrubs `payload = NULL` (including `after_lemma`). If an already-running step $k \ge 2$ reads step 1's row and finds `payload IS NULL`, it exits cleanly as a no-op without raising. `FORGET`'s own refresh-only `REFRESH_PROFILE` rows (`target_kind = 'forget'`, `converge=False`) carry only UUIDs and are untouched by `FORGOTTEN_WORK`.
- **Pipeline readiness ([`readiness.py`](../../src/rememberstack/spine/readiness.py)):** Keep `REFRESH_PROFILE` out of `_expected_components()` (like `CROSSREF` and `REVIEW_FACT_WINDOWS`) so pre-D164 versions and inline-completed versions stay `ready=True`. Extend `PipelineReadinessCatalog.inspect` to query existing `REFRESH_PROFILE` rows with `target_kind = 'document_version'` for `lookup_ids`: while any such row is `pending`, `running`, `failed`, or `dead_letter`, the version's `ready` is `False` and its worst-status `refresh_profile` entry is surfaced (including as a dead-letter blocker for unscheduled downstream stages). Because `WorkLedger.complete` commits completion and follow-up insertion in one transaction, there is zero race window between `LABEL_RELATION` succeeding and `REFRESH_PROFILE` existing.
- **Contention policy:** Slice 0 retains each caller's existing `ProfileRefreshContendedError` handling (catch-and-warn in `AdjudicateObservationsHandler`, `AdjudicateSupersessionHandler`, `ReconcileHandler` — still returning their normal downstream `follow_up` such as `RECONCILE` or `LABEL_RELATION` so the pipeline never stalls — and propagate in `LabelFactsHandler`). Inside `RefreshProfileHandler`, `ProfileRefreshContendedError` propagates as an ordinary retryable ledger failure (no paid extraction/normalization is replayed, and completed chunks stay committed).

## 4. Lock hierarchy, fail-closed invariants, and behavioural equivalence

| Lock | Mode & order | What it still protects |
|---|---|---|
| `{dep}:cluster` / `{dep}:cluster:{lemma}` | 1st. Blocking exclusive (`auto_merge=True`) / nonblocking try-lock (`auto_merge=False`) | Serializes auto-merge mutations globally; coalesces concurrent proposal passes per lemma. |
| `{dep}:identity-epoch` | 2nd. Exclusive (`auto_merge=True`, `unmerge`, `apply_merge`) / shared (refresh, `auto_merge=False`, `application_block`, `resolver`) | Freezes `entities.status` and `merged_into` redirect topology across closure reads and mutations. |
| `{dep}:obs:{member_id}` | 3rd. Strict ascending `str(member_id)` order (blocking in refresh/`auto_merge=True`; nonblocking try-lock in `auto_merge=False`) | Serializes fact/profile mutations per closure member; identical global total order prevents advisory-lock cycles. |
| `entities` row lock | 4th. `ORDER BY entity_id` (`FOR UPDATE` in refresh/`auto_merge=True`; `FOR SHARE SKIP LOCKED` in `auto_merge=False`) | Serializes against `enqueue_fact_projection_repair` clearing a relation's `object` profile under `:obs:{subject_root}`; ascending PK order prevents row-lock deadlocks. |

**Equivalence analysis:**

- **Isolated execution (same inputs, no concurrent writers — benchmarks, deterministic tests):**
  1. `EntityProfileRefresher`: identical target set, identical `_SELECT_SALIENT_FACTS` ranking (`PARTITION BY profile_entity_id`), identical `profile_summary`, `profile_input`, `input_hash`, and vectors.
  2. `EntityClusterer`: `_GATHER_NEIGHBORHOOD_MANY` returns the exact same member sets as `_GATHER_NEIGHBORHOOD`; lemmas run in the exact same ascending `normalized_lemma` order; `vectors`, `exclusions`, `_hac_pieces`, `_proposals`, and `_queue_for_review` receive identical inputs; in `auto_merge_enabled=True`, any split or merge immediately ends the transaction, commits, and runs base `refresh_many` before the next lemma re-gathers, so every subsequent lemma sees the exact post-merge, post-refresh state.
  3. Continuation slicing: freezing `entity_ids` on step 1 ensures the exact same entity and lemma sets are traversed as in a single call, with no extra lemmas introduced by mid-run merges.
- **Concurrent writers (production multi-worker ingestion):**
  - *Inter-slice delay:* The current engine already releases all locks between every lemma (`recluster_neighborhood` opens one transaction per lemma). Splitting into sequential ledger tasks widens the inter-lemma gap at every 256th lemma, which allows concurrent writers to commit new facts/entities between slices. By [`registries_design.md` §6](registries_design.md#6-clustering--reversibility-d21), joint 1-hop neighborhood re-decision (nDR) is arrival-order-independent: a fact landing before slice $k+1$ is jointly decided in slice $k+1$, while a fact landing after slice $k$ triggers its own profile publication and lemma nomination ([`entity_identity_and_retrieval_design.md` §3.3.1](entity_identity_and_retrieval_design.md#331-profile-publication-is-the-convergence-boundary)). Proposals deduplicate on deterministic `review_id`, and already-applied merges are no-ops.
  - *Batched transaction scope:* Holding locks for up to 64 lemmas / 256 entities (~50–150 ms) is shorter than the previous single-lemma unindexed transaction (~200–600 ms) and preserves the identical lock hierarchy; in `auto_merge_enabled=False`, nonblocking `try_lock` + `FOR SHARE SKIP LOCKED` defers only lemmas touching a busy member, preserving D99's nonblocking coalescing contract.
- **Reuse boundary (D56):** No extraction, chunking, embedding-input policy, normalizer, or resolver version or identity key changes. No re-embedding or re-extraction is triggered.

## 5. Rollout

1. **Online migration (D160/D161):** Create `ix_observations_profile_salience_v2`, `ix_relations_profile_subject_salience_v2`, and `ix_relations_profile_object_salience_v2` via `CREATE INDEX CONCURRENTLY` with bounded DDL lock retry. Retain the legacy `p9_16_0037` indexes in this release for D160 compatibility (drop in a subsequent cleanup release). No enum, table, or column DDL is required (`refresh_profile` already exists in `pipeline_stage`).
2. **In-flight tasks and retries:** Existing stage payloads and component versions (`ADJUDICATOR_VERSION`, `RECONCILE_VERSION`, `FACT_LABEL_VERSION`) are unchanged. A new worker picking up an old in-flight or previously timed-out `adjudicate_supersession` (including legacy `relation_ids` payloads) or `label_relation` row executes it immediately under D164's bounded path.
3. **Mixed-version deploy and rollback:** During a rolling deploy, old self-host workers do not include `REFRESH_PROFILE` in `WORKER_CLASSES["llm"]` and never claim `REFRESH_PROFILE` rows. On hosted Cloud Run, standard atomic revision cutover routes all dispatches to the new revision; if an old revision ever receives a `REFRESH_PROFILE` dispatch, [`run_task`](../../src/rememberstack/profiles/selfhost.py#L1632-L1635) rejects it before `claim_one`, so Cloud Tasks retries without consuming a ledger attempt. Rolling back after `REFRESH_PROFILE` rows exist requires letting in-flight `REFRESH_PROFILE` rows drain before removing the handler.

## 6. Acceptance

1. **SQL plan and gather equivalence (PostgreSQL 18 integration):**
   - Verify `_GATHER_NEIGHBORHOOD_MANY` returns identical `(lemma, entity_id, canonical_name, first_seen, current_root)` sets to the pre-D164 `_GATHER_NEIGHBORHOOD` across boundary trigram similarities around `0.3`, 1–2 char lemmas, accented/Unicode lemmas, numeric/empty lemmas, and multi-hop merged redirect chains, including when session `pg_trgm.similarity_threshold` is set to a non-default value (`0.8`) before the call.
   - Verify `EXPLAIN (ANALYZE, FORMAT JSON)` on a ≥ 1,364-entity / ≥ 3,862-lemma store uses `ix_aliases_lemma_trgm` and `ix_aliases_lemma_dm` (zero `Seq Scan on aliases`) and uses the three `*_v2` salience indexes for `_SELECT_SALIENT_FACTS`.
2. **Profile refresher unit + PostgreSQL integration:**
   - Exact equivalence of `profile_summary`, `embedding`, `embedding_model`, `embedding_input_policy_version`, `embedding_text_hash`, and `salient_facts` on batched vs single-entity refresh, including merged-member local prose, dated history windows, and optimistic revalidation conflicts.
   - Kill/failure mid-refresh (fail provider on chunk 2 of 4): assert chunk 0–1 rows remain durably committed, chunk 2 rows are fail-closed cleared (`NULL`), chunk 3 rows remain untouched, and retry makes **zero** embedding calls for chunks 0–1 while completing chunks 2–3.
   - Verify `57014` on `_LOCK_ENTITIES_BATCH` raises `ProfileRefreshContendedError`, non-lock timeouts remain `OperationalError`, and `cost_ledger` records unique `(processing_id, attempt, call_key)` across multi-chunk retries.
3. **Clusterer unit + PostgreSQL integration:**
   - Exact equivalence in `auto_merge_enabled=False` (including partial-batch busy `:obs:` lock and locked `entities` row deferring only affected lemmas while deciding uncontended lemmas in the same batch).
   - Exact equivalence in `auto_merge_enabled=True` (including mid-batch split and merge stopping the batch immediately, refreshing mutated entities via base refresher, and re-gathering for the next lemma; also test `RECLUSTER_TXN_ENTITIES` trimming and single lemma > 256 members staying atomic).
4. **Ledger continuation, readiness, and D159 forget (PostgreSQL integration):**
   - Multi-slice overflow from `AdjudicateSupersessionHandler`, `ReconcileHandler`, `LabelFactsHandler`, `AdjudicateObservationsHandler`, and `ForgetHandler`: verify step-1 frozen `entity_ids`, step-$k$ O(1) payload reference, atomic `on_complete_follow_up` enqueue only on the final slice, and zero re-execution of completed slices after a simulated kill/retry on slice $k$.
   - Verify `PipelineReadinessCatalog.inspect` reports `ready=False` across every intermediate slice and on `REFRESH_PROFILE` dead-letter, flips to `ready=True` on final slice completion, and keeps pre-D164 versions with zero `REFRESH_PROFILE` rows `ready=True`.
   - Verify D159 `FORGET` arriving mid-chain skips pending `REFRESH_PROFILE` rows, scrubs `payload = NULL`, and causes an already-running step $k \ge 2$ to exit cleanly.
5. **Frozen corpus replay (behaviour equivalence):**
   - Replay converging profile refresh (both `auto_merge_enabled=False` and `auto_merge_enabled=True`, using recorded/deterministic embeddings — zero live provider calls) on a private clone of a frozen LoCoMo Full-v45 retained store (from the [D162 backup archive](../../benchmarks/d162.md)) or the repository's storage-capture fixture ([`live_corpus_profile.json`](../../src/tests/fixtures/storage_capture/live_corpus_profile.json) / PostgreSQL capture store), comparing pre-D164 vs D164 across every row and column of `entities` (`status`, `merged_into`, `profile_summary`, `embedding`, `embedding_model`, `embedding_input_policy_version`, `embedding_text_hash`), `aliases`, `merge_events` (modulo fresh UUIDs/timestamps), and `review_queue` (`review_id`, `status`, `candidate`, `blast_radius`, `verdict_note`). Require **zero behavioural diffs**.
6. **Synthetic timing and budget qualification:**
   - Build a synthetic PostgreSQL 18 corpus matching the measured production shape (1,364 active entities, 1,133 profiled entities, 3,862 distinct lemmas, neighborhoods mean ~7.9 / max 76) in both 0%-changed and 100%-changed modes.
   - Run the full continuation sequence end-to-end, asserting: (a) every ledger task issues **≤ 100 SQL queries** (proving WAN round-trip latency stays ≤ 1–2 s/task at 10 ms/RTT), (b) local wall time per task stays **≤ 5 s** (and total end-to-end **≤ 60 s** vs 893 s baseline), and (c) with a 10 ms/query artificial latency wrapper simulating PgBouncer WAN RTT, every individual task finishes well inside the **120 s** target budget (and 15× below the 1,800 s hard cap).
