# Batched converging profile refresh (D164) — analysis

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
- From Cloud Run through PgBouncer the same path sustained ~100 queries/s (round-trip-bound), exceeding 1,800 s.
- `refresh_many` runs `_prepare` (which clears stale profiles via `_clear_profile`) one entity at a time before embedding, and then commits each entity one transaction at a time after each 64-text embed batch. Keeping an all-targets batched prepare pass (in 64-entity transactions, ~0.6 s locally / ~2.2 s WAN) preserves fail-closed clearing across every target (required because [`_run_profile_refresh`](../../src/rememberstack/workers/e3.py#L81-L95) and [`reconcile.py:273`](../../src/rememberstack/workers/reconcile.py#L273) swallow `ProfileRefreshContendedError`), while committing each 64-text embed batch in one transaction preserves durable progress across retries.

## 2. SQL plans and index audit

### 2.1 `_GATHER_NEIGHBORHOOD` bypasses both existing GIN indexes on `aliases`

Today's [`_GATHER_NEIGHBORHOOD`](../../src/rememberstack/spine/clustering.py#L836-L878) `reached` CTE filters `aliases` with this exact predicate (`clustering.py:844-848`):

```sql
        WHERE aliases.deployment_id = :deployment_id
          AND entities.status IN ('active', 'merged')
          AND (similarity(aliases.normalized_lemma, :lemma) >= 0.3
               OR daitch_mokotoff(aliases.normalized_lemma)
                  && daitch_mokotoff(:lemma))
```

[`p0_02_0003_entities_evaluation_e0_e1.py:69-70`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L69-L70) already defines both blocking GIN indexes (single-column under D68's one-deployment-per-database contract):

```sql
CREATE INDEX ix_aliases_lemma_trgm  ON aliases USING gin (normalized_lemma gin_trgm_ops);
CREATE INDEX ix_aliases_lemma_dm    ON aliases USING gin (daitch_mokotoff(normalized_lemma));
```

**Why the planner cannot use either index:**

1. PostgreSQL's `gin_trgm_ops` operator class indexes the `%` operator (`normalized_lemma % :lemma`, which tests `similarity(...) >= pg_trgm.similarity_threshold`), **not** the function predicate `similarity(normalized_lemma, :lemma) >= 0.3`.
2. Because the first branch of the `OR` is unindexable, PostgreSQL cannot construct a `BitmapOr` combining `ix_aliases_lemma_trgm` and `ix_aliases_lemma_dm`.
3. Under D68 `aliases.deployment_id = :deployment_id` matches 100% of rows in `aliases`. The planner therefore falls back to a **`Seq Scan on aliases`**, computing `similarity()` and `daitch_mokotoff()` on every alias row in the deployment for every lemma ($O(L \cdot |\text{aliases}|)$). That explains the 83.6 ms/lemma local cost.

**Rewritten predicate (`_GATHER_NEIGHBORHOOD_MANY`, zero new `aliases` indexes):**

Execute `SELECT set_config('pg_trgm.similarity_threshold', '0.3', true)` once per clustering transaction (matching [`query_engine.py:6017-6019`](../../src/rememberstack/surfaces/query_engine.py#L6017-L6019)), then for `input_lemmas(lemma)` from `unnest(CAST(:lemmas AS text[]))`:

```sql
-- Inside reached (CROSS JOIN LATERAL per input_lemmas.lemma):
SELECT aliases.entity_id
FROM aliases
WHERE aliases.deployment_id = :deployment_id
  AND aliases.normalized_lemma % input_lemmas.lemma
  AND similarity(aliases.normalized_lemma, input_lemmas.lemma) >= 0.3
UNION
SELECT aliases.entity_id
FROM aliases
WHERE aliases.deployment_id = :deployment_id
  AND daitch_mokotoff(aliases.normalized_lemma)
      && daitch_mokotoff(input_lemmas.lemma)
```

followed by `JOIN entities ON entities.deployment_id = :deployment_id AND entities.entity_id = matched.entity_id WHERE entities.status IN ('active', 'merged')` and the same recursive `up` redirect walk keyed by `(lemma, origin_id)`.

**Exact row-set equivalence proof (every lemma):**

1. **`OR` + `SELECT DISTINCT` vs `UNION`:** Because `entities` has `UNIQUE (deployment_id, entity_id)` ([`p0_02_0003:32`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L32)), an entity enters `reached` for a given `lemma` iff `entities.status IN ('active', 'merged')` and there exists an alias in `:deployment_id` satisfying either the trigram predicate or the phonetic predicate. `UNION` over `aliases.entity_id` deduplicates matched IDs before joining once to `entities`, selecting the identical `reached` set provided each branch selects the exact same alias rows.
2. **`%` + `similarity() >= 0.3` vs `similarity() >= 0.3`:** In PostgreSQL's `pg_trgm`, `similarity(a, b)` returns IEEE-754 `float4` (`real`), and `a % b` invokes the same `cnt_sml` routine followed by `res >= pg_trgm.similarity_threshold`. Under `gin_trgm_ops`, GIN uses the monotone upper bound `matching_trigrams / query_trigrams >= threshold` and always sets `recheck = true`, so it produces zero false negatives. For threshold `0.3`:
   - `0.3::float4 = 0.30000001192092895508...`
   - Immediate `float4` predecessor = `0.29999998211860656738...`
   - `0.3::float8 = 0.29999999999999998890...`
   - Exact decimal `numeric` `0.3 = 0.30000000000000000000`
   No `float4` value exists strictly between `0.29999998211860656738` and `0.30000001192092895508`. Therefore for every `float4` value $s$ that `similarity()` can ever return, $s \ge 0.3\text{::float4} \iff s \ge 0.3\text{::float8} \iff s \ge 0.3\text{::numeric}$. Keeping `AND similarity(aliases.normalized_lemma, input_lemmas.lemma) >= 0.3` alongside `%` is therefore exact: `%` never drops a row where `similarity >= 0.3`, and the explicit `>= 0.3` check preserves the exact comparison on every candidate row.
3. **`pg_trgm.similarity_threshold` session state:** Today's `similarity(...) >= 0.3` ignores `pg_trgm.similarity_threshold`, whereas `%` reads it. If a pooled connection or earlier statement (for example [`query_engine.py:5944`](../../src/rememberstack/surfaces/query_engine.py#L5944) or a test) left `pg_trgm.similarity_threshold` above `0.3` (such as `0.8`), `%` would drop matches in `[0.3, 0.8)`. Calling `SELECT set_config('pg_trgm.similarity_threshold', '0.3', true)` at the start of every clustering transaction pins the GUC to `0.3` for that transaction regardless of prior session state and reverts it automatically at commit/rollback (PgBouncer transaction-pool safe).
4. **`NULL`, empty, punctuation-only, and short lemmas:**
   - `aliases.normalized_lemma` is `text NOT NULL` ([`p0_02_0003:56`](../../src/rememberstack/spine/migrations/versions/p0_02_0003_entities_evaluation_e0_e1.py#L56)), and [`normalized_lemma()`](../../src/rememberstack/spine/entity_registry.py#L28-L32) always returns a `str`. Even if `:lemmas` contains `NULL`, `x % NULL`, `similarity(x, NULL)`, `daitch_mokotoff(NULL)`, and `arr && NULL` all evaluate to `NULL` (falsy in `WHERE`), so both queries return 0 rows for `NULL` and `reached` never carries a `NULL` lemma into `up.lemma = reached.lemma`.
   - Empty strings (`''`) and punctuation/whitespace-only strings (`'---'`, `'   '`) yield 0 trigrams (`similarity = 0.0 < 0.3`, and `gin_trgm_ops` returns 0 matches at threshold `0.3 > 0`) and `daitch_mokotoff()` returns `NULL` (0 matches under `&&`), so both queries return 0 rows.
   - Short 1–2 character alphanumeric lemmas (e.g. `'a'`, `'al'`) are space-padded by `pg_trgm` into 2–3 trigrams and match identically in both queries.
5. **Phonetic branch:** Branch 2 keeps the exact predicate `daitch_mokotoff(aliases.normalized_lemma) && daitch_mokotoff(lemma)` verbatim, using `ix_aliases_lemma_dm`. `daitch_mokotoff(text)` is immutable, `STRICT`, supports UTF-8 without raising on valid text, and returns `NULL` (never matching under `&&`) for strings with no encodable letters (empty, digits-only, punctuation-only). Evaluating it as a `UNION` branch cannot raise errors that `OR` short-circuiting would have avoided, and GIN `array_ops` matches the exact same rows as sequential evaluation of `&&`.

*(Note: [`query_engine.py:6017-6048`](../../src/rememberstack/surfaces/query_engine.py#L6017-L6048) already uses this exact `set_config` + `%` + `similarity >= :floor` + `UNION ALL` pattern. `_T1_T2_BLOCK` in [`resolver.py:1432-1449`](../../src/rememberstack/spine/resolver.py#L1432-L1449) still uses `similarity(...) >= :floor` without `%`; it is outside D164's scope and remains unchanged.)*

### 2.2 Stale partial salience indexes on `observations` and `relations`

[`p9_16_0037_entity_profile_projection.py:43-68`](../../src/rememberstack/spine/migrations/versions/p9_16_0037_entity_profile_projection.py#L43-L68) defines three partial ranking indexes with `AND valid_until IS NULL`:

```sql
CREATE INDEX ix_observations_profile_salience
  ON observations (
    deployment_id, subject_entity_id, evidence_count DESC,
    updated_at DESC, observation_id
  )
  WHERE invalidated_at IS NULL
    AND valid_until IS NULL
    AND evidence_count > 0;

CREATE INDEX ix_relations_profile_subject_salience
  ON relations (
    deployment_id, subject_entity_id, evidence_count DESC,
    updated_at DESC, relation_id
  )
  WHERE invalidated_at IS NULL
    AND valid_until IS NULL
    AND evidence_count > 0;

CREATE INDEX ix_relations_profile_object_salience
  ON relations (
    deployment_id, object_entity_id, evidence_count DESC,
    updated_at DESC, relation_id
  )
  WHERE invalidated_at IS NULL
    AND valid_until IS NULL
    AND evidence_count > 0;
```

Today's [`_SELECT_SALIENT_FACTS`](../../src/rememberstack/spine/profile_refresher.py#L852-L894) omits `valid_until IS NULL` in all three branches so completed world-time facts remain visible in entity profiles (D118/D140):

```sql
-- observations branch (profile_refresher.py:852-858):
FROM observations o
WHERE o.deployment_id = :deployment_id
  AND o.subject_entity_id = members.member_entity_id
  AND o.invalidated_at IS NULL
  AND o.evidence_count > 0
ORDER BY o.evidence_count DESC, o.updated_at DESC, o.observation_id
LIMIT :limit

-- relations subject branch (profile_refresher.py:877-883):
FROM relations r
WHERE r.deployment_id = :deployment_id
  AND r.subject_entity_id = members.member_entity_id
  AND r.invalidated_at IS NULL
  AND r.evidence_count > 0
ORDER BY r.evidence_count DESC, r.updated_at DESC, r.relation_id
LIMIT :limit

-- relations object branch (profile_refresher.py:888-894):
FROM relations r
WHERE r.deployment_id = :deployment_id
  AND r.object_entity_id = members.member_entity_id
  AND r.invalidated_at IS NULL
  AND r.evidence_count > 0
ORDER BY r.evidence_count DESC, r.updated_at DESC, r.relation_id
LIMIT :limit
```

Because PostgreSQL can use a partial index only when the query's `WHERE` clause implies the index's `WHERE` predicate — and `invalidated_at IS NULL AND evidence_count > 0` does **not** imply `valid_until IS NULL` — none of the three `p9_16_0037` indexes can be used by `_SELECT_SALIENT_FACTS`, nor by any other query in the repository (grep confirms zero runtime queries filter `invalidated_at IS NULL AND valid_until IS NULL AND evidence_count > 0`). `_SELECT_SALIENT_FACTS` therefore falls back to unfiltered indexes and sorts every fact per entity in memory.

**Justified index replacement (plain tables, D160/D161):** Both `relations` ([`p0_02_0004:171-205`](../../src/rememberstack/spine/migrations/versions/p0_02_0004_claims_facts_evidence.py#L171-L205)) and `observations` ([`p0_02_0004:290-318`](../../src/rememberstack/spine/migrations/versions/p0_02_0004_claims_facts_evidence.py#L290-L318)) are **plain heap tables** (`pg_class.relkind = 'r'`, verified in [`p9_46_0067-allocated-relation-profile.json:1400,1419-1420,1725,1947`](storage_inventory/p9_46_0067-allocated-relation-profile.json#L1400); the `PARTITION BY HASH` clauses at `p0_02_0004:238` and `:343` belong to `relation_evidence` and `observation_evidence`, not to `relations` or `observations`). A non-concurrent `DROP INDEX` on plain tables would acquire `ACCESS EXCLUSIVE` on `observations` and `relations`, blocking all reads and writes. Instead, inside `autocommit_block()` (refusing `--sql` mode, under the native Alembic session advisory lock and D161's `lock_timeout` with bounded `55P03` retry — matching the plain-table online pattern in [`p9_47_0068`](../../src/rememberstack/spine/migrations/versions/p9_47_0068_mention_chunk_lookup.py#L61-L168)), the migration asserts `relkind = 'r'` on both tables, builds each `*_v2` index with plain `CREATE INDEX CONCURRENTLY` (resumably: verifying the exact definition of any existing own-named index, refusing a foreign name collision, reusing a valid matching index, and dropping/rebuilding an invalid own-named index via `DROP INDEX CONCURRENTLY`), verifies all three `*_v2` indexes are `indisvalid AND indisready AND indislive`, and then drops the three completely reader-less `p9_16_0037` legacy indexes in the same migration with `DROP INDEX CONCURRENTLY IF EXISTS`. Both operations take only `SHARE UPDATE EXCLUSIVE` (never `ACCESS EXCLUSIVE`), restoring $O(\text{limit})$ prefix scans with zero D160 breakage and no leftover dead indexes.

### 2.3 Redundant per-entity queries in `current_profile_entity_ids` and `refresh_many`

- [`EntityProfileRefresher._prepare`](../../src/rememberstack/spine/profile_refresher.py#L131-L168) opens 1 transaction per entity and runs ~8 SQL statements (`SET LOCAL` ×2, `_LOCK_IDENTITY_SHARED`, `_SELECT_ENTITY`, `_SELECT_PROFILE_MEMBER_IDS`, `_LOCK_ENTITY` × $|members|$, `_SELECT_ENTITY_FOR_UPDATE`, `_SELECT_SALIENT_FACTS`, plus optional `_CLEAR_PROFILE`) = **10 round trips per unchanged entity** (22 per changed entity including `_commit_if_current`).
- [`current_profile_entity_ids`](../../src/rememberstack/spine/profile_refresher.py#L440-L495) runs per neighborhood: `_LOCK_IDENTITY_SHARED` (1), `_SELECT_PROFILE_MEMBER_IDS` ($M$), `_LOCK_ENTITY`/`_TRY_LOCK_ENTITY` ($\ge M$), and then calls `_locked_profile_state` in a loop — which re-acquires `_LOCK_IDENTITY_SHARED` ($M$), `_SELECT_ENTITY` ($M$), `_SELECT_PROFILE_MEMBER_IDS` again ($M$), `_LOCK_ENTITY` again ($\ge M$), `_SELECT_ENTITY_FOR_UPDATE` ($M$), and `_SELECT_SALIENT_FACTS` ($M$). That is **$1 + 8M$ queries inside `current_profile_entity_ids` alone**, plus `BEGIN`/`COMMIT`, neighborhood lock, identity-epoch lock, `_GATHER_NEIGHBORHOOD`, `entity_vectors` (on a second connection), and `_SELECT_RESOLUTION_EXCLUSIONS` = **$8 + 8M$ round trips per lemma**.

## 3. Cost model (measured shape: 1,133 entities, 3,862 lemmas)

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

### D164 engine (batched refresh + GIN gather + batched attestation)

With `PROFILE_EMBED_BATCH_SIZE = 64` (18 prepare chunks for $E = 1{,}133$; 0–18 embed+commit batches depending on change rate) and `RECLUSTER_TXN_LEMMAS = 64` capped at `RECLUSTER_TXN_ENTITIES = 256` (~65 transactions nominal for $L = 3{,}862$ because SQL collation order clusters shared prefixes; at most 120 transactions even under zero inter-lemma overlap):

- **All-targets `refresh` prepare pass (18 chunks × 64 entities):** Per chunk: `BEGIN`, `set_config` ×1, `_LOCK_IDENTITY_SHARED`, `_SELECT_PROFILE_MEMBER_IDS_MANY`, `_LOCK_KEYS_BATCH`, `SELECT ... FOR UPDATE`, `_load_salient_facts_many`, optional `_CLEAR_PROFILE_MANY`, `COMMIT` = **8 RTTs** (0 changed; 144 RTTs total, ~0.6 s local / ~2.0 s WAN) or **9 RTTs** (changed; 162 RTTs total, ~0.6 s local / ~2.2 s WAN).
- **Per-64-text-batch embed + commit (only when profiles changed):** 1 embed HTTP call (~2 s) + 1 `_commit_batch_if_current` transaction = **9 RTTs** (~35 ms local DB + ~90 ms WAN RTT).
- **One `recluster` transaction (up to 64 slots in SQL collation order, ≤ 256 distinct entities):** `BEGIN`, `set_config('pg_trgm.similarity_threshold', '0.3', true)`, lock lemmas/cluster, `_identity_epoch_lock`, `_GATHER_NEIGHBORHOOD_MANY`, `_SELECT_PROFILE_MEMBER_IDS_MANY`, `_LOCK_KEYS_BATCH` / `_TRY_LOCK_KEYS_BATCH`, waiting `SELECT ... FOR UPDATE` on $U_{\text{ok}}$, **one** `_load_salient_facts_many` call over deduplicated $U_{\text{ok}}$, `entity_vectors`, `_SELECT_RESOLUTION_EXCLUSIONS`, `COMMIT` = **12 RTTs** (~100–140 ms local DB+Python, ~220–260 ms WAN).

| Workload (measured shape: $E=1{,}133$, $L=3{,}862$) | Queries / RTTs | Local time | WAN time (10 ms RTT) | Per-lemma WAN |
|---|---:|---:|---:|---:|
| **0% profiles changed** (nominal ~65 recluster txns) | **~930** *(~308× fewer)* | **~8–11 s** | **~17–20 s** | **~4.3–4.8 ms/lemma** |
| **0% profiles changed** (zero-overlap worst case, 120 txns) | **~1,590** | **~10–13 s** | **~26–29 s** | **~6.8–7.5 ms/lemma** |
| **100% profiles changed** (18 embed batches × 2 s) | **~1,110** | **~45–48 s** | **~56–60 s** | **~15 ms/lemma** |

**Linear residual bound (single worker task — explicit D164 scope boundary):**

- Proposal-only / 0%-changed convergence (~4.3–4.8 ms/lemma WAN) reaches the 1,800 s hosted cap at **~375,000–420,000 touched lemmas** (~97–108× the measured 3,862-lemma document).
- 100%-changed convergence (~15 ms/lemma WAN at 3.4 lemmas/entity) reaches 1,800 s in one attempt at **~120,000 touched lemmas** (~35,000 changed entities in a single document task), and §1's per-64-text-batch commits preserve completed batches across retries while keeping remaining stale targets fail-closed cleared.

## 4. Options considered and rejected

1. **Interleaved per-chunk `prepare → embed → commit` in `refresh_many`.** Rejected: weakens pre-D164 fail-closed clearing (`profile_refresher.py:250-259`). A provider failure, worker kill, or optimistic exhaustion on chunk $k$ would leave later chunks' stale vectors readable, violating the invariant relied on by [`_run_profile_refresh`](../../src/rememberstack/workers/e3.py#L81-L95) and [`reconcile.py:273`](../../src/rememberstack/workers/reconcile.py#L273) when they swallow `ProfileRefreshContendedError`; it would also alter `EmbeddingRequest.texts` batch boundaries and `call_key`s when chunks mix current and stale entities. Running all 64-entity prepare transactions first (~0.6 s local / ~2.2 s WAN for 1,133 entities) and then embedding and committing per 64-text batch keeps both fail-closed clearing and byte-identical batches/keys while preserving durable per-batch commit progress.
2. **Use `FOR SHARE SKIP LOCKED` on `entities` in `auto_merge_enabled=False`.** Rejected: introduces a new deferral not present in pre-D164 `current_profile_entity_ids` (which always runs a waiting `_SELECT_ENTITY_FOR_UPDATE`). The resolver's [`_BUMP_MENTION_COUNT`](../../src/rememberstack/spine/resolver.py#L1574-L1576) row-locks `entities` without holding `:obs:`, so `SKIP LOCKED` would defer lemmas with no guaranteed later nomination. Waiting `ORDER BY entity_id FOR UPDATE` on $U_{\text{ok}}$ in both modes preserves exact deferral semantics (defer only on a failed `:obs:` try-lock).
3. **Drop `FOR UPDATE` row locks on `entities` during profile attestation.** Rejected: [`enqueue_fact_projection_repair`](../../src/rememberstack/spine/apply_fact_decision.py#L498-L517) clears a relation's `object` entity profile while holding only `:obs:{subject_root}`, not `:obs:{object_root}`. Waiting `ORDER BY entity_id FOR UPDATE` row locks on `entities` remain required to prevent a concurrent relation write from clearing an entity's profile mid-attestation or mid-commit.
4. **Skip `recluster_entities` when `result.updated == False`.** Rejected: breaks behavioural equivalence. If a worker crashes after committing updated profiles and before clustering, a retry sees `updated == False` and would skip clustering permanently. Likewise, a proposal-only pass that earlier deferred on a busy or unprofiled peer relies on a later nomination (`has_evidence == True`) once peers are profiled.
5. **Raise timeouts or add a hosted-only async bypass.** Rejected: 1,800 s is Cloud Tasks' hard platform limit, and hosted-only divergence violates D60/D61.
6. **Ledger continuation of converging refresh.** Rejected as an explicit scope boundary / non-goal for D164 (recorded as an unchosen proposal with adoption trigger in [`plan/proposals/ledger_continued_profile_convergence.md`](../proposals/ledger_continued_profile_convergence.md)): fixing the per-unit SQL and batching root causes cuts the measured job from ~3,766 s WAN to ~17–20 s WAN (~90–105× headroom below 1,800 s, linear ceiling ~375,000–420,000 touched lemmas). Adding cross-task continuation machinery before workloads approach that ceiling is unnecessary complexity.
7. **Remove `refresh_for_facts` from `adjudicate_supersession` or `label_relation`.** Rejected: `adjudicate_supersession` refreshes relation `object` endpoints not covered by per-subject `adjudicate_observations`, and version-level `label_relation` converges the full document after reconciliation and fact labeling complete. Changing which stages trigger convergence could alter timing of merge proposals or profiles.
