# Periodic identity convergence — delivery order (D166)

Build order for the [periodic identity convergence design](../designs/periodic_identity_convergence_design.md)
([analysis](../analysis/periodic_identity_convergence_analysis.md),
[D166](../../decisions.md#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log)).
Each slice is one independently mergeable pull request that removes what it replaces in
the same change, ships the design §15 tests it can satisfy, updates the public docs for
what it ships (D66), passes `uv run ruff format --check src/ benchmarks/ && uv run ruff
check src/ benchmarks/ && uv run pyright src/ benchmarks/`, and is reviewed before merge.
Every slice states in its PR that it changes no CLAUDE.md Rule 4 reuse key.

Sequencing, as definition of done: automatic merges change stored identity without
review, so `auto_merge_enabled` ships `false` (slice 1: review proposals; slice 2: the
dry run) until calibration exists and the agent surface (slice 4), the reversibility
path of automatic merges, is reachable. Auto-merge on is the intended final shape: the
calibration fixture and harness (slice 5) start alongside slice 4, the modest paid
calibration run follows as soon as they work, and the pull request that flips the
default to `true` (slice 6) carries the calibration record, or immediately follows the
one that does, and lands only after slice 4. **The flip never lands without its
benchmark protocol:** the new LoCoMo protocol identity — its §5.1 settle step,
`REMEMBERSTACK_IDENTITY_AUTO_MERGE_ENABLED=true` and the thresholds the flip ships
pinned, and the identity bindings in `_model_bindings` — lands together with the flip,
with or after the calibration record, so no `full-v47` run ever sees timing-dependent
merges it does not pin or settle, and the protocol never pins uncalibrated thresholds.
The paid conv-42 run is a separate step after it. Releases keep their normal cadence; nothing
here holds a release.

**Simplification, 2026-12-03 (owner).** Fact consolidation after a merge is out of
scope, so the former slice 3 (consolidation) is dropped and nothing below depends on
it; explicit decisions carry no principal attribution; merges have no `merge_seq`
order; `keep_apart` inside one closure is refused (`already_merged`) instead of
reversing a merge; downgrades are plain. Design §16 lists every removal and why. Slice
numbers are kept so earlier references stay valid.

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
- Tests: design §15 unit items and PostgreSQL items 1–10, 13, 15's scheduling clause,
  16's hub-guard index clause and 18 (numbered as after the 2026-12-03 simplification),
  with a recording System One fake, and the measured-shape load test; `test_reuse_lifecycle.py` and
  `test_d140_text_origin_pg.py` stay green unchanged.

## 2. Autonomous identity: no proposals, explicit decisions, seeding

**Delivery state:** design amendment merged (PR #722), simplified 2026-12-03 (design
§16); implementation in review as #743.

After this slice no identity outcome waits for review. What it ships:

- **No proposal queue** (design §8.1–§8.3). The job writes no `review_queue` rows; the
  proposal ids, blast-radius CTEs, retirement and supersession are gone from
  `_APPLY_VERDICTS` and the merge transaction. A guard refusal records `guard_refused`
  while `guarded_merge_accept` is unset (its default) and merges as `guard_merged` at
  or above it once set (in (0, 1], not in the verdict key, in the generation). A merge
  transaction that skips a pair whose verdict row is unchanged records `no_action`.
  Auto-merge off is a dry run that evaluates the guards without the star rule, records
  `would_merge` or `guard_refused`, and still writes `pair_different` links.
- **Standing cannot-links** (design §2): read-time only. Every reader honours explicit
  (`human`, never retired) and effective `supported_different` rows; nomination alone
  also honours an effective `pair_different` row while its verdict stands. Automatic
  upserts keep slice 1's predicate, so automation never rewrites a `human` row.
- **Outcome log** (§6, §8.3): `outcome`, `guard_kind`, `guard_bar`, `outcome_at`, the
  outcome/guard check, compare-and-set outcome writes (the merge transaction locks the
  verdict row `FOR UPDATE` after its entity rows), guard facts in
  `merge_events.evidence`, and the current-guard-refusals query with its partial index.
  `inspect` and the settle report show `current_guard_refusals` by guard and
  `error_codes`; the settle report also counts outcomes by kind (`verdicts`).
- **Explicit decisions** (§8.4): the stored label stays `human`, documented as "an
  explicit decision" with no attribution, so no enum, view or manifest entry changes
  and `surface_manifest_hash` does not roll. The spine operation
  `decide_pair(deployment_id, entity_a, entity_b, decision)` refuses with stable codes
  (`unknown_decision`, `same_entity`, `unknown_entity`, `retired_entity`,
  `unrooted_entity`, `already_merged`, `merge_failed`); `keep_apart` on two roots links
  the two named ids; `keep_apart` inside one closure is refused with `already_merged`,
  naming the unreversed forward merge events on the path between the ids (a reversal
  is a row another row's `reversed_by` names, through `ix_merge_events_reversed_by`);
  `merge` merges into the older root and retires the effective automatic links between
  the two closures. Unmerge reverses any merge shape (newest, sibling, interior),
  refuses stale redirects, returns `already_reversed: true` for a reversed merge,
  reports `snapshot_erased`, writes the explicit `(survivor, absorbed)` link, clears
  the live root's and restored entity's profiles and queues the live roots; it leaves
  cross-identity supersessions as decided, with no record and no `_flag_ripple`
  `split_cluster` items. The HTTP, CLI and MCP surface is slice 4.
- **Remove `ReviewQueue.decide_merge`** and its `merge_cluster` handling; no public
  surface called it.
- **Setup** (§9): every setup retires pending or deferred `merge_cluster` and ripple
  `split_cluster` items, enqueues a slot whenever an unparked request exists, and on a
  generation change publishes the target generation (`seeded_at` NULL) **under the
  identity epoch held exclusive**, then seeds in pages and marks the seed complete.
  Forget deletes the verdict rows of entities it retires or whose profile it clears.
  `IDENTITY_CONVERGENCE_VERSION` is bumped for the new outcome semantics.
- **Generation-aware runs** (§4.1): completion and every outcome write require the
  run's generation to be the target; the merge transaction re-reads the target under
  the epoch it holds through commit and skips on a mismatch, writing no outcome; a run
  of another generation takes no batch; a mismatch logs `identity_generation_mismatch`
  once per process, and the operations command refuses with `generation_mismatch`.
  This ships a release before slice 6, so the flip's reseed is never drained by a worker
  that cannot yield. **Rollout:** slice-1 workers have no check and may drain reseeded
  requests under their own rules while the rollout runs (auto-merge is off, so no
  identity changes); their rows are recomputed or re-asked at their roots' next check
  (design §6, write; §13), and proposals they write are retired at the next setup.
- **Member-local profile retirement** (§13) and the **pinned Jev release** (§6, §7.3):
  `jev_release` (`REMEMBERSTACK_IDENTITY_JEV_RELEASE`, default `jev-1.14`) mapped per
  route by `TypeSafeSystemOneClient.wire_model_id`; the profile refuses to build
  without a routable, safe System One whatever the facts layer says; a 404 naming the
  model is `identity_jev_model_unknown`, an uncounted outage. Release notes and docs
  declare the upgrade break and the one-time paid re-key (§13).
- **Outage backoff** (§4.2, §4.3): an outage backs off every request the run took and
  did not complete, uncounted, through `outage_backoffs`, to the 6 h cap; slice-1
  residuals (in-flight metering before raising, heal outages uncounted, one failure
  code per request and run, prepared transactions ignored by the final check).
- **Settle report** (§10): `remaining` is `{unparked, parked}` over identity check
  requests, replacing slice 1's `{requests, due, parked}`; `stopped_because` is one of
  `generation_mismatch`, `seed_incomplete`, `parked_work_remains`, `no_progress`,
  `max_wait_exceeded`, and `--max-wait-s` caps the whole settle. Settled requires the
  target's seed to have completed.
- **Migrations** (§8.4), one hot table per transactional revision: `p9_69_0090` the
  outcome log and nullable `seeded_at` (its downgrade deletes the generation rows and
  restores `NOT NULL`); `p9_70_0091` `outage_backoffs`; `p9_71_0092` comments on five
  tables; `p9_72_0093` the two partial indexes built `CONCURRENTLY`, refusing offline
  `--sql` mode. Downgrades are plain.
- Tests (§15): the unit items for outcomes, failure precedence, in-flight metering,
  release mapping and the settle loop; PostgreSQL items 7, 8, 9, 11, 12 (including
  setup under the epoch), 14 and 17, the prepared-transaction case of item 1, the
  heal-outage case of item 6, the outage-backoff case of item 10, the merged-row
  profile case of item 13, the settle cases of item 15 and slice 2's migrations in
  item 16. Slice 1's proposal tests and unmerge's ripple-review test are removed.

## 3. Fact consolidation — dropped

**Delivery state:** dropped by the owner on 2026-12-03 (design §14, §16). Merges are
redirects; no consolidation table, outcomes or reversal machinery is built. Whether
consolidation returns is decided by the conv-42 evaluation (slice 7): if duplicate or
stale facts on merged survivors cost answers, a new, non-reversible design and decision
come first, and only then a slice.

## 4. Agent surface

**Delivery state:** implemented in this pull request, stacked on slice 2 (#743).

- `GET /identity/merges`, `POST /identity/merges/{merge_id}/unmerge` and
  `POST /identity/pairs/decision` (`{entity_a, entity_b, decision: merge |
  keep_apart}`, calling slice 2's `decide_pair`); the `remember identity merges |
  unmerge | decide` CLI commands; the three MCP tools (`list_identity_merges`,
  `unmerge_identity`, `decide_identity_pair`) in the shared catalogue; Python SDK
  methods and TypeScript parity entries (D141); OpenAPI export. No proposals inbox.
- Every refusal reaches every surface with its stable code (`already_merged` with its
  `merge_ids`); responses carry no source text and no caller identity.
- `ix_merge_events_recent` on `merge_events (deployment_id, decided_at DESC, merge_id
  DESC)`, built `CONCURRENTLY` (plain table, online only); the merge list pages newest
  first by `decided_at`.
- Tests: design §15 item 19 and the client/parity contract checks.

## 5. Calibration fixture and harness (alongside slice 4)

**Delivery state:** not started.

- Build the labelled pair fixture (§11): nominator output on the ten retained LoCoMo
  Full-v45 stores plus synthetic hard negatives and positives — at least 300 pairs, 150
  `same` and 100 hard `different` — and the guarded-pair stratum — at least 200 hub/hub
  and large-closure/large-closure pairs, at least 130 `same` and 60 hard `different`,
  synthesized where the stores have too few (a zero-error Wilson bound of 0.97 needs
  125 qualifying pairs, at least 50 of them real pairs from the stores); labels; a
  harness that runs the exact question over the fixture in both orders and computes the
  Wilson bounds, including the guarded stratum's bound for `guarded_merge_accept`.
- Then the modest paid calibration run (needs explicit authorization of call budget and
  spend), as soon as the harness works: the order-swap measurement (set
  `ask_both_orders` above the 2 % tolerance) and the three thresholds. Record
  `benchmarks/d166.md` with the release, served model and question version.
  `guarded_merge_accept` stays unset unless the guarded stratum passes, including its
  real-pair minimum (design §11 item 4).

## 6. LoCoMo protocol identity and the default flip

**Delivery state:** merged (PR #765): the defaults below, the identity readiness
bindings, `RS-LoCoMo-Full-v48` with the §5.1 settle step, and the replay
qualification recorded in [`benchmarks/d166.md`](../../benchmarks/d166.md#replay-qualification-2026-12-06).
The hosted project's 15 labelled proposals were not re-evaluated (see the record).

Requires slice 4 merged and slice 2's generation-aware runs shipped in an earlier
release (so the flip's reseed is never drained by a worker that cannot yield):
auto-merge on changes stored identity without review, so the agent surface that lists,
unmerges and decides merges must be reachable before it is the default.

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
  only after this settle step and protocol identity exist (its
  [dependency on D166](conservative_recognition.md#dependency-on-d166): recognition
  mints when unsure and leaves late merges to this job, so its resolver cut needs the
  job running and the settle step with its protocol identity in place), and its
  WP-R.5 bumps the protocol once more to pin them.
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
  labelled-`different` merges, and no labelled `same` group left `guard_refused`; it
  also reports duplicate current facts per survivor, the input to slice 7's
  consolidation question. **The flip requires it to pass.** Re-evaluate the hosted
  project's 15 labelled proposals privately; report aggregates only.

## 7. conv-42 (paid, separate)

**Delivery state:** not started.

- Run conv-42 end to end on the protocol identity that pins both D166 and D167 (D167's
  WP-R.5 identity; its WP-R.6 is this run), with explicit authorization of revision,
  call budget and spend; report judge accuracy against the previous protocol's conv-42
  result and the settlement report, including whether duplicate or stale facts on
  merged survivors cost answers (the consolidation trigger, design §14).
- The run starts from a revision that holds D171's WP-R.8
  ([plan](conservative_recognition.md)) and slice 8 below: Full-v49's current pins
  include both ([LoCoMo design §8.2](../designs/locomo_benchmark_design.md#82-d167-recognition-qualification)).

## 8. Same-name merge bar, hub-guard exemption and one-order refusal (D172)

**Delivery state:** implemented in this pull request.
[D172](../../decisions.md#d172-same-name-pairs-their-own-merge-bar-no-hub-guard-one-order-to-refuse);
[analysis](../analysis/same_name_merge_bar.md); design §2 (same-name pair, merge bar),
§5 step 1, §7.2, §8.1, §8.2 rules 2 to 5, §8.3, §10, §11, §13, §14 and §15.

The evaluation of release 0.22.24 showed the job leaving most of the duplicates
D167 creates in place: on LoCoMo `conv-42` 1 % of the same-name `same` verdicts in
force reached the 0.80 bar, the hub guard recorded five refusals of pairs between one
speaker's entities that did, and fewer than a quarter of the pairs among a speaker's
entities were compared at all. On a real
document store identity checks became the largest group of provider calls, and at
least four pairs in five were asked a second time after a first answer that could not
lead to a merge. One pull request, with no paid run and no migration:

- **Setting.** `IdentityConvergenceSettings.same_name_merge_threshold`
  (`REMEMBERSTACK_IDENTITY_SAME_NAME_MERGE_THRESHOLD`, 0.60, in (0, 1]), in
  `generation()` and `bindings()`. `IDENTITY_CONVERGENCE_VERSION` becomes
  `identity-convergence-2026.12b`.
- **Pair kind.** A same-name pair is two roots with equal, **non-empty**
  `entities.normalized_name`. One predicate decides the kind wherever a verdict
  turns into an outcome: the batch that collects merge-worthy pairs, the outcomes
  passed to the apply statement (cached verdicts included), the merge transaction and
  the dry run (each from the roots it loads itself; the root loader reads
  `normalized_name`), and the current-guard-refusals query. One function gives a
  pair's merge bar, used by the batch, the apply statement's outcomes and that
  query. The merge transaction and the dry run read the kind only for the hub guard
  and need no second check of the bar: their existing profile-hash check already
  skips a renamed root.
- **Hub guard.** Not evaluated for a same-name pair, whose documents are not counted;
  the closure guard is unchanged and is the only guard such a pair can record.
- **Order rule.** With `ask_both_orders`, the reverse order is submitted only after a
  valid forward `same`; `orders_asked` is written per verdict.
- **Nomination order.** Spelling candidates of equal similarity are ranked oldest
  first (`created_at`, then entity id) before the eligibility filter and the
  `name_candidates` cut. The vector candidates' order is unchanged.
- **Every place that names the identity settings.** The engine status and the D166
  replay bind the new threshold in the current-guard-refusals query
  (`identity_convergence.py`, `benchmarks/d166_calibration/replay.py`), and the
  replay's report lists it among its settings; `compose.yaml` passes the variable to
  every service that already receives the identity settings.
  A setting missing from one of them gives its process another generation, and its
  workers then yield instead of settling.
- **Calibration record** (`benchmarks/d166_calibration`). The harness keeps
  reproducing the 2026-12-03 record as it was made (one bar, both orders combined);
  only its calls into the engine's outcome helper follow the helper's new signature.
  One offline test replays the recorded answers under D172's rules and asserts the
  numbers the design cites: for the recorded answers each pair's eligibility is the
  same with and without the second order after a forward answer other than `same`, no
  pair labelled `different` reaches either bar, 145 pairs can merge with the guards
  applied where 112 could, and the forward-order `different` precision.
  [`benchmarks/d166.md`](../../benchmarks/d166.md) gains a short section with those
  numbers. Fitting the two bars and the forward-order `different_threshold` belongs to
  the next paid calibration run (the follow-up below).
- **LoCoMo.** `benchmarks/locomo/protocol.py` pins the new threshold in the identity
  environment and settings; the identity report's refusal query binds it; the shard
  runner's frozen-environment check (`sharding/run_shard.sh`) and the store backup's
  identity variable list (`sharding/store_backup.py`) name the variable, and so does
  the list of pinned identity settings in `benchmarks/locomo/README.md`
  ([LoCoMo design §5.1 and §8.2](../designs/locomo_benchmark_design.md#51-identity-settlement-d166)).
  A Full-v49 run recorded with the earlier identity pins is refused when a command
  continues it, and one that settled under the earlier generation is refused when
  loaded at all; the runner is not changed for it.
- **Tests.** The design §15 items D172 changed: the unit items for the bar, the pair
  kind (empty names included), the order rule and the offline fixture check;
  PostgreSQL items 4, 5, 7, 8, 9, 12 and 18. The benchmark tests for the protocol's
  identity environment, the shard environment check, the backup's variable list, the
  replay's settings, and the refusal of a Full-v49 run with the earlier pins, for
  continuing it and for loading its settlement.
- **Docs (D66).** The configuration reference (the new setting, `ask_both_orders`,
  `hub_document_cap`, `name_candidates`); the entities concept page; the operating
  guide (what the generation contains, and what a reported guard refusal means for a
  same-name pair); the upgrade notes (the reseed applies stored verdicts of nominated
  pairs without a call, and asks pairs that were never compared); the changelog; and
  the generated agent-readable docs (`scripts/generate_docs_llms.py`).

It changes no CLAUDE.md Rule 4 reuse key: the verdict key, state fingerprint, question
version and pinned release are unchanged, and nothing is re-extracted or re-embedded
beyond the survivor refresh every merge already causes.

**After it:** the next evaluation run reports the nomination-yield counts of design
§11 from the verdict table after settling; they need no change to the engine. A cut to
nomination, or to the hub guard for other-name pairs, waits for them.

## Follow-up after the flip: identity question rework and recalibration

**Delivery state:** not started. It is planned for the release after the flip and is
not part of slice 6.

- Rework Jev's identity question, under a new question version, so its `same`
  probabilities spread better. On the 2026-12-03 record, `p_same` reaches 0.90 on
  only 51 of the 237 true `same` pairs the passing cutoff 0.34 merges, so a high
  `merge_threshold` misses most duplicates.
- The harness then follows D172 (design §11 items 1 and 3 to 6): it selects
  `same_name_merge_threshold` on same-name pairs and `merge_threshold` on other-name
  pairs, fits `different_threshold` on the forward order, leaves same-name hub-only
  pairs out of the guarded stratum and reports them as their own group, with real
  pairs from a store among them, so that the hub guard's exemption rests on a record.
  Both the fitter (`benchmarks/d166_calibration/analyze.py`) and the extraction
  (`extract.py`) change: the extraction classifies a pair's guards from document and
  member counts alone today, and needs the same-name predicate to build these groups.
- Recalibrate the new question with harder negatives that resemble real-world data,
  entities that sound alike but are different, added to the fixture. The paid run
  needs explicit authorization of call budget and spend. The owner then chooses the
  defaults from the new record (design §11 item 5).

## Public documentation

Per D66 the docs ship in the same pull request as the behaviour: slice 1 documents the
identity settings, `remember ops converge-identities` and `inspect`, the cost model and
what auto-merge means; slice 2 the outcome log, guarded merges, the dry run, explicit
decisions (spine), the setup re-seed, the removed proposals and the settle report's
`remaining` and `stopped_because`; slice 4 the HTTP, CLI and MCP reference pages; slice
6 the flip's defaults and auto-merge on; slice 8 the same-name merge bar, the hub
guard's scope, the order rule and the order of spelling candidates. Slice 2's release notes and configuration
docs also declare the build refusal without a routable Jev. Each keeps
`/docs/project/not-built-yet` truthful.
