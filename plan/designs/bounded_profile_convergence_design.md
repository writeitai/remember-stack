# Batched converging profile refresh (D164)

**Status** Accepted; implemented. [Analysis, SQL plans, exactness proofs, and cost model](../analysis/bounded_profile_convergence_analysis.md).

> **D166 partial supersession (accepted on merge; not implemented).** Neighborhood
> convergence no longer runs inside profile refresh or any worker stage: the
> profile refresher records changed entities in a needs-identity-check set and a
> periodic job decides identity with Jev pair verdicts
> ([design](periodic_identity_convergence_design.md)). Superseded here: the
> neighborhood half of §2.2 (batched attestation and HAC decision transactions),
> the clustering rows of §3, the clustering part of §4's residual bound, and the
> clusterer acceptance items in §6. Still binding: §1 batched profile refresh, the
> §2.1 indexed gather SQL (now used by D166 nomination) and salience indexes, the
> §5 rollout, and the refresher acceptance items.

**Problem in plain language.** When a document adds or updates facts, the engine updates each affected entity's text profile and embedding (*profile refresh*, D95) and then checks each of those entities' name spellings against similar entities in the registry to merge duplicates or queue review proposals (*neighborhood convergence*, D21/D99). Today both paths query PostgreSQL one entity and one spelling at a time, bypass both existing blocking indexes on `aliases` (causing a full table scan per spelling), and cannot use the stale partial salience indexes on `observations` and `relations`. On a large document over a WAN database connection, one worker task issues hundreds of thousands of round trips, hits the 1,800-second hosted task ceiling, discards all work on kill, and dead-letters.

D164 fixes those root causes directly inside `EntityProfileRefresher` and `EntityClusterer` — identically on self-host and hosted deployments — with zero changes to callers, worker stages, payloads, component versions, or observable identity/retrieval behaviour. D166 then removes neighborhood convergence from the refresh path altogether; the clusterer parts below remain only as the record of D164's measured execution and point to their successor.

---

## 1. Batched profile refresh (`EntityProfileRefresher`)

