# Periodic identity convergence — delivery order (D166)

Build order for the [periodic identity convergence design](../designs/periodic_identity_convergence_design.md)
([analysis](../analysis/periodic_identity_convergence_analysis.md),
[D166](../../decisions.md#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log)).
Each slice is one independently mergeable pull request that removes what it replaces in
the same change, ships the design §15 tests it can satisfy, updates the public docs for
what it ships (D66), passes `uv run ruff format --check src/ benchmarks/ && uv run ruff
check src/ benchmarks/ && uv run pyright src/ benchmarks/`, and is reviewed before merge.
Every slice states in its PR that it changes no CLAUDE.md Rule 4 reuse key.

## 1. Replace inline convergence with the trigger and the job

One pull request, because the job and HAC must not run side by side (HAC's proposal
supersession would fight the job's pair proposals).

- Migration (D160 expand-only, D161 lock timeouts): `identity_check_requests` and its
  sequence, `identity_pair_verdicts`, `identity_convergence_generations`; enum values
  `pair_different`, `converge_identities`, `identity_convergence` added in an
  autocommit block like `p9_52_0073`.
- `EntityProfileRefresher`'s commit paths (`_commit_batch_if_current`, `_commit_if_current`) record written active entities
  (design §3.2) and enqueues the next cadence slot (§4.1) in the same transaction.
- `spine/identity_convergence.py`: run loop (§4.2), nomination (§5), verdict lookup and
  upsert (§6), state rendering and question (§7), outcome application including merges,
  guards, proposals and cannot-links (§8), `IdentityConvergenceSettings` (§10).
- `ConvergeIdentitiesHandler` in the `llm` worker class; self-host wiring of the System
  One client for identity regardless of the fact engine (D126 routing checks).
- `remember ops converge-identities [--until-settled]`, the `remember ops inspect`
  fields, and readiness bindings for the identity settings (§10).
- Compose every stage, review queue, archive, forget and backfill with the base
  `EntityProfileRefresher`; delete `ConvergingProfileRefresher`, `recluster_entities`,
  HAC, split, `ClusterConfig`, `NeighborhoodReport`, `RECLUSTER_TXN_*` and the cluster
  locks; move `apply_merge`, unmerge and the gather SQL into the identity module.
- `auto_merge_enabled` defaults to `false`, so this slice changes no stored identity.
- Tests: design §15 unit items, PostgreSQL items 1–10 and 13 with a recording System One
  fake, and the measured-shape load test; `test_reuse_lifecycle.py` and
  `test_d140_text_origin_pg.py` stay green unchanged.

## 2. Human cannot-links, generation seeding and member-local profile retirement

- `decide_merge(not_merge)` and unmerge write `human` cannot-links (§8.4).
- Setup generation seeding and HAC-proposal retirement (§9).
- Retire merged rows' member-local profiles: the refresher keeps profiles on active
  roots and clears merged rows without provider calls (§13).
- Tests: design §15 PostgreSQL items 11, 12 and 14.

## 3. Calibration fixture

- Build the labelled pair fixture (§11): nominator output on the ten retained LoCoMo
  Full-v45 stores plus synthetic hard negatives and positives; human labels; a harness
  that runs the exact question over the fixture in both orders and computes the Wilson
  bounds.

## 4. Calibration and replay qualification

- Run the calibration (paid; needs explicit authorization of call budget and spend),
  choose thresholds, record `benchmarks/d166.md` with the served model and question
  version, and set the setting defaults to the measured values.
- Replay qualification on private clones of the retained stores with auto-merge on
  (§15): zero labelled-`different` merges is a hard gate. Re-evaluate the hosted
  project's 15 labelled proposals privately; report aggregates only.

## 5. LoCoMo protocol and conv-42

- New protocol identity after `full-v46` with the §5.1 settlement step of the
  [LoCoMo design](../designs/locomo_benchmark_design.md#51-identity-settlement-d166),
  identity bindings pinned, auto-merge on.
- Run conv-42 end to end (paid; explicit authorization), report judge accuracy against
  the `full-v46` conv-42 result and the settlement report.

## Public documentation

Per D66 the docs ship in the same pull request as the behaviour: slice 1 documents the
identity settings, `remember ops converge-identities` and `inspect`, the cost model and
what auto-merge means, and updates `/docs/project/not-built-yet` (for example, no agent
surface decides merge proposals); slice 2 documents the human cannot-links and the
setup re-seed; slice 4 records the calibrated defaults.
