# Sequencing — conservative recognition (D167)

**Status:** sequencing only (not design). Binding how:
[entity identity §3](../designs/entity_identity_and_retrieval_design.md#3-identity-cascade-amends-d17-t0-as-verdict),
[registries §3](../designs/registries_design.md#3-resolution-cascade--t0t4-block-loose--decide-tight-d17),
[Jev amendment](../designs/jev_adjudication_design.md) and
[LoCoMo §8.2](../designs/locomo_benchmark_design.md#82-d167-recognition-qualification).
**Why:** [conservative recognition analysis](../analysis/conservative_recognition_split_early_merge_late.md).
**Decision:** [D167](../../decisions.md#d167-conservative-recognition-split-early-merge-late).

If a work package seems to require deviating from the design, stop and amend
the design first.

## Dependency on D166

D167 makes recognition mint when unsure. Without a working merge side that is
exactly D99's measured failure, so D167 lands against these D166 capabilities
(slice numbers and their order are in the
[D166 delivery order](periodic_identity_convergence.md)):

1. **Already on `main`:** the needs-check set, the `converge_identities` job,
   the pair decision log, `remember ops converge-identities` and
   `jev_unavailable`.
2. **Autonomous identity:** guard-refused pairs decided at
   `guarded_merge_accept` and recorded in the pair decision log
   (`guard_refused`, `guard_merged`); no review queue; the stored value
   `human` meaning an explicit decision; explicit pair decisions
   (`decide_pair`, where `keep_apart` refuses on entities that are already
   merged); unmerge that replays its snapshot as explicit decisions and writes an
   explicit cannot-link; the pinned Jev release
   (`REMEMBERSTACK_IDENTITY_JEV_RELEASE`, default `jev-1.14`) with
   `TypeSafeSystemOneClient.wire_model_id`; and the build-time refusal without
   a routable System One. D167 uses all of these and duplicates none.
3. **The labelled fixture and Wilson harness** that WP-R.1 reuses.
4. **The default flip to auto-merge**, together with D166's own LoCoMo
   protocol identity (settle step, identity bindings, auto-merge on). That
   identity is never scored; D166's replay qualification is its gate.
   **The D167 recognition cut (WP-R.2/R.3) lands only after 3 and 4**, because
   without automatic merges recognition would only fragment, and its threshold
   comes from that harness.
5. **D167 WP-R.5:** one more protocol bump, which adds D167's recognition
   bindings to D166's identity.
6. **The single paid `conv-42` run** (D167 WP-R.6) runs on that final D167
   identity and is compared with 182/191.

WP-R.1 and the code of WP-R.2/R.3 may be developed in parallel; they merge
after 3 and 4.

## Cutover posture

One hard cut, as for D100 and D102: no dual writer, no policy switch, no
generative T4 fallback. Existing decisions are never rewritten or replayed.

The cutover is a **direct switch**, not a rolling upgrade (identity design
§3.1.2, "Cutover rule"; a deliberate exception to D160 for a pre-launch engine
with no production deployment): stop the previous release, apply the migration,
run setup (the explicit pass, then `document-t0-v2`), and start the D167
release. Nothing is drained or replayed first; work left unfinished can leave
a duplicate entity for identity convergence to merge.

Rolling back afterwards is not supported; defects are fixed forward.

## Work packages

| WP | Goal | Reads | Depends | Deliverable | Acceptance |
|---|---|---|---|---|---|
| WP-R.1 | **Golden set and T4 calibration.** Add the D167 golden rows (names-only cross-document pairs, same person with topic-diverse facts, numbered items such as "decision 12"/"decision 13", generic term vs specific token, father/son, same-name colleagues) and at least 50 multi-candidate snapshots, in the labelled-fixture format of D166 slice 5; confirm both routes accept the pinned release through D166 slice 2's mapping (`jev-1.14.0` direct, `typesafe/jev-1.14` OpenRouter); make `judge_pair` follow production `_decide` (remove the `t3_reject` shortcut); score Jev T4 as probabilities; replace the recognition `RECALL_FLOOR` gate with a reported recognition recall; record a calibration run, using D166 slice 5's Wilson-bound harness, choosing, from the cases that reach T4 only (the 150 `same`, 100 hard `different` and 50 multi-candidate quotas all count only T4-reaching cases; a multi-candidate choice is scored against the labelled candidate id), the smallest `t4_match_accept` whose Wilson 95% lower bound on the precision of committed T4 matches is ≥ 0.97 with zero hard-canary false matches, while the whole cascade keeps its pooled precision floor and zero canary false merges (≥ 300 labelled cases that reach T4, of which ≥ 150 `same`, ≥ 100 hard `different` and ≥ 50 multi-candidate snapshots; a bound of 0.97 needs at least 125 correct committed T4 matches with no false one, design §3.4) | identity design §3.2, §3.4, §8; D22; D166 design §11 | D166 slices 2 and 5 | `eval/resolution.py`, `spine/resolver.py` `judge_pair`, fixtures; calibration record under `plan/analysis/` | a qualifying threshold exists (otherwise D167 does not ship); recorded precision/recall curve; served Jev model recorded |
| WP-R.2 | **Resolver cut.** Replace the generative T4 with one Jev `Choice` through `SystemOnePort` (selectable evidence-bearing candidates, `NEW`, `UNSURE`) with §3.2 validation; compare and store `probabilities[choice]`; add `t4_match_accept` to `ResolutionThresholds` and the shared route-independent release pin to `tier_config`, mapped to the wire ID by D166 slice 2's adapter mapping; names-only mint; commit every provider-free decision in the first lemma-locked transaction; in `workers/e3.py` pass each reference's recognition coordinate (normalizer generation, output coordinate, `normalization_outputs.created_at`) into `resolve`; deterministic UUIDv5 `mention_id` and a `decided_at`-bounded committed-decision lookup, repeated under the lemma lock in the post-T3/T4 transaction, both at `READ COMMITTED` after the lemma lock is granted, only when a coordinate is supplied, `uuid4` otherwise (§3.3.4); classify Jev failures in D166's order (`ProviderAccountingError` non-retryable; `ProviderInvalidResponseError` retryable; otherwise `jev_model_unknown`, then `jev_unavailable`: an unknown model or any other outage raises a typed `ProviderCallError` subclass that keeps usage and status and that `_dependency_unavailable` recognizes, and any other 400/413/422 refusal raises a typed non-retryable `ProviderCallError` subclass with D158 code `recognition_jev_refused`); stop writing recognition exclusions; record `recognition_basis`, distribution, threshold and served model; remove `_T4_PROMPT`, `T4Selection` and the T4 small-model seat; bump `RESOLVER_VERSION`; in `profiles/selfhost.py` reuse D166's primary-client construction for the resolver (never the `openai_decisions` backup wrapper) and **refuse the profile at build** when the System One route is missing or unsafe, whichever fact engine is selected; emit `entity_resolution` (release), `resolver_version`, `t4_match_accept` and `systemone_route` readiness bindings with either fact engine; meter on `T4_small` with `:jev` | identity design §3.1–3.3.4, §9, §11; Jev design amendment; D151 | WP-R.1, D166 slices 5 and 6 | `spine/resolver.py`, `model/resolution.py`, `profiles/selfhost.py`, `workers/base.py`, `workers/e3.py` and the normalization catalog, resolver/profile/worker tests | §11 bullets for T4, names-only, validation, provider-free single transaction, retry idempotency, failure classification (accounting, invalid answer, unknown model and other outages backed off, refusal to the DLQ; no failure mints), route-independent pin, profile refusal, readiness bindings, no exclusions; D151 contention tests unchanged |
| WP-R.3 | **`document-t0-v2` bindings.** Migration: add `document_entity_bindings.recorded_contract` (default `document-t0-v1`), replace `maintain_document_entity_binding()` with the §3.1.2 derivation (deriving rows from v2 decisions, explicit decisions and, in rebuilds, historical v1 decisions; contract only rises v1 < v2 < explicit; a v1 anchor is written only onto a v1 row; v1 anchor cleared on rise; explicit keeps a v2 anchor), and add the partial index `ix_resdec_explicit` (`WHERE decided_by = 'human'`, the explicit decisions) per partition concurrently. Apply the same derivation in `spine/document_bindings.py` (`_binding_rows`, `_document_coordinate`, `live_binding_rows`) and in `spine/lifecycle.py` (`rebuild_live_document_bindings` selects v1, v2 and explicit live decisions, coordinate-less ones included with setup's alias expansion, and writes `recorded_contract`; version removal runs it inside its tombstone transaction, under the lineage lock it holds, instead of only clearing the prefix). Replay and conflict read only v2/explicit rows, and an anchor authorizes replay only while its source decision's claim is live-carried (`LIVE_CARRIAGE_SQL`, checked under the lineage row lock the resolver already holds). Replay also refuses when an effective explicit cannot-link separates the anchored entity's closure from the closure of another entity bound to the same document and lemma, whatever that row's contract (D166's cross-closure lookup, explicit arm). Setup: v1 deployments keep `document-t0-v1` during the explicit pass, which keeps only decisions satisfying the live-lineage rebuild's `LIVE_CARRIAGE_SQL`, writes each document's rows under its lineage lock after re-checking that predicate, applies the shared derivation upsert to each remaining explicit decision found through `ix_resdec_explicit` (pre-D102 ones by alias expansion) and verifies with an explicit-scoped verifier paging the same index (row is `explicit`, no v1 anchor), then sets v2; only NULL runs the full rebuild and `_verify_complete`. Bootstrap new deployments at v2; readiness reports v2 | identity design §3.1.2, §11; schema design bindings | WP-R.2 (same PR); D166 slice 2 (`explicit` actor) | migration, `spine/document_bindings.py`, `spine/lifecycle.py`, `spine/resolver.py`, `spine/deployment_bootstrap.py`, `spine/readiness.py`, setup and lifecycle tests | first-session repeated new name yields one entity; v1 anchors never replay; trigger, live rebuild and setup rebuild agree row for row on decisions with a coordinate, and the two rebuilds and the explicit pass expand coordinate-less explicit decisions identically; unarchive keeps v1/v2/explicit rows; the explicit pass, its verifier and the full repair use `LIVE_CARRIAGE_SQL` and write each document under its lineage lock (removed-version testimony and documents archived mid-pass get no rows); the full repair and the live-lineage rebuild replace each document's rows, with the same alias expansion of coordinate-less explicit decisions, so a stale v2 anchor is removed and a pre-D102 explicit conflict survives archive and unarchive; after an unmerge restores an entity whose row is still v1, replay to the survivor is refused while an explicit cannot-link separates their closures, also when one endpoint has since been absorbed, while a v1 row for another entity with no such link does not stop replay; an anchor whose claim a version removal withdrew after the decision committed never authorizes replay; removing an unrelated version keeps both conflict rows of a document whose surviving versions carry two same-name entities, with no window before the reconcile worker's rebuild; the explicit pass and its verifier are O(explicit decisions) and resume after a crash without a full rebuild; a historical v1 decision in a rebuild never overwrites a v2 or explicit anchor; D166's hub-guard document count is unchanged by the new column; existing lineage pays one recognition per name in changed content, then replays; conflict and forget tests green |
| WP-R.4 | **Reuse proof.** Keep `test_reuse_lifecycle.py` and `test_d140_text_origin_pg.py` green and extend the two-version lineage test to count recognition provider calls: unchanged claims make no Selection, Claimify, embedding, normalization or recognition call | CLAUDE.md Rule 4 | WP-R.2, WP-R.3 | `src/tests/workers/test_reuse_lifecycle.py` | counts match; no normalizer generation change |
| WP-R.5 | **Benchmark protocol: D167's final identity.** One more protocol bump after D166's slice-6 identity, adding D167's recognition bindings (`document_binding_generation=document-t0-v2`, `resolver_version`, `t4_match_accept`, `entity_resolution`) to D166's pins (D163 surface manifest, the §5.1 settle step with the job and auto-merge on, the identity bindings, `--max-wait-s`); answering waits for `settled = true`, zero parked requests and `stopped_because = null`; support the qualification's published-run answer settings (`openai/gpt-6-luna-pro` high, `k=50`, `candidate_k=200`) through the §8.1 comparison controls; extend run reports with pre/post-settle entity counts, merges, current guard refusals (D166 §8.3's query) and `guard_merged` pairs, `recognition_basis` distribution, Jev T4 and identity calls, latency, rate-limit backoff and spend by tier | LoCoMo design §5, §5.1, §8.1, §8.2, §10 | WP-R.3, D166 slice 6 | `benchmarks/locomo/protocol.py`, `runner.py`, README, protocol tests | prepare refuses a v1 deployment or a different resolver identity; fingerprints include identity and recognition bindings, the settle step and `--max-wait-s` |
| WP-R.6 | **`conv-42` qualification run** on D167's final identity, the single paid run for D166 and D167 (D166 slice 7) (paid; needs explicit authorization of revision, call budget and spend ceiling); per-question diff under both judges against the published `conv-42` subset (182/199 native, 191/199 Mem0-style); retain artifacts and backups | LoCoMo design §8.2; analysis §9 | WP-R.5, WP-R.8 | analysis record under `plan/analysis/` | runs on `resolver-2026.12b` (D171), after the D22 resolution suite is recorded under that version; pass criteria of LoCoMo §8.2, including criterion 5 on the pre-settle snapshot; a failure is a defect fixed forward by a reviewed change and a fresh run, never by switching recognition back |
| WP-R.7 | **Docs (D66).** Same PR as WP-R.2/R.3: update shipped docs that describe identity resolution, readiness's `document_binding_generation` and recognition bindings, provider requirements (System One now required for ingestion; a missing or unsafe route refuses the profile) and `/docs/project/not-built-yet` | D66; website README | with WP-R.2/R.3 | `website/src/app/docs/**` | docs describe only shipped behavior |
| WP-R.8 | **One entity per document and name (D171).** In `CascadeResolver.resolve`: in each lemma-locked transaction lock the lineage row requiring it live and not archived, then in a second statement require the mention's claim carried by a live version (the existing removed-lineage error otherwise), then require binding generation `document-t0-v2` (a typed retryable error otherwise), all before the committed-decision lookup; read the pair's entities without a row limit (live roots of counted rows with their most recent valid anchor, plus, when they give one, the root of a history row that an explicit cannot-link separates from another entity bound to the pair); replay a sole entity with or without a valid anchor; with several entities never mint: take the pair's entities as the candidates (the default, then those with profile evidence, cut at `blocking_limit` but never below two), ask T4 only when an entity other than the default has profile evidence, commit its confident match and otherwise the default (most recent valid anchor, else the lowest counted entity id, read in the committing transaction) as `document_default` with confidence 0.0; before committing any outcome reached outside the lock, re-read the pair and start a new attempt when its entity set changed. `RESOLVER_VERSION` becomes `resolver-2026.12b`, `commit_policy` `document-pair-v1`. In `LifecycleCatalog`: the statement that reopens cut-short work at unarchive also gives every unfinished normalize item of the document one more attempt, and cycle finalization ignores normalize rows of a removed version or of a removed or archived lineage. The LoCoMo Full-v49 pin and its tests follow, and the identity snapshot gains `document_names`. No migration, no new setting. Same PR: the shipped docs that describe same-document recognition | identity design §3.1.2, §3.3.2, §9, §11; archive and forget §2.1, §2.3; LoCoMo §8.2 | WP-R.2, WP-R.3 | `spine/resolver.py`, `spine/lifecycle.py`, `benchmarks/locomo/protocol.py`, `identity_report.py`, `model.py` and README, `website/src/app/docs/concepts/entities/page.mdx`, the upgrades page, resolver, lifecycle, protocol and runner tests | §11 bullets for concurrent first mentions (one entity for the pair, with the race forced), the read without a row limit, a sole row without a valid anchor, a merged entity's row, several entities never gaining another (also at `blocking_limit` 1), the history-row split asking the model and keeping its set across a promotion, a change of the pair during inference, a peer's first decision discarding a completed match, a claim that is no longer live testimony (version removal in both forced orders, archive and unarchive), a refused normalize item running again after unarchive, cycle finalization with an archived document, and an unready generation refusing in either transaction |

WP-R.2 and WP-R.3 ship in one pull request: the resolver's anchor writes and
the binding contract must change together, or a deployment would record
anchors under one contract and replay under another.

There is no hosted hold and no kill switch: the owner directed that D167 ship
in its final intended shape. Once merged and released it is the recognition
policy everywhere, and the shared qualification run measures that shipped
system.

## Exit

The calibration record exists; §11 tests are green; the reuse proof shows no
extra paid work for unchanged claims; the implementation pull request merges
after D166 slices 5 and 6; the single `conv-42` qualification on D167's final
protocol identity passes, after any fix-forward reruns.

## Non-goals

- Re-recognizing existing mentions or splitting entities that D100 over-merged.
  The repair for an existing deployment is fresh re-ingestion into a new
  deployment on D167 code, which re-pays extraction.
- The explicit pair-decision API, guard handling and the Jev release mapping:
  D166 owns them.
- Hosted holds or kill switches, compatibility releases, fencing of
  previous-release writers, and rollback to the pre-D167 release.
- A recognition policy switch or a generative T4 fallback.
- Bumping `E3_NORMALIZER_VERSION`.
- Migrating or repairing stores written by `resolver-2026.12a` (D171): their
  documents that hold several entities for a name gain no further one, and
  identity convergence merges what is there.
