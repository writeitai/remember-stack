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
exactly D99's measured failure, so the order is fixed:

1. D166's periodic convergence job (needs-identity-check set, Jev pair
   decisions, anti-chaining, reversible auto-merge) is merged and running in
   the stock self-host profile.
2. D166's LoCoMo settle step and its protocol identity exist.
3. Only then may the D167 resolver cut (WP-R.2/R.3) merge to `main`.

WP-R.1 and the code of WP-R.2/R.3 may be developed in parallel with D166; they
ship after it.

## Cutover posture

One hard cut, as for D100 and D102: no dual writer, no policy switch, no
generative T4 fallback. Existing decisions are never rewritten or replayed.
In-flight normalize work keeps its normalizer generation (unchanged); work
that runs after the deploy simply uses the new resolver generation.

## Work packages

| WP | Goal | Reads | Depends | Deliverable | Acceptance |
|---|---|---|---|---|---|
| WP-R.1 | **Golden set and T4 calibration.** Add the D167 golden rows (names-only cross-document pairs, same person with topic-diverse facts, numbered items such as "decision 12"/"decision 13", generic term vs specific token, father/son, same-name colleagues) and at least 50 multi-candidate snapshots; confirm both routes accept the pinned release (`jev-1.14.0` direct, `typesafe/jev-1.14` OpenRouter); make `judge_pair` follow production `_decide` (remove the `t3_reject` shortcut); score Jev T4 as probabilities; replace the recognition `RECALL_FLOOR` gate with a reported recognition recall; record a calibration run choosing the smallest `t4_match_accept` whose Wilson 95% lower bound on match precision is ≥ 0.97 with zero hard-canary false matches (≥ 200 pairs, ≥ 60 same, ≥ 100 hard different) | identity design §3.2, §3.4, §8; D22 | — | `eval/resolution.py`, `spine/resolver.py` `judge_pair`, fixtures; calibration record under `plan/analysis/` | a qualifying threshold exists (otherwise D167 does not ship); recorded precision/recall curve; served Jev model recorded |
| WP-R.2 | **Resolver cut.** Replace the generative T4 with one Jev `Choice` through `SystemOnePort` (selectable evidence-bearing candidates, `NEW`, `UNSURE`) with §3.2 validation; compare and store `probabilities[choice]`; add `t4_match_accept` to `ResolutionThresholds` and route-independent `t4_release` to `tier_config`; map the release to the route wire ID in `TypeSafeSystemOneClient`; names-only mint; commit every provider-free decision in the first lemma-locked transaction; in `workers/e3.py` pass each reference's recognition coordinate (normalizer generation, output coordinate, `normalization_outputs.created_at`, and whether this attempt published the normalization) into `resolve`; deterministic UUIDv5 `mention_id` and a `decided_at`-bounded committed-decision lookup, repeated under the lemma lock in the post-T3/T4 transaction, only when a coordinate is supplied, `uuid4` otherwise (§3.3.4); stop writing recognition exclusions; record `recognition_basis`, distribution, threshold and served model; remove `_T4_PROMPT`, `T4Selection` and the T4 small-model seat; bump `RESOLVER_VERSION`; always validate System One routing in `profiles/selfhost.py` and compose the resolver with the primary `TypeSafeSystemOneClient` only (never the `openai_decisions` backup wrapper); emit `entity_resolution` (release), `resolver_version`, `t4_match_accept` and `systemone_route` readiness bindings with either fact engine; make the adapter attach `status_code` to every HTTP ≥ 400 error; meter on `T4_small` with `:jev` | identity design §3.1–3.3.4, §9, §11; Jev design amendment; D151 | WP-R.1 | `spine/resolver.py`, `model/resolution.py`, `adapters/typesafe.py`, `profiles/selfhost.py`, `workers/e3.py` and the normalization catalog, resolver/adapter/profile/worker tests | §11 bullets for T4, names-only, validation, provider-free single transaction, retry idempotency, outage classification (408/429/5xx/520–524/529 and connection failures take dependency backoff and create no entity), route-independent pin, readiness bindings, no exclusions; D151 contention tests unchanged |
| WP-R.3 | **`document-t0-v2` bindings.** Migration: add `document_entity_bindings.recorded_contract` (default `document-t0-v1`), replace `maintain_document_entity_binding()` with the §3.1.2 derivation (accepting v1 decisions from the previous release during a rolling upgrade, v2 decisions and explicit decisions; contract only rises; a v1 anchor is written only onto a v1 row; v1 anchor cleared on rise; explicit keeps a v2 anchor), and add the partial index `ix_resdec_explicit` (`WHERE decided_by = 'human'`, the explicit decisions) per partition concurrently. Apply the same derivation in `spine/document_bindings.py` (`_binding_rows`, `_document_coordinate`, `live_binding_rows`) and in `spine/lifecycle.py` (`rebuild_live_document_bindings` selects v1, v2 and explicit live decisions and writes `recorded_contract`). Replay and conflict read only v2/explicit rows. Setup: v1 deployments keep `document-t0-v1` during the explicit pass, which applies the shared derivation upsert to every explicit decision found through `ix_resdec_explicit` (pre-D102 explicit decisions by alias expansion) and verifies with an explicit-scoped verifier paging the same index (row is `explicit`, no v1 anchor), then sets v2; only NULL runs the full rebuild and `_verify_complete`. Bootstrap new deployments at v2; readiness reports v2 | identity design §3.1.2, §11; schema design bindings | WP-R.2 (same PR) | migration, `spine/document_bindings.py`, `spine/lifecycle.py`, `spine/resolver.py`, `spine/deployment_bootstrap.py`, `spine/readiness.py`, setup and lifecycle tests | first-session repeated new name yields one entity; v1 anchors never replay; trigger, live rebuild and setup rebuild agree row for row; unarchive keeps v1/v2/explicit rows; the explicit pass, its verifier and the full rebuild skip deleted and archived documents; the explicit pass and its verifier are O(explicit decisions) and resume after a crash without a full rebuild; a v1 write during a rolling upgrade never overwrites a v2 or explicit anchor; existing lineage pays one recognition per name in changed content, then replays; conflict and forget tests green |
| WP-R.4 | **Reuse proof.** Keep `test_reuse_lifecycle.py` and `test_d140_text_origin_pg.py` green and extend the two-version lineage test to count recognition provider calls: unchanged claims make no Selection, Claimify, embedding, normalization or recognition call | CLAUDE.md Rule 4 | WP-R.2, WP-R.3 | `src/tests/workers/test_reuse_lifecycle.py` | counts match; no normalizer generation change |
| WP-R.5 | **Benchmark protocol.** Together with D166's protocol work, define the protocol identity that pins the D163 surface manifest, D166's settle step with job and auto-merge on, and recognition through readiness (`document_binding_generation=document-t0-v2`, `resolver_version`, `t4_match_accept`, `entity_resolution`); support the qualification's published-run answer settings (`openai/gpt-6-luna-pro` high, `k=50`, `candidate_k=200`) through the §8.1 comparison controls; extend run reports with pre/post-settle entity counts, merges, guard refusals, `recognition_basis` distribution, Jev T4 calls/latency and spend by tier | LoCoMo design §5, §8.1, §8.2, §10 | WP-R.3, D166 protocol | `benchmarks/locomo/protocol.py`, `runner.py`, README, protocol tests | prepare refuses a v1 deployment or a different resolver identity; fingerprints include the recognition bindings and settle step |
| WP-R.6 | **`conv-42` qualification run** (paid; needs explicit authorization of revision, call budget and spend ceiling) on the unmerged D166+D167 revision; per-question diff under both judges against the published `conv-42` subset (182/199 native, 191/199 Mem0-style); retain artifacts and backups | LoCoMo design §8.2; analysis §9 | WP-R.5 | analysis record under `plan/analysis/` | pass criteria of LoCoMo §8.2; a failure blocks merging WP-R.2/R.3 |
| WP-R.7 | **Docs (D66).** Same PR as WP-R.2/R.3: update shipped docs that describe identity resolution, readiness's `document_binding_generation`, provider requirements (System One now required for ingestion) and `/docs/project/not-built-yet` | D66; website README | with WP-R.2/R.3 | `website/src/app/docs/**` | docs describe only shipped behavior |

WP-R.2 and WP-R.3 ship in one pull request: the resolver's anchor writes and
the binding contract must change together, or a deployment would record
anchors under one contract and replay under another.

## Exit

The calibration record exists; §11 tests are green; the reuse proof shows no
extra paid work for unchanged claims; the `conv-42` qualification passes; the
implementation pull request merges only after D166's job and settle step.

## Non-goals

- Re-recognizing existing mentions or splitting entities that D100 over-merged.
  The repair for an existing deployment is fresh re-ingestion into a new
  deployment on D167 code, which re-pays extraction and is gated by the owner.
- Post-merge fact consolidation: D166 owns it.
- A recognition policy switch or a generative T4 fallback.
- Bumping `E3_NORMALIZER_VERSION`.
