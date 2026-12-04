# Periodic identity convergence — delivery order (D166)

Build order for the [periodic identity convergence design](../designs/periodic_identity_convergence_design.md)
([analysis](../analysis/periodic_identity_convergence_analysis.md),
[D166](../../decisions.md#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log)).
Each slice is one independently mergeable pull request that removes what it replaces in
the same change, ships the design §15 tests it can satisfy, updates the public docs for
what it ships (D66), passes `uv run ruff format --check src/ benchmarks/ && uv run ruff
check src/ benchmarks/ && uv run pyright src/ benchmarks/`, and is reviewed before merge.
Every slice states in its PR that it changes no CLAUDE.md Rule 4 reuse key.

Sequencing, as definition of done: automatic merges without fact consolidation would
leave duplicate and stale facts on every survivor, so slices 1–3 ship
`auto_merge_enabled = false` (slice 1: review proposals; slices 2–3: the dry run).
Slice 4 lands after slice 3: an explicit merge made before consolidation exists is
never consolidated (design §14). Auto-merge on is the intended final shape
and lands as soon as calibration exists: the calibration fixture and harness (slice 5)
start alongside slice 3, the modest paid calibration run follows as soon as they work,
and the pull request that flips the default to `true` (slice 6) carries the
calibration record, or immediately follows the one that does, and lands only after the
agent surface (slice 4), the reversibility path of automatic merges. **The flip never
lands without its benchmark protocol:** the new LoCoMo protocol identity — its §5.1
settle step, `REMEMBERSTACK_IDENTITY_AUTO_MERGE_ENABLED=true` and the thresholds
the flip ships pinned, and the identity bindings in `_model_bindings` — lands together
with the flip, with or after the calibration record, so no `full-v47` run ever sees
timing-dependent merges it does not pin or settle, and the protocol never pins
uncalibrated thresholds. The
paid conv-42 run is a separate step after it. Releases keep their normal cadence;
nothing here holds a release.

## 1. Replace inline convergence with the trigger and the job

**Delivery state:** merged (PR #699). It shipped the pair-proposal review path that
slice 2 removes; the items below are recorded as delivered.

One pull request, because the job and HAC must not run side by side (HAC's proposal
supersession would have fought the job's pair proposals).

- Migration (D160 expand-only, D161 lock timeouts): `identity_check_requests` and its
  sequence, `identity_pair_verdicts`, `identity_convergence_generations`, the
  online-built `ix_document_entity_bindings_entity` index for the hub guard (the table
  is hash-partitioned, so follow `p9_60_0081`: parent `ON ONLY`, each partition
  `CREATE INDEX CONCURRENTLY` in an autocommit block, then `ATTACH PARTITION`, resumable,
  refusing offline `--sql` mode); enum values
  `pair_different`, `converge_identities`, `identity_convergence` added in an
  autocommit block like `p9_52_0073`.
- `EntityProfileRefresher`'s commit paths (`_commit_batch_if_current`,
  `_commit_if_current`) record written
  active entities in key order (design §3.2) and enqueue the next cadence slot (§4.1) in
  the same transaction, request statement first; the run's lock-free final check over
  in-flight transaction-id locks (§4.1); backoff, parking and release (§4.3). The
  request table has no foreign key (§3.1).
- `spine/identity_convergence.py`: run loop with the run-wide merge phase (§4.2),
  nomination (§5), verdict lookup and upsert (§6), state rendering and question (§7),
  outcome application including star-shaped merges, guards, cannot-links and, as
  delivered then, pair review proposals for guard refusals (§8),
  `IdentityConvergenceSettings` (§10).
- `ConvergeIdentitiesHandler` in the `llm` worker class, held while the facts layer is
  off (D143); self-host wiring of the primary System One client only (no availability
  backup) for identity regardless of the fact engine (D126 routing checks).
- `remember ops converge-identities [--until-settled] [--retry-parked]` and the
  `remember ops inspect` fields (§10). The identity readiness bindings are not added
  here: the frozen `full-v47` LoCoMo protocol pins the complete ingest binding set,
  so they arrive with the protocol identity of slice 6. `IdentityConvergenceSettings.bindings()` already
  returns them, and a unit test pins its exact keys.
- Compose every stage, review queue, archive, forget and backfill with the base
  `EntityProfileRefresher`; delete `ConvergingProfileRefresher`, `recluster_entities`,
  HAC, split, `ClusterConfig`, `NeighborhoodReport`, `RECLUSTER_TXN_*` and the cluster
  locks; move `apply_merge`, unmerge and the gather SQL into the identity module.
- `auto_merge_enabled` temporarily defaults to `false` (sequencing rule above), so this
  slice changes no stored identity.
- Tests: design §15 unit items, PostgreSQL items 1–10, 13, 19, 20 and 22 with a recording System One
  fake, and the measured-shape load test; `test_reuse_lifecycle.py` and
  `test_d140_text_origin_pg.py` stay green unchanged.

## 2. Autonomous identity: no proposals, explicit decisions, seeding

**Delivery state:** design amendment in review (PR #722); implementation not started.

Design amendment of 2026-12-02 (§8.3, §8.4). After this slice no identity outcome
waits for review.

- **No proposal queue** (§8.1–§8.3). The job writes no `review_queue` rows: remove the
  proposal ids, the blast-radius CTEs, retirement and supersession from
  `_APPLY_VERDICTS` and the merge transaction. A guard refusal records `guard_refused`
  while the new setting `guarded_merge_accept` is unset (its default: no guarded merge
  until a passing guarded-stratum record sets it); once set, it merges as
  `guard_merged` at `p_same ≥ guarded_merge_accept`, with no cross-setting validation
  (in (0, 1], not in the verdict key, in the generation). A merge transaction that
  skips a pair whose verdict row is unchanged records `no_action`. Auto-merge off is a
  dry run whose merge phase evaluates the guards, without the star rule or any merge,
  and records `would_merge` or `guard_refused`; it still writes `pair_different` links.
- **Standing cannot-links** (the full rule is design §2; used by §5 step 3 and
  §8.1–§8.3): nomination, the merge transaction, the dry run and the guard-refusal
  query probe two different closures and treat as excluding an explicit (`human`) row
  (always effective: explicit rows are never retired) and an effective
  `supported_different` row; **nomination alone** also excludes on an effective
  automatic `pair_different` row while its verdict stands (`choice = different`,
  `p_different ≥` the current threshold, the current `model`, `question_version` and
  `state_fingerprint`, both profile hashes current, both entities active) — the other
  readers only ever see a pair whose verdict says `same`, where that arm cannot hold.
  An explicit merge retires only automatic rows (`supported_different`,
  `pair_different`). Read-time only: no write, lock or constraint, and it covers
  slice-1 verdict rows. Automatic upserts keep slice 1's predicate (`basis <> 'human'
  AND (NOT is_effective OR basis = 'legacy_binary')`), so automation never rewrites a
  `human` row; a `different` on such a pair records its outcome with no link write.
- **Outcome log** (§6, §8.3): `outcome`, `guard_kind`, `guard_bar`, `outcome_at` on
  `identity_pair_verdicts`, written by the apply statement and the merge transaction
  (which locks the pair's verdict row `FOR UPDATE` after its entity rows, so its
  compare-and-set outcome write cannot lose to a dry run's);
  the guard facts in `merge_events.evidence`; the outcome/guard check; the
  current-guard-refusals query with its path cycle guard and its partial index;
  `inspect` and the settle report count outcomes by kind and report
  `current_guard_refusals` by guard and `error_codes` (count of remaining rows per
  `last_error_code`, which surfaces `identity_jev_model_unknown`). The settle report's `remaining` becomes the §10
  object (`requests`, `consolidation_items`, `requested_reversals`, `repairs`, each
  `unparked`/`parked`; the consolidation counts are zero until slice 3), replacing
  slice 1's `{requests, due, parked}`, and `stopped_because` takes the §10 values.
- **Explicit decisions** (§8.4): the stored label stays `human`, documented as "an
  explicit decision recorded by a principal (an agent, an operator or a user)" in the
  prose of the `memory_v1` query-space reference and catalog docs, the schema comments
  and the docs; no enum value, view definition, column comment or manifest entry
  changes, so `surface_manifest_hash` does not roll. The spine operation `decide_pair` (merge / keep_apart, principal; no free-text note):
  refusals for identical, unknown, retired and unrooted ids; `keep_apart` writes only
  the named-ids cannot-link; the separating-merge rule over forward merge events
  (a reversal is a row another row's `reversed_by` names, through the new partial index
  `ix_merge_events_reversed_by`; newest match; an edge with no event refuses); the
  edge choice over every merge edge on the path between the two ids — automatic before
  explicit, then newest in merge order (`merge_seq`, legacy rows first) — and its refusal when a path
  edge has no event; the
  explicit merge into the older root, retiring every effective automatic cannot-link
  (`supported_different`, `pair_different`); post-commit
  reversals and refresh as unmerge does; the §12 lock order; fixed content-free
  `reason` strings. Explicit cannot-link upserts clear
  automatic provenance. Unmerge applies one rule to every merge shape (newest,
  sibling, interior): it refuses, writing nothing, a merge whose absorbed entity is no
  longer `merged` into its survivor or whose survivor does not end in an active root
  (`_RESTORE_ABSORBED` must match exactly one row); it locks its entities and the live
  root ascending `FOR NO KEY UPDATE`, stamps `principal_id` on the reversal row, clears
  the live root's and the restored entity's profiles in its transaction, writes its
  `(survivor, absorbed)` explicit cannot-link (explicit rows are never retired, so they
  bind again with no write once their entities are separate), queues
  the live roots, returns the existing reversal (`already_reversed: true`) for a reversed
  merge, refuses a reversal row's id, reports `snapshot_erased: true` for a snapshot
  forget scrubbed, and records kept cross-identity supersessions
  (against the live root's whole closure) on its reversal event instead of raising
  review items: remove `_flag_ripple` and its `split_cluster` writes. Forget's
  merge-event scrub strips `kept_supersessions` entries that name a fact it erases
  (design §12, test 17's case). Its consolidation
  reversals — of the reversed merge's own items only (§8.4, §8.5.4) — have nothing to
  act on until slice 3 creates consolidation items. Every `merge_events` insert (`apply_merge`, the reversal row)
  happens after taking the identity epoch exclusive, so the `merge_seq` sequence value
  it draws is the merge order (existing rows stay NULL: legacy, ordered by
  `(decided_at, merge_id)` before every numbered row) (design §8.5.1); every merge-order comparison (frozen
  sides, the `keep_apart` edge choice, the newest-forward-event lookup, the merge
  list) uses that order, and `decided_at` is otherwise display only. Automatic writers never rewrite an
  explicit row, and explicit rows are never retired. The HTTP, CLI and MCP surface is slice 4.
- **Remove `ReviewQueue.decide_merge`** and its `merge_cluster` handling. No public
  surface calls it (checked: no HTTP route, CLI command, MCP tool, Python SDK method or
  TypeScript contract), so nothing is removed from the public surface.
- **Setup** (§9): every setup retires, unconditionally and idempotently, every pending
  or deferred `merge_cluster` item (HAC-era and `identity_pair`) and ripple
  `split_cluster` item; enqueues a slot whenever unparked identity work exists,
  generation change or not (work a dead-lettered slot stranded resumes at the next
  start); generation seeding (§9), new in this slice, with `MERGE_CONSOLIDATION_VERSION`
  in the generation hash. Forget deletes the verdict rows of entities it
  retires and of surviving entities whose profile it clears (§12). Bump
  `IDENTITY_CONVERGENCE_VERSION` for the new outcome semantics.
- **Member-local profile retirement** (§13): the refresher keeps profiles on active
  roots and clears merged rows without provider calls, and `apply_merge` clears the
  absorbed row's profile columns in the merge transaction beside the survivor's
  (§8.2 step 5).
- **Pinned Jev release** (§6, §7.3): `IdentityConvergenceSettings.jev_release`
  (`REMEMBERSTACK_IDENTITY_JEV_RELEASE`, default `jev-1.14`) replaces
  `TypeSafeSettings.model` for identity and consolidation;
  `TypeSafeSystemOneClient.wire_model_id(release)` maps it per route (shared with
  D167); the profile refuses to build whenever the System One route is missing,
  unsafe or the release unmapped, whatever the facts layer says. Verify `jev-1.14`'s two wire ids
  against both routes' model catalogues (free listing calls; D167's WP-R.1 makes the
  same check) and record the result in the PR. Classify a 404 naming the model as
  unknown as `identity_jev_model_unknown`: an outage with its own code that stops the
  run's submissions, backs off without counting or parking, is surfaced by `inspect`
  and the settle report, and resumes by itself once the route serves the release
  (§7.3). **Release notes and docs** declare
  this upgrade break: such a deployment, API included, no longer starts (§13). They
  name the configurations it stops: a non-Jev fact engine with no routable System
  One; a non-OpenRouter model provider without `model_provider_settings`, on either
  route; and the direct `typesafe` route without a TypeSafe key, which the profile now
  checks at build (§7.3). They
  also declare the paid re-key (§13): the verdict key's model changes from the System
  One model setting to the release name and the release enters the generation, so the
  first start re-asks every nominated pair once — one Jev call per nominated pair (two
  with `ask_both_orders`).
- **Slice-1 residuals:** meter every in-flight call before raising an unexpected
  error (§7.3); heal embedding outages back off without counting and never park, only
  refusals count (§4.2, §4.3); one failure code per request and run (§4.3); the final
  check ignores prepared transactions (§4.1).
- **Generation-aware runs** (§4.1, §9): the request-completion statement completes
  rows only while the run's generation is the recorded target, each merge transaction
  re-reads the target under the epoch and skips on a mismatch, and a run whose
  generation differs (or that finds no target row) takes no batch and only runs its
  final check; a mismatch logs `identity_generation_mismatch` once per process,
  `inspect` and the settle report show `generation`, and the operations command refuses
  with `generation_mismatch`; setup records the target generation (`seeded_at` NULL)
  before the first seed page and sets `seeded_at` when the seed completes; the verdicts
  revision's downgrade deletes the generation rows and restores `seeded_at NOT NULL`. This must ship here, a release before slice 6, so the
  auto-merge flip's reseed happens with every worker able to yield. **Rollout of this
  slice:** slice-1 workers have no check and may drain reseeded requests under their
  own rules while the rollout runs (auto-merge off by default, so no identity changes);
  their verdict rows keep stale outcome columns or are keyed by the old model value,
  and are recomputed or re-asked at their roots' next check (design §6, write; the
  once-per-pair re-key of §13); proposals they write after the last new process's
  setup stay pending until the next setup retires them.
- **Outage backoff** (§4.2, §4.3): on an outage (Jev unavailable, unknown model, heal
  embedder) a run backs off every request it took and did not complete, uncounted,
  and the `outage_backoffs` exponent grows to the 6 h cap, so during a lasting outage
  each queued root is attempted at most once per 6 h; still
  never parks.
- **Migrations** (§8.4; D160-safe additions, D161 lock timeout and `55P03` retry),
  one hot table per revision so no revision waits for one table's lock while holding
  another's. Assign revision numbers from the Alembic head at implementation time.
  Start with `resolution_exclusions` (`principal_id`, its FK to `ingest_principals`
  `ON DELETE SET NULL (principal_id)` and principal check, `NOT VALID`, never
  validated, exactly as `p9_21_0042`; it locks `ingest_principals` in `SHARE ROW
  EXCLUSIVE` first, then its table; column and table comments); then
  `merge_events` (the same for its `principal_id`; the sequence
  `merge_events_merge_seq` and `merge_seq bigint` added with no default, then its
  default set to `nextval(…)` in a separate statement, so no row is rewritten and
  existing rows stay NULL; column comments); then
  `identity_pair_verdicts` (outcome columns, their checks and the outcome/guard
  check, `NOT VALID`; column and table comments; makes
  `identity_convergence_generations.seeded_at` nullable and deletes that table's rows so
  the next setup reseeds — only setup writes that table, so this second table closes no
  lock cycle); then `identity_check_requests` (`outage_backoffs smallint NOT
  NULL DEFAULT 0`, metadata only; column comment); then one comment-only
  revision for `resolution_decisions`, `resolver_versions` and `review_queue`
  (`COMMENT ON` takes `SHARE UPDATE EXCLUSIVE`, which blocks no writer); then
  autocommit — `ix_identity_pair_verdicts_guard_refused`
  and `ix_merge_events_reversed_by` `CONCURRENTLY`, resumable, refusing offline `--sql`
  mode both ways, its downgrade dropping them `CONCURRENTLY IF EXISTS` in
  `autocommit_block()`. Comment texts exactly as the schema design (design §8.4 lists
  them), so the catalog contract holds. Downgrades run in reverse, each fencing only its
  own table (the two principal ones take `ingest_principals` first, then their table,
  since dropping the foreign key also locks it; a decision in flight may meet them in a
  `40P01`, retried by its caller, the downgrade rerun): the `merge_events` one refuses
  while a `principal_id` is recorded, and so does the `resolution_exclusions` one (in
  the style of `0084`'s fenced guard; an operator clears a refusal by nulling the
  principals with an explicit statement, or does not downgrade); otherwise each drops
  what it added and restores the previous comments. No change to the migration runner.
- Tests (§15): add the outcome-table and failure-precedence unit items, the in-flight
  metering and release-mapping unit items, PostgreSQL items 5 (explicit rows never retired
  or rewritten, standing links), 6 (star rule with the outcome log), 7 (guarded merge,
  dry run, refusal query), 8 (skips, the verdict-row lock and compare-and-set, the
  reached set), 10's `outage_backoffs` clause (outages back off every taken request to
  the 6 h cap, uncounted), 11(a) (explicit decisions and unmerge at the spine), 12
  (retirement, reseed and generation-aware runs: rolling change, a run in flight
  across a seed, no target row, the mismatch report), 14, the `kept_supersessions` case of item 17 (the rest of 17 needs
  consolidation items: slice 3), 18's `remaining` shape and progress rule, 23
  (migrations) and 24 (routing, unknown model), the prepared-transaction case of item 1
  and the heal-outage case of item 4. Remove the
  slice-1 proposal tests (proposal writing, supersession, retirement, re-proposal after
  an alias re-ask, the `decide_merge` lock interleaving and its changed-candidate
  refusal) and unmerge's ripple-review test.

## 3. Fact consolidation

**Delivery state:** not started.

- Migration: `merge_consolidation_items` (with `incoming_side`, `last_error_code` and
  `reversal_requested_at`) and its two partial indexes; adjudication
  outcomes `consolidated_into` and `reopened_unmerge` (autocommit enum additions) and
  the item's `reversal_result`; `fact_believed_at` recreated and
  `lifecycle.py`'s reopen SQL updated for the new close/reopen outcomes.
- Merge transactions (job and explicit merges) insert the smaller side's items,
  subject-side and object-side; the run drains due items (§8.5.2) with the
  consolidation question set, stored answers and snapshot revalidation.
- The consolidation entry point built on the writer's primitives (support-pointer move,
  recounts, window update with transcript, adjudication rows, single-fact projection
  repair with `invalidate_profiles = False`) under `application_block` on the incoming
  fact's subject root (§8.5.3).
- Unmerge in two parts: the marker transaction (deletes the reversed merge's open
  items, sets `reversal_requested_at` on its own completed folds and caps while
  resetting `failed_attempts`, `last_error_code` and `retry_after`,
  enqueues a slot), then per-item reversals of its own items, newest completed first,
  with single-fact repairs, within the in-call budget; the job drains the rest, reported
  as `pending` (§8.5.4); a run drains due requested reversals before open items
  (§4.2). Sides are frozen to the merge event (§8.5.1) for candidates and
  the guard; the item apply's side guard (§8.5.3 step 1) drops an open item whose
  incoming fact an unmerge of another merge detached (`dropped`, `side_detached`) and
  re-asks one whose stored target alone left; a per-item reversal locks its item row,
  requires `reversed_at IS NULL`, and completes as `kept` when its two facts' side
  entities (subject, or object for an object-side item) are in one closure again.
- Forget sweep step 1 erases (scrubs to a terminal `outcome = erased`,
  `reversal_result = erased`, scoped to the sweep's `_MERGE_COMPONENT` merges)
  consolidation items touching the forgotten document; no review row in any order
  (archive and forget design §3.3). A reversal step whose fact a later decision changed
  records `reversal_result = kept` instead of a review row.
- Consolidation items and requested reversals never park: past `max_attempts` they
  keep retrying at the 6 h backoff cap, counted as `unparked` work with their codes
  (design §4.3); the item table has no `parked_at`.
- `--until-settled` waits for open items, requested reversals and
  pending, running or failed consolidation repairs, and fails on a dead-lettered one; `inspect` reports them.
- Tests: design §15 PostgreSQL items 11(b), 15, 16 (own-items-only reversal, the
  retry-state reset, other merges' items left unchanged, the side guard and the
  object-side `kept` rule), 17
  (consolidation-item erasure in every order), 18 and 19's consolidation clause (an
  item failing past `max_attempts` keeps one slot per 6 h), and load test (c);
  `test_reuse_lifecycle.py` stays green.

## 4. Agent surface

**Delivery state:** not started.

Requires slice 3 merged: the surface makes explicit merges reachable, and a merge made
before consolidation items exist is never consolidated.

- `GET /identity/merges`, `POST /identity/merges/{merge_id}/unmerge` and
  `POST /identity/pairs/decision` (`{entity_a, entity_b, decision: merge |
  keep_apart}`, calling slice 2's `decide_pair`); the `remember identity merges |
  unmerge | decide` CLI commands; the three MCP tools (`list_identity_merges`,
  `unmerge_identity`, `decide_identity_pair`) in the shared catalogue; Python SDK
  methods and TypeScript parity entries (D141); OpenAPI export. There is no proposals
  inbox: no `GET /identity/proposals` and no proposal-decision route.
- The principal reuses the ingest-principal mechanism as it exists (ingest principal
  design §2.3–§2.4): the `X-Ingest-Principal-Kind` / `X-Ingest-Principal-Ref` header
  pair, believed only under `trusted_principal_source` with full `write` authority,
  upserted to its `ingest_principals` row and stored as `principal_id` on the explicit
  cannot-link and merge event; untrusted or absent attribution stores NULL and is not
  rejected. No principal is derived from the credential. The principal upsert runs in
  its own transaction before the decision takes the identity epoch (design §12).
  Identity responses carry `principal_id` only, as an opaque correlation id; this
  slice adds no principal read path.
- `ix_merge_events_recent` on `merge_events (deployment_id, merge_seq DESC NULLS LAST,
  decided_at DESC, merge_id DESC)`, built `CONCURRENTLY` (plain table); the merge list
  pages newest first in merge order.
- Tests: design §15 items 11(c) and 21 and the client/parity contract checks.

## 5. Calibration fixture and harness (alongside slice 3)

**Delivery state:** not started.

- Build the labelled pair fixture (§11): nominator output on the ten retained LoCoMo
  Full-v45 stores plus synthetic hard negatives and positives — at least 300 pairs, 150
  `same` and 100 hard `different` — and the guarded-pair stratum — at least 200 hub/hub
  and large-closure/large-closure pairs, at least 130 `same` and 60 hard `different`,
  synthesized where the stores have too few (a zero-error Wilson bound of 0.97 needs
  125 qualifying pairs, at least 50 of them real pairs from the stores); labels;
  a harness that runs the exact question over the fixture in both orders and computes
  the Wilson bounds, including the guarded stratum's bound for
  `guarded_merge_accept`.
- Then the modest paid calibration run (needs explicit authorization of call budget and
  spend), as soon as the harness works: the order-swap measurement (set
  `ask_both_orders` above the 2 % tolerance), the three thresholds, and — once slice 3
  exists — the consolidation decision sample. Record `benchmarks/d166.md` with the
  release, served model and question version. `guarded_merge_accept` stays unset
  unless the guarded stratum passes, including its real-pair minimum (design §11
  item 4).

## 6. LoCoMo protocol identity and the default flip

**Delivery state:** not started.

Requires slices 3 and 4 merged, and slice 2's generation-aware runs shipped in an
earlier release (so the flip's reseed is never drained by a worker that cannot
yield): auto-merge on needs fact consolidation (slice 3) and
changes stored identity without review, so the agent surface that lists, unmerges and
decides merges — the reversibility path (slice 4) — must be reachable before it is the
default.

- **Protocol identity, together with the flip (no paid run).** It lands with or after
  the calibration record, in the flip's pull request, and pins the thresholds the
  flip ships (below). New protocol identity
  after `full-v47` with the §5.1 settlement step of the
  [LoCoMo design](../designs/locomo_benchmark_design.md#51-identity-settlement-d166),
  auto-merge pinned on, and the identity settings, configured release and question
  version added to the readiness bindings (`_model_bindings`) from
  `IdentityConvergenceSettings.bindings()`. Slice 1 left them out because adding them
  before a new protocol identity exists would break the frozen `full-v47` ingest pin.
  D167's recognition bindings (`document_binding_generation`, `resolver_version`,
  `t4_match_accept`, `entity_resolution`) are not part of this identity: D167 merges
  only after this settle step and protocol identity exist (conservative recognition
  plan, steps 2–3), and its WP-R.5 bumps the protocol once more to pin them.
- Set the threshold defaults the owner chose from the latest passing calibration
  record, never below the record's passing cutoff (design §11 item 5;
  `guarded_merge_accept` only if the guarded stratum passed). The current choice,
  from the 2026-12-03 record, is `merge_threshold` 0.80 and `different_threshold`
  0.90, with `guarded_merge_accept` unset (reason in
  [the record](../../benchmarks/d166.md)). The flip also sets `ask_both_orders` to
  `true`: the record's order-swap disagreement, 6.95 %, exceeds the 2 % tolerance
  (design §11 item 6). Flip `auto_merge_enabled` to `true` in
  the pull request that carries the calibration record or the one right after it,
  together with the protocol identity above.
- Replay qualification on private clones of the retained stores with auto-merge on
  (§15), reported in the record the flip pull request carries: zero
  labelled-`different` merges, and no labelled `same` group left `guard_refused`.
  **The flip requires it to pass** — a record without a passing replay qualification
  does not flip the default. Re-evaluate the hosted project's 15 labelled
  proposals privately; report aggregates only.

## 7. conv-42 (paid, separate)

**Delivery state:** not started.

- Run conv-42 end to end on the protocol identity that pins both D166 and D167 (D167's
  WP-R.5 identity; its WP-R.6 is this run), with explicit authorization of revision,
  call budget and spend; report judge accuracy against the previous protocol's conv-42
  result and the settlement report.

## Follow-up after the flip: identity question rework and recalibration

**Delivery state:** not started. It is planned for the release after the flip and is
not part of slice 6.

- Rework Jev's identity question, under a new question version, so its `same`
  probabilities spread better. On the 2026-12-03 record, `p_same` reaches 0.90 on
  only 51 of the 237 true `same` pairs the passing cutoff 0.34 merges, so a high
  `merge_threshold` misses most duplicates.
- Recalibrate the new question with harder negatives that resemble real-world data,
  entities that sound alike but are different, added to the fixture. The paid run
  needs explicit authorization of call budget and spend. The owner then chooses the
  defaults from the new record (design §11 item 5).

## Public documentation

Per D66 the docs ship in the same pull request as the behaviour: slice 1 documents the
identity settings, `remember ops converge-identities` and `inspect`, the cost model and
what auto-merge means; slice 2 the outcome log, guarded merges, the dry run, explicit
decisions, the setup re-seed and the removed proposals; slice 3
consolidation; slice 4 the HTTP, CLI and MCP reference pages; slice 6 the flip's
defaults and auto-merge on. Slice 2's release notes and configuration docs also declare
the build refusal without a routable Jev. Each keeps `/docs/project/not-built-yet` truthful.
