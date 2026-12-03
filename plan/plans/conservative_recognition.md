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
exactly D99's measured failure, so the order is fixed against D166's slices
([D166 delivery order](periodic_identity_convergence.md)):

1. **D166 slice 1** (merged): the needs-check set, the `converge_identities`
   job, the pair decision log, `remember ops converge-identities` and
   `jev_unavailable`.
2. **D166 slice 2**: autonomous identity. Guard-refused pairs are decided at
   `guarded_merge_accept` and recorded in the pair decision log (`guard_refused`,
   `guard_merged`); there is no review queue; the stored value `human` means an
   explicit decision recorded by a principal (with `principal_id`); explicit
   pair decisions (`decide_pair`); the pinned Jev release
   (`REMEMBERSTACK_IDENTITY_JEV_RELEASE`, default `jev-1.14`) with
   `TypeSafeSystemOneClient.wire_model_id`; and the build-time refusal without a
   routable System One. D167 uses all of these and duplicates none.
3. **D166 slices 3–5**: merge fact consolidation, the agent surface, and the
   labelled fixture and Wilson harness (reused by WP-R.1).
4. **D166 slice 6**: the default flip to auto-merge, together with D166's own
   LoCoMo protocol identity (settle step, identity bindings, auto-merge on).
   That identity is never scored; D166's replay qualification is its gate.
   **The D167 recognition cut (WP-R.2/R.3) lands only after slices 5 and 6**,
   because without automatic merges and consolidation recognition would only
   fragment, and its threshold comes from the slice-5 harness.
5. **D167 WP-R.5**: one more protocol bump, which adds D167's recognition
   bindings to D166's identity.
6. **The single paid `conv-42` run** (D167 WP-R.6, which is D166 slice 7) runs
   on that final D167 identity and is compared with 182/191.

WP-R.1 and the code of WP-R.2/R.3 may be developed in parallel with D166
slices 2–6; they merge after slices 5 and 6.

## Cutover posture

One hard cut, as for D100 and D102: no dual writer, no policy switch, no
generative T4 fallback. Existing decisions are never rewritten or replayed.
In-flight normalize work keeps its normalizer generation (unchanged); work
that runs after the deploy simply uses the new resolver generation.

## Work packages