[`EntityProfileRefresher.refresh_many`](../../src/rememberstack/spine/profile_refresher.py#L233-L306) keeps the existing outer optimistic loop (`attempt` in `1..PROFILE_REFRESH_MAX_ATTEMPTS`, where `PROFILE_REFRESH_MAX_ATTEMPTS = 3`), replacing per-entity transactions with batched 64-entity prepare transactions followed by per-64-text-batch embed and commit transactions:

1. **All-targets batched prepare pass (`_prepare_batch`, one transaction per 64-entity chunk):**
   Walk all `pending` target entity IDs (sorted ascending from `profile_refresh_targets`) in chunks of **`PROFILE_EMBED_BATCH_SIZE` (64, existing constant)**, committing each chunk's transaction before starting the next chunk (~0.6 s locally / ~2.2 s WAN across all 1,133 entities in the measured job):
   - Pin timeouts in one statement: `SELECT set_config('statement_timeout', '15s', true), set_config('idle_in_transaction_session_timeout', '15s', true)`.
   - Acquire `{deployment_id}:identity-epoch` shared via `_acquire_profile_lock`.
   - Load the union of redirect-closure member IDs for all entities in the chunk in one recursive query (`_SELECT_PROFILE_MEMBER_IDS_MANY`).
   - Build exact `{deployment_id}:obs:{member_id}` lock key strings in Python for every distinct closure member, sort them in strict ascending string order, and acquire them in one SQL statement (`_LOCK_KEYS_BATCH`: `SELECT pg_advisory_xact_lock(hashtextextended(lock_key, 0)) FROM unnest(CAST(:keys AS text[])) AS k(lock_key)`; `FunctionScan` emits rows in array order and `pg_advisory_xact_lock` is `VOLATILE` and `PARALLEL UNSAFE`, guaranteeing sequential acquisition in exact array order with byte-identical key strings to `_LOCK_ENTITY`).
   - **Lock-wait budget and contention handling:** The existing `statement_timeout = '15s'` covers the entire chunk's `_LOCK_KEYS_BATCH` statement (15 s total across the chunk rather than 15 s per individual lock). This is accepted deliberately: it preserves the exact SQLSTATE `57014` → `ProfileRefreshContendedError` translation on the fixed advisory-lock statements (D99/D157) without introducing `lock_timeout` (`55P03`) side effects on later `FOR NO KEY UPDATE` reads, and caps worst-case wait at 15 s per chunk instead of up to 64 × 15 s. If any prepare chunk raises `ProfileRefreshContendedError` on a lock timeout, record the first error, **continue preparing all remaining chunks** so every uncontended chunk still commits its fail-closed clears, and raise that `ProfileRefreshContendedError` once the prepare pass finishes (without calling the embedder).
   - Lock and read all `entities` rows in the chunk in one statement with `ORDER BY entity_id FOR NO KEY UPDATE` (lock strength: see the `entities` row in the lock table below).
   - Load salient facts for all `active`/`merged` rows in one call to the existing [`_load_salient_facts_many`](../../src/rememberstack/spine/profile_refresher.py#L666-L712) (deduplicating input IDs).
   - Classify each entity identically to `_prepare`: missing, inactive/empty (clear), already current (no-op), or stale/missing vector (clear and append `(entity_id, _PreparedProfile)` to `prepared`).
   - Execute one batched `_CLEAR_PROFILE_MANY` (`WHERE entity_id = ANY(...) AND num_nonnulls(...) > 0 RETURNING entity_id`) for all empty/inactive and stale rows in this chunk before committing (omitted when no row needs clearing; `RETURNING entity_id` gives exact `updated=(entity_id in cleared_ids)` for empty/inactive rows, matching `_terminal_profile_result`).
   - **Fail-closed invariant preserved verbatim:** Because every prepare chunk commits before the first embedding call begins, **every stale or empty target across the entire call is fail-closed cleared (`NULL`)** before any provider failure, worker kill, or optimistic exhaustion can occur — preserving the contract relied on by [`_run_profile_refresh`](../../src/rememberstack/workers/e3.py#L81-L95) and [`reconcile.py:273`](../../src/rememberstack/workers/reconcile.py#L273) when they swallow `ProfileRefreshContendedError`.
2. **Unlocked embedding + batched commit per 64-text batch:**
   Pack the collected `prepared` list into dense batches of **`PROFILE_EMBED_BATCH_SIZE` (64)** — producing **byte-identical** `EmbeddingRequest.texts` batches and `call_key = f"{call_key}:batch:{batch[0][0]}:optimistic:{attempt}"` values as pre-D164 [`refresh_many`](../../src/rememberstack/spine/profile_refresher.py#L261-L277) (preserving `cost_ledger` uniqueness on `(deployment_id, processing_id, attempt, call_key)`, D67). For each batch:
   - Embed the batch (≤ 64 texts) outside any transaction and meter with that exact `call_key`.
   - **Batched revalidation and commit (`_commit_batch_if_current`, one transaction):** Reacquire timeouts (`15s`), `identity-epoch` shared, closures, pre-sorted `text[]` `:obs:` locks (`_LOCK_KEYS_BATCH`), `entities ... ORDER BY entity_id FOR NO KEY UPDATE`, and `_load_salient_facts_many`. Classify every entity in the batch identically to [`_commit_if_current`](../../src/rememberstack/spine/profile_refresher.py#L170-L231):
     - *Missing, inactive, or empty facts:* clear any non-null profile columns in one `_CLEAR_PROFILE_MANY ... RETURNING entity_id` (recording `updated=(entity_id in cleared_ids)`, `has_evidence=False`, `input_hash=None`, `salient_facts=()`).
     - *Drifted `input_hash`:* collect `entity_id` into `retry` (discarding the stale vector).
     - *Already current at commit time* (`_profile_is_current(...) == True`, e.g., populated by a concurrent refresher while locks were released): **skip** writing the row and record `ProfileRefreshResult(entity_id=..., updated=False, has_evidence=True, input_hash=current.input_hash, salient_facts=facts)` (matching [`profile_refresher.py:196-208`](../../src/rememberstack/spine/profile_refresher.py#L196-L208)).
     - *Needs write:* write all remaining rows in one batched `UPDATE entities ... FROM unnest(...) WHERE entities.deployment_id = :deployment_id AND entities.entity_id = payload.entity_id AND entities.status IN ('active', 'merged') RETURNING entities.entity_id`, assert the returned ID set equals the exact expected update ID set — raising `RuntimeError` on any mismatch (matching `_commit_if_current`'s `rowcount != 1` guard at [`profile_refresher.py:209-224`](../../src/rememberstack/spine/profile_refresher.py#L209-L224)) — and record `updated=True` for those rows before committing.
   - Completed 64-text batches therefore commit durably as each provider call returns: a provider failure or kill on batch $k$ preserves batches $0..k-1$, leaves batches $k..m$ fail-closed cleared (`NULL`), and on retry skips already-current profiles from batches $0..k-1$ with zero embedding calls.
3. **Optimistic retry:** If `retry` is non-empty, set `pending = tuple(retry)` and run the next attempt (up to `PROFILE_REFRESH_MAX_ATTEMPTS = 3`), raising `ProfileRefreshContendedError` on exhaustion with every stale target already cleared.

## 2. Indexed batched neighborhood gather and attestation (`EntityClusterer`)

### 2.1 SQL plan fix for `_GATHER_NEIGHBORHOOD` and salience indexes

- **`_GATHER_NEIGHBORHOOD_MANY` (zero new `aliases` indexes):** Pin `SELECT set_config('pg_trgm.similarity_threshold', '0.3', true)` once per clustering transaction (matching [`query_engine.py:6017-6019`](../../src/rememberstack/surfaces/query_engine.py#L6017-L6019), overriding any prior session setting and reverting automatically on commit/rollback for PgBouncer transaction pooling) and gather neighborhoods for a batch of lemmas (`unnest(CAST(:lemmas AS text[]))`) via `CROSS JOIN LATERAL` over a `UNION` of two GIN-indexable branches:
  1. Trigram branch: `aliases.deployment_id = :deployment_id AND aliases.normalized_lemma % input_lemmas.lemma AND similarity(aliases.normalized_lemma, input_lemmas.lemma) >= 0.3` — uses existing `ix_aliases_lemma_trgm` (`gin_trgm_ops`, [`p0_02_0003:69`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L69)).
  2. Phonetic branch: `aliases.deployment_id = :deployment_id AND daitch_mokotoff(aliases.normalized_lemma) && daitch_mokotoff(input_lemmas.lemma)` — uses existing `ix_aliases_lemma_dm` ([`p0_02_0003:70`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L70)).
  Each branch feeds `reached` (`entities.status IN ('active', 'merged')`) and the existing recursive redirect-root walk `up` keyed by `(lemma, origin_id)`. The [analysis](../analysis/bounded_profile_convergence_analysis.md#21-_gather_neighborhood-bypasses-both-existing-gin-indexes-on-aliases) proved exact row-set equivalence with the per-lemma gather it replaced across IEEE-754 `float4` boundary values around `0.3`, arbitrary prior `pg_trgm.similarity_threshold` session state, `NULL` and empty/punctuation lemmas, 1–2 char lemmas, and the phonetic branch. Under D166 the gather lives in [`identity_merges.py`](../../src/rememberstack/spine/identity_merges.py) as `GATHER_NEIGHBORHOOD_MANY`, projected to `(lemma, current root, best similarity)`; [`test_gather_matches_a_per_lemma_oracle`](../../src/tests/spine/test_identity_convergence_pg.py) keeps that row-set equivalence against a straightforward per-lemma query, and `test_nomination_plans_use_the_indexes` checks both GIN indexes on a representative batch.
- **Salience partial indexes (online concurrent migration on plain tables):** The three partial indexes created in [`p9_16_0037_entity_profile_projection.py:43-68`](../../src/rememberstack/spine/migrations/versions/p9_16_0037_entity_profile_projection.py#L43-L68) carry `WHERE invalidated_at IS NULL AND valid_until IS NULL AND evidence_count > 0`, whereas [`_SELECT_SALIENT_FACTS`](../../src/rememberstack/spine/profile_refresher.py#L852-L894) filters only `WHERE invalidated_at IS NULL AND evidence_count > 0` (so completed world periods stay in profiles; quoted verbatim in [analysis §2.2](../analysis/bounded_profile_convergence_analysis.md#22-stale-partial-salience-indexes-on-observations-and-relations)). Both `observations` ([`p0_02_0004:290-318`](../../src/rememberstack/spine/migrations/versions/p0_02_0004_claims_facts_evidence.py#L290-L318)) and `relations` ([`p0_02_0004:171-205`](../../src/rememberstack/spine/migrations/versions/p0_02_0004_claims_facts_evidence.py#L171-L205)) are **plain heap tables** (`pg_class.relkind = 'r'`, verified in [`p9_46_0067-allocated-relation-profile.json:1400,1419-1420,1725,1947`](../analysis/storage_inventory/p9_46_0067-allocated-relation-profile.json#L1400); only `observation_evidence` and `relation_evidence` at `:238` and `:343` are hash-partitioned). Add three matching partial indexes (`WHERE invalidated_at IS NULL AND evidence_count > 0`) online with plain `CREATE INDEX CONCURRENTLY` inside `autocommit_block()` (resumable, verifying existing definitions, dropping/rebuilding any invalid own-named index, refusing name collisions, under D161's `lock_timeout` and bounded `55P03` retry — matching the plain-table online pattern in [`p9_47_0068`](../../src/rememberstack/spine/migrations/versions/p9_47_0068_mention_chunk_lookup.py#L61-L168)):
  - `ix_observations_profile_salience_v2` on `observations (deployment_id, subject_entity_id, evidence_count DESC, updated_at DESC, observation_id)`
  - `ix_relations_profile_subject_salience_v2` on `relations (deployment_id, subject_entity_id, evidence_count DESC, updated_at DESC, relation_id)`
  - `ix_relations_profile_object_salience_v2` on `relations (deployment_id, object_entity_id, evidence_count DESC, updated_at DESC, relation_id)`
  After all three `*_v2` indexes are verified valid (`indisvalid AND indisready AND indislive` with exact expected definitions), drop the three reader-less `p9_16_0037` legacy indexes in the same migration with `DROP INDEX CONCURRENTLY IF EXISTS` (see §5; zero `ACCESS EXCLUSIVE` locks taken on either table).

### 2.2 Neighborhood decisions (superseded by D166)

D164 batched the per-lemma neighborhood re-decision (up to 64 lemmas / 256 entities per
transaction, one attestation and salient-fact load per entity, HAC per slot). D166
removes that decision: no stage or profile refresh nominates neighborhoods, HAC and
`recluster_entities` are deleted, and identity is decided by the periodic job in
[`periodic_identity_convergence_design.md`](periodic_identity_convergence_design.md),
which reuses the §2.1 gather SQL only to nominate candidate pairs. All callers listed
here — `AdjudicateSupersessionHandler`, `ReconcileHandler`, `LabelFactsHandler`,
`AdjudicateObservationsHandler`, `ForgetHandler`, `DocumentArchiver`, `ReviewQueue`,
unmerge and backfill — use the base `EntityProfileRefresher`, whose batch commit
records changed active entities for the job.

## 3. Lock hierarchy, fail-closed invariants, and behavioural equivalence

| Lock | Mode & order | What it still protects |
|---|---|---|
| `{dep}:identity-epoch` | 1st. Exclusive (`unmerge`, `apply_merge`, including D166 merges) / shared (refresh, `application_block`, `resolver`) | Freezes the redirect topology that merges, unmerges and review verdicts change (`entities.status` and `merged_into`) across closure reads and mutations. Forget's PostgreSQL sweep, which retires exclusive entities (`status='retired'`, `merged_into=NULL`), takes it shared after locking its forget record (D166 §12), so it serializes with merges, unmerges and review verdicts; it serializes with a refresh (also shared) only through the `entities` row lock, and a refresh that read the closure earlier revalidates against the locked rows. |
| `{dep}:obs:{member_id}` | 2nd. Pre-sorted `text[]` of exact Python-built keys in strict ascending string order (blocking `_LOCK_KEYS_BATCH`, 15 s chunk-wide `statement_timeout` → `57014` → `ProfileRefreshContendedError`) | Serializes fact/profile mutations per closure member; identical global total order prevents advisory-lock cycles. |
| `entities` row lock | 3rd. Waiting `ORDER BY entity_id FOR NO KEY UPDATE` in refresh (strength explained below the table) | Serializes against [`enqueue_fact_projection_repair`](../../src/rememberstack/spine/apply_fact_decision.py#L498-L517) clearing a relation's `object` profile under `:obs:{subject_root}` and waits cleanly through [`_BUMP_MENTION_COUNT`](../../src/rememberstack/spine/resolver.py#L1574-L1576); ascending PK order prevents row-lock cycles among lockers that also take these rows in ascending order (refreshers, single-row updates); it does not order other multi-row `UPDATE`s, such as forget's bulk entity updates, which still conflict with it and lock in plan order. D166's verdict apply statement holds the roots it writes for `FOR SHARE` in the same ascending order: a refresh of one of them waits for that statement's commit, and foreign-key inserts (`FOR KEY SHARE`) are not blocked by it (D166 §12). |

**Why `FOR NO KEY UPDATE` and not `FOR UPDATE` (2026-12-01).** The refresher
rewrites only profile columns, never a key column, so the weaker row lock is
enough to serialize it with every other `entities` writer: each `UPDATE` of a
non-key column takes the same mode implicitly, and two holders of it conflict.
What it no longer blocks is `FOR KEY SHARE`, the lock PostgreSQL takes on the
referenced `entities` row whenever a row with a foreign key to `entities` is
inserted (relations, observations, fact applications, D123 context bindings,
D166 verdicts and cannot-links, document bindings). With `FOR UPDATE`, a writer
that inserted such rows for several entities in one transaction, in an order
unrelated to `entity_id`, could deadlock with the refresher. Example: the
normalize stage stages a fact application for subject B and then a context
binding for A, holding no `:obs:` lock; a refresher of {A, B} locks A and waits
for B; the stage's insert for A then waits for the refresher, and PostgreSQL
aborts one of them (`40P01`). `FOR KEY SHARE` and `FOR NO KEY UPDATE` are
compatible, so that cycle cannot form. The change removes only that
foreign-key conflict. Ascending `entity_id` order still prevents cycles among
lockers that take these rows in the same order; multi-row `UPDATE`s that lock
in plan order (forget's bulk entity updates) conflict with the refresher as
before and are not changed here.

The `{dep}:cluster` and `{dep}:cluster:{lemma}` locks D164 used for neighborhood passes are removed by D166.

**Equivalence analysis:**

- **Isolated execution (same inputs, no concurrent writers — benchmarks, deterministic tests):**
  1. `EntityProfileRefresher`: identical target set, identical `_SELECT_SALIENT_FACTS` ranking (`PARTITION BY profile_entity_id`), identical `profile_summary`, `profile_input`, `input_hash`, byte-identical 64-text `EmbeddingRequest.texts` batches and `call_key`s, and identical vectors.
  2. `EntityClusterer` (D164 record; superseded by D166): the batched neighborhood path was proven equivalent to the per-lemma path it replaced. D166 removes that path; the gather SQL's row-set equivalence (§2.1) remains the property D166 nomination relies on.
- **Concurrent writers & failure/rollback scope:**
  1. **Fail-closed clearing:** Preparing all pending targets in 64-entity chunks before any provider call ensures every stale target is cleared before a provider failure, kill, or optimistic exhaustion — matching pre-D164 even when `_run_profile_refresh` or `reconcile.py` swallows `ProfileRefreshContendedError`.
  2. **Neighborhood lock hold, deferral and batch rollback scope** applied to D164's batched clustering transactions and are removed with them by D166.
- **Reuse boundary (D56):** No extraction, chunking, embedding-input policy, normalizer, or resolver version or identity key changes. No re-embedding or re-extraction is triggered.

## 4. Residual bound and scope boundary

With §1–§2 in place, the [cost model](../analysis/bounded_profile_convergence_analysis.md#3-cost-model-measured-shape-1133-entities-3862-lemmas) for the measured production job (1,364 active / 1,133 profiled entities, 3,862 touched lemmas, neighborhoods mean 7.9 / max 76) drops from **~287,052 queries / 893 s locally / ~3,766 s over a 10 ms-RTT WAN** to:

- **0% profiles changed:** **~930 queries** (~1,590 worst-case with zero inter-lemma overlap), **~8–11 s locally**, and **~17–20 s over a 10 ms-RTT WAN** (~90–105× below the 1,800 s hosted cap).
- **100% profiles changed** (18 embed batches at ~2 s/batch): **~1,110 queries**, **~45–48 s locally**, and **~56–60 s over a 10 ms-RTT WAN** (~30× below the 1,800 s hosted cap).

**Residual bound after D166.** The figures above are D164's measured converging pass and remain its record. D166 removes neighborhood convergence from every worker task, so the only identity-related work left inside a stage is §1's profile refresh, which costs batched reads linear in the touched entities (unchanged profiles are debounced by their exact input hash; ~0.3 ms per entity locally for the salient-fact load) and embedding calls only for the *changed* entities $E$. The touched-lemma ceilings D164 modelled (~375,000–420,000 lemmas at 0% changed, ~120,000 at 100% changed) no longer bound a stage: an unchanged re-touch performs no gather, attestation or decision at all. The cross-task continuation idea for converging refresh is therefore withdrawn ([historical proposal](../proposals/ledger_continued_profile_convergence.md)); identity work is drained by D166's periodic job in bounded runs.

## 5. Rollout

1. **Online concurrent migration on plain tables (D160/D161):**
   - Refuse offline `--sql` mode (`context.as_sql`), matching D153/D162.
   - Run under the native Alembic session migration advisory lock ([`env.py`](../../src/rememberstack/spine/migrations/env.py#L105-L110)) and D161's session `lock_timeout` (default 3 s, persisting across autocommit DDL) with bounded `55P03` retry.
   - Inside `op.get_context().autocommit_block()`:
     1. Assert both `public.observations` and `public.relations` are plain tables (`pg_class.relkind = 'r'`).
     2. For each of `ix_observations_profile_salience_v2`, `ix_relations_profile_subject_salience_v2`, and `ix_relations_profile_object_salience_v2` (following the plain-table resumable pattern in [`p9_47_0068`](../../src/rememberstack/spine/migrations/versions/p9_47_0068_mention_chunk_lookup.py#L61-L168)):
        - Inspect `pg_class` + `pg_index` (`relkind`, `indrelid`, `indisvalid`, `indisready`, `indislive`, `pg_get_indexdef(c.oid)`).
        - If an object with that name already exists in `public`: verify `relkind = 'i'`, `indrelid` matches the target table, and `pg_get_indexdef(c.oid)` matches the exact expected native DDL definition; **refuse any name collision** (`RuntimeError`) if it belongs to a different object or shape. If valid (`indisvalid AND indisready AND indislive`), reuse it and skip rebuild; if invalid (an interrupted prior build of our own-named index), drop it with `DROP INDEX CONCURRENTLY public.<name>` and rebuild.
        - Build with plain `CREATE INDEX CONCURRENTLY <name> ON public.<table> (...) WHERE invalidated_at IS NULL AND evidence_count > 0`, then re-verify exact definition and `indisvalid AND indisready AND indislive`.
     3. Only after **all three** `*_v2` indexes are verified valid, drop the three reader-less legacy `p9_16_0037` indexes (`ix_observations_profile_salience`, `ix_relations_profile_subject_salience`, `ix_relations_profile_object_salience`) in the **same migration** via `DROP INDEX CONCURRENTLY IF EXISTS public.<name>`. Because both `CREATE INDEX CONCURRENTLY` and `DROP INDEX CONCURRENTLY IF EXISTS` acquire only `SHARE UPDATE EXCLUSIVE` (never `ACCESS EXCLUSIVE`) on `observations` and `relations`, concurrent reads and writes continue uninterrupted while D161's `lock_timeout` + bounded `55P03` retry bounds lock wait. Zero queries in the previous release or D164 can use the `p9_16_0037` predicate (`WHERE invalidated_at IS NULL AND valid_until IS NULL AND evidence_count > 0`), so dropping them after `*_v2` validation preserves 100% of the previous release's reads and writes (D160). Downgrade likewise refuses `--sql` mode and uses `DROP INDEX CONCURRENTLY IF EXISTS` inside `autocommit_block()`. No enum, table, or column DDL is required.
2. **Zero stage/payload/caller changes:** Existing worker handlers, `PipelineStage` routing, work-ledger payloads, readiness inspection, and component versions (`ADJUDICATOR_VERSION`, `RECONCILE_VERSION`, `FACT_LABEL_VERSION`) stay identical to `main`. Any in-flight or previously timed-out `adjudicate_supersession` or `label_relation` row picked up after deploy runs immediately on the batched, indexed §1–§2 path, and rolling back requires no draining of new stage rows.

## 6. Acceptance

1. **SQL plan and gather equivalence (PostgreSQL 18 integration):**
   - Verify `_GATHER_NEIGHBORHOOD_MANY` returns identical `(lemma, entity_id, canonical_name, first_seen, current_root)` sets to pre-D164 `_GATHER_NEIGHBORHOOD` across boundary trigram similarities around `0.3`, 1–2 char lemmas, accented/Unicode lemmas, numeric/empty/punctuation lemmas, `NULL` lemmas, and multi-hop merged redirect chains, including when session `pg_trgm.similarity_threshold` is set to a non-default value (`0.8`) before the call.
   - Verify `EXPLAIN (ANALYZE, FORMAT JSON)` on a ≥ 1,364-entity / ≥ 3,862-lemma store uses `ix_aliases_lemma_trgm` and `ix_aliases_lemma_dm` (zero `Seq Scan on aliases`) and uses the three `*_v2` salience indexes for `_SELECT_SALIENT_FACTS`.
   - **Online plain-table migration verification:** assert `pg_class.relkind = 'r'` on both `public.observations` and `public.relations`; verify offline `--sql` mode is refused; verify an interrupted build resumes cleanly (pre-seeded invalid own-named `*_v2` index is dropped via `DROP INDEX CONCURRENTLY` and rebuilt, an already-valid matching `*_v2` index is verified and reused, and a colliding foreign object with the same name raises `RuntimeError`); verify the three legacy `p9_16_0037` indexes are removed via `DROP INDEX CONCURRENTLY IF EXISTS`; and verify **no `ACCESS EXCLUSIVE` lock** is ever requested or taken on `observations` or `relations` during the migration (run a concurrent loop of short, individually committed reads and writes on both tables during the upgrade, assert none blocks longer than a small bound, and sample `pg_locks` to assert no `AccessExclusiveLock` is ever requested or held on either table; a long-lived transaction is not used because concurrent index builds and drops correctly wait for it).
2. **Profile refresher unit + PostgreSQL integration:**
   - Exact equivalence of `profile_summary`, `embedding`, `embedding_model`, `embedding_input_policy_version`, `embedding_text_hash`, `salient_facts`, `EmbeddingRequest.texts` batching, and `call_key`s on batched vs single-entity refresh, including dated history windows and optimistic revalidation conflicts. (D164 also covered merged-member local prose; D166 retires member-local profiles on merged rows.)
   - **Batched commit edge cases:** (a) when a concurrent writer populates an identical current profile for one entity in a batch between prepare and commit, assert `_commit_batch_if_current` skips updating that row and reports `updated=False` while updating the remaining rows in the batch (`updated=True`), matching [`profile_refresher.py:196-208`](../../src/rememberstack/spine/profile_refresher.py#L196-L208); (b) assert a mismatch between expected update IDs and the IDs returned by the batched `UPDATE ... RETURNING entity_id` raises `RuntimeError`, matching [`profile_refresher.py:221-224`](../../src/rememberstack/spine/profile_refresher.py#L221-L224).
   - **Fail-closed mid-embed failure:** Fail the provider on embed batch 2 of 4: assert batches 0–1 remain durably committed, **both batches 2 and 3 are fail-closed cleared (`NULL`)** (already committed by the all-targets prepare pass), and retry makes **zero** embedding calls for batches 0–1 while completing batches 2–3.
   - **Fail-closed optimistic exhaustion:** Force repeated concurrent mutations across multi-batch targets until `PROFILE_REFRESH_MAX_ATTEMPTS` exhausts: assert `ProfileRefreshContendedError` is raised and **every** stale target across all batches is left fail-closed cleared (`NULL`).
   - **Prepare lock-timeout continuation & error typing:** Hold an `:obs:` lock so chunk 1 of 3 hits `57014` on `_LOCK_KEYS_BATCH`: assert chunk 0 and chunk 2 still commit their fail-closed clears, zero embed calls occur, and `ProfileRefreshContendedError` is raised afterwards; verify non-lock timeouts remain `OperationalError` and `cost_ledger` records unique `(processing_id, attempt, call_key)` across multi-batch retries.
3. **Clusterer unit + PostgreSQL integration** (D164 acceptance, executed; the clusterer is removed by D166, whose [§15 test plan](periodic_identity_convergence_design.md#15-test-plan) replaces these items):
   - Exact equivalence in `auto_merge_enabled=False`: verify a held `:obs:` advisory lock defers only affected lemmas while deciding uncontended lemmas in the same batch; **and** verify a concurrent `entities` row lock without `:obs:` (matching `_BUMP_MENTION_COUNT` in `resolver.py:1574-1576`) **waits and completes** the lemma rather than deferring.
   - Exact equivalence in `auto_merge_enabled=True` (including mid-batch split and merge stopping the batch immediately, refreshing mutated entities via base refresher, and re-gathering for the next slot; also test `RECLUSTER_TXN_ENTITIES` trimming and a single lemma > 256 members staying atomic).
   - **Non-ASCII lemma order, normalisation, and 1-to-1 report parity:** Populate aliases with non-ASCII lemmas whose PostgreSQL collation order differs from Python code-point order plus un-normalized stored values (e.g., `'İ'`, `'Café'`), and verify D164 matches pre-D164 `recluster_entities` in execution order, re-normalised lemma matching, and exact 1-to-1 `tuple[NeighborhoodReport, ...]` length and entries (including `< 2`-member and lock-skipped lemmas).
4. **Frozen corpus replay (non-vacuous behaviour equivalence)** (D164 acceptance, executed against the pre-D166 clusterer; D166 qualification replays the same retained stores):
   - Replay `ConvergingProfileRefresher.refresh_many` (both `auto_merge_enabled=False` and `auto_merge_enabled=True`) on a private clone of the frozen LoCoMo Full-v45 retained PostgreSQL store (`conv-26`, manifest SHA-256 `4db6705f9440099a39c4169bf1a6a0156259c35215a774e20f4acb5f7d5f7439` from [`benchmarks/d162.md`](../../benchmarks/d162.md)), plus a checked-in deterministic PostgreSQL replay fixture in `src/tests/spine/` for CI.
   - Before clearing a deterministic subset of entity profiles in the private clone, extract recorded vectors from the store's `entities` rows keyed strictly by `input_hash` (`embedding_text_hash -> embedding`), backed by deterministic fixture vectors keyed by `input_hash` for any newly formed post-merge/post-split profile input (zero live provider calls; both pre-D164 and D164 receive the exact same vector for every `input_hash`).
   - **Require real execution (fail if any count is 0):** at least **one embed batch**, at least **one merge or split** (`auto_merge_enabled=True`), at least **one queued review** (`auto_merge_enabled=False`), and at least **one `:obs:` lock deferral** (`auto_merge_enabled=False` with a second connection holding one `:obs:` advisory lock).
   - Compare pre-D164 vs D164 across every row and column of `entities` (`status`, `merged_into`, `profile_summary`, `embedding`, `embedding_model`, `embedding_input_policy_version`, `embedding_text_hash`), `aliases`, `merge_events` (modulo fresh UUIDs/timestamps), `review_queue` (`review_id`, `status`, `candidate`, `blast_radius`, `verdict_note`), and returned `tuple[NeighborhoodReport, ...]`. Require **zero behavioural diffs**.
5. **Measured-shape timing and query-budget test:**
   - Build a synthetic PostgreSQL 18 corpus matching the measured production shape (**1,364 active / 1,133 profiled entities**, **3,862 distinct lemmas**, neighborhoods **mean ~7.9 / max 76**) in both 0%-changed and 100%-changed modes.
   - Run the full converging refresh (`ConvergingProfileRefresher.refresh_many`) end-to-end and assert (D164 record; after D166 the same budgets bound the base `refresh_many` alone):
     - **Query budget:** the whole converging refresh issues **≤ 2,500 SQL queries** in both 0%-changed and 100%-changed modes (vs ~287,052 baseline).
     - **Local wall time:** **≤ 20 s** in 0%-changed mode (vs 893 s baseline).
     - **Simulated WAN budget (10 ms injected per-query latency):** **≤ 60 s** in 0%-changed mode (30× below the 1,800 s hosted cap), and **≤ 60 s** DB+RTT (≤ 120 s with simulated 2 s/batch embedder latency) in 100%-changed mode.