| WP | Goal | Reads | Depends | Deliverable | Acceptance |
|---|---|---|---|---|---|
| WP-R.1 | **Golden set and T4 calibration.** Add the D167 golden rows (names-only cross-document pairs, same person with topic-diverse facts, numbered items such as "decision 12"/"decision 13", generic term vs specific token, father/son, same-name colleagues) and at least 50 multi-candidate snapshots, in the labelled-fixture format of D166 slice 5; confirm both routes accept the pinned release through D166 slice 2's mapping (`jev-1.14.0` direct, `typesafe/jev-1.14` OpenRouter); make `judge_pair` follow production `_decide` (remove the `t3_reject` shortcut); score Jev T4 as probabilities; replace the recognition `RECALL_FLOOR` gate with a reported recognition recall; record a calibration run, using D166 slice 5's Wilson-bound harness, choosing the smallest `t4_match_accept` whose Wilson 95% lower bound on match precision is ≥ 0.97 with zero hard-canary false matches (≥ 300 labelled cases, ≥ 150 `same`, ≥ 100 hard `different`, ≥ 50 multi-candidate snapshots; a Wilson bound of 0.97 needs at least 125 correct committed matches with no false one, design §3.4) | identity design §3.2, §3.4, §8; D22; D166 design §11 | D166 slices 2 and 5 | `eval/resolution.py`, `spine/resolver.py` `judge_pair`, fixtures; calibration record under `plan/analysis/` | a qualifying threshold exists (otherwise D167 does not ship); recorded precision/recall curve; served Jev model recorded |
| WP-R.2 | **Resolver cut.** Replace the generative T4 with one Jev `Choice` through `SystemOnePort` (selectable evidence-bearing candidates, `NEW`, `UNSURE`) with §3.2 validation; compare and store `probabilities[choice]`; add `t4_match_accept` to `ResolutionThresholds` and the shared route-independent release pin to `tier_config`, mapped to the wire ID by D166 slice 2's adapter mapping; names-only mint; commit every provider-free decision in the first lemma-locked transaction; in `workers/e3.py` pass each reference's recognition coordinate (normalizer generation, output coordinate, `normalization_outputs.created_at`, and whether this attempt published the normalization) into `resolve`; deterministic UUIDv5 `mention_id` and a `decided_at`-bounded committed-decision lookup, repeated under the lemma lock in the post-T3/T4 transaction, only when a coordinate is supplied, `uuid4` otherwise (§3.3.4); classify Jev failures in D166's order (`ProviderAccountingError` non-retryable; `ProviderInvalidResponseError` retryable; otherwise `jev_unavailable`: an outage raises a typed `ProviderCallError` subclass that keeps usage and status and that `_dependency_unavailable` recognizes, and a 400/413/422 refusal raises a typed non-retryable `ProviderCallError` subclass with D158 code `recognition_jev_refused`); stop writing recognition exclusions; record `recognition_basis`, distribution, threshold and served model; remove `_T4_PROMPT`, `T4Selection` and the T4 small-model seat; bump `RESOLVER_VERSION`; in `profiles/selfhost.py` reuse D166's primary-client construction for the resolver (never the `openai_decisions` backup wrapper) and **refuse the profile at build** when the System One route is missing or unsafe, whichever fact engine is selected; emit `entity_resolution` (release), `resolver_version`, `t4_match_accept` and `systemone_route` readiness bindings with either fact engine; meter on `T4_small` with `:jev` | identity design §3.1–3.3.4, §9, §11; Jev design amendment; D151 | WP-R.1, D166 slices 5 and 6 | `spine/resolver.py`, `model/resolution.py`, `profiles/selfhost.py`, `workers/base.py`, `workers/e3.py` and the normalization catalog, resolver/profile/worker tests | §11 bullets for T4, names-only, validation, provider-free single transaction, retry idempotency, failure classification (accounting, invalid answer, outage, refusal to the DLQ; no failure mints), route-independent pin, profile refusal, readiness bindings, no exclusions; D151 contention tests unchanged |
| WP-R.3 | **`document-t0-v2` bindings.** Migration: add `document_entity_bindings.recorded_contract` (default `document-t0-v1`), replace `maintain_document_entity_binding()` with the §3.1.2 derivation (accepting v1 decisions from the previous release during a rolling upgrade, v2 decisions and explicit decisions; contract only rises v1 < v2 < explicit; a v1 anchor is written only onto a v1 row; v1 anchor cleared on rise; explicit keeps a v2 anchor), and add the partial index `ix_resdec_explicit` (`WHERE decided_by = 'human'`, the explicit decisions) per partition concurrently. Apply the same derivation in `spine/document_bindings.py` (`_binding_rows`, `_document_coordinate`, `live_binding_rows`) and in `spine/lifecycle.py` (`rebuild_live_document_bindings` selects v1, v2 and explicit live decisions and writes `recorded_contract`). Replay and conflict read only v2/explicit rows. Setup: v1 deployments keep `document-t0-v1` during the explicit pass, which applies the shared derivation upsert to every explicit decision found through `ix_resdec_explicit` (pre-D102 ones by alias expansion) and verifies with an explicit-scoped verifier paging the same index (row is `explicit`, no v1 anchor), then sets v2; only NULL runs the full rebuild and `_verify_complete`. Bootstrap new deployments at v2; readiness reports v2 | identity design §3.1.2, §11; schema design bindings | WP-R.2 (same PR); D166 slice 2 (`explicit` actor) | migration, `spine/document_bindings.py`, `spine/lifecycle.py`, `spine/resolver.py`, `spine/deployment_bootstrap.py`, `spine/readiness.py`, setup and lifecycle tests | first-session repeated new name yields one entity; v1 anchors never replay; trigger, live rebuild and setup rebuild agree row for row; unarchive keeps v1/v2/explicit rows; the explicit pass, its verifier and the full rebuild skip deleted and archived documents; the explicit pass and its verifier are O(explicit decisions) and resume after a crash without a full rebuild; a v1 write during a rolling upgrade never overwrites a v2 or explicit anchor; D166's hub-guard document count is unchanged by the new column; existing lineage pays one recognition per name in changed content, then replays; conflict and forget tests green |
| WP-R.4 | **Reuse proof.** Keep `test_reuse_lifecycle.py` and `test_d140_text_origin_pg.py` green and extend the two-version lineage test to count recognition provider calls: unchanged claims make no Selection, Claimify, embedding, normalization or recognition call | CLAUDE.md Rule 4 | WP-R.2, WP-R.3 | `src/tests/workers/test_reuse_lifecycle.py` | counts match; no normalizer generation change |
| WP-R.5 | **Benchmark protocol: D167's final identity.** One more protocol bump after D166's slice-6 identity, adding D167's recognition bindings (`document_binding_generation=document-t0-v2`, `resolver_version`, `t4_match_accept`, `entity_resolution`) to D166's pins (D163 surface manifest, the §5.1 settle step with the job and auto-merge on, the identity bindings, `--max-wait-s`); answering waits for `settled = true`, zero parked requests and `stopped_because = null`; support the qualification's published-run answer settings (`openai/gpt-6-luna-pro` high, `k=50`, `candidate_k=200`) through the §8.1 comparison controls; extend run reports with pre/post-settle entity counts, merges, current guard refusals (D166 §8.3's query) and `guard_merged` pairs, `recognition_basis` distribution, Jev T4 and identity calls, latency, rate-limit backoff and spend by tier | LoCoMo design §5, §5.1, §8.1, §8.2, §10 | WP-R.3, D166 slice 6 | `benchmarks/locomo/protocol.py`, `runner.py`, README, protocol tests | prepare refuses a v1 deployment or a different resolver identity; fingerprints include identity and recognition bindings, the settle step and `--max-wait-s` |
| WP-R.6 | **`conv-42` qualification run** on D167's final identity, the single paid run for D166 and D167 (D166 slice 7) (paid; needs explicit authorization of revision, call budget and spend ceiling); per-question diff under both judges against the published `conv-42` subset (182/199 native, 191/199 Mem0-style); retain artifacts and backups | LoCoMo design §8.2; analysis §9 | WP-R.5 | analysis record under `plan/analysis/` | pass criteria of LoCoMo §8.2; a failure is a defect fixed forward by a reviewed change and a fresh run, never by switching recognition back |
| WP-R.7 | **Docs (D66).** Same PR as WP-R.2/R.3: update shipped docs that describe identity resolution, readiness's `document_binding_generation` and recognition bindings, provider requirements (System One now required for ingestion; a missing or unsafe route refuses the profile) and `/docs/project/not-built-yet` | D66; website README | with WP-R.2/R.3 | `website/src/app/docs/**` | docs describe only shipped behavior |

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
- Post-merge fact consolidation, the explicit pair-decision API, guard
  handling and the Jev release mapping: D166 owns them.
- Hosted holds or kill switches.
- A recognition policy switch or a generative T4 fallback.
- Bumping `E3_NORMALIZER_VERSION`.
