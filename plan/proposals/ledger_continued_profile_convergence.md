# Ledger continuation of converging profile refresh

**Status:** historical — withdrawn by [D166](../../decisions.md#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log) (2026-11-30). Originally an unchosen proposal (2026-11-28).

> D166 removes neighborhood convergence from worker tasks: stages only refresh
> profiles, and changed entities are checked by a periodic job in bounded runs
> ([design](../designs/periodic_identity_convergence_design.md)). The single-task
> convergence ceiling this proposal guarded against no longer exists, so its
> adoption trigger cannot fire. The text below is kept as history.
**Related binding design:** [Batched converging profile refresh (D164)](../designs/bounded_profile_convergence_design.md) · [Analysis](../analysis/bounded_profile_convergence_analysis.md) · [D164](../../decisions.md#d164-batch-converging-profile-refresh-and-index-neighborhood-gather).

## Problem and proposed alternative

Under D164, `ConvergingProfileRefresher` executes inside the calling worker task (`adjudicate_supersession`, `label_relation`, `reconcile`, `adjudicate_observations`, `forget`), keeping single-task wall time linear in touched lemmas $L$ and changed entities $E$. On the measured production shape (1,364 active / 1,133 profiled entities, 3,862 touched lemmas), D164 reduces a ~3,766 s WAN run to ~17–20 s (~90–105× below the 1,800 s hosted Cloud Tasks / Cloud Run ceiling), giving a modelled single-task ceiling of ~375,000–420,000 touched lemmas (0% changed) or ~120,000 touched lemmas (100% changed).

If future workloads routinely exceed that single-task bound, the unchosen alternative is to split large refresh and recluster passes across chained work-ledger tasks using the existing `PipelineStage.REFRESH_PROFILE` stage:

- Freeze the initial sorted target entity IDs (and touched lemmas) into durable slice state on `processing_state` or a narrow ledger artifact so every continuation slice carries an $O(1)$ cursor payload rather than duplicating large entity-ID arrays.
- Execute a bounded slice budget (for example, up to $N$ embed batches or $M$ recluster transactions per task) and enqueue the next continuation row before returning.
- Preserve identical self-host and hosted execution (D60/D61) with no hosted-only async bypass.

## Contract changes requiring a future decision

Adopting ledger continuation is a pipeline-contract change, not an internal optimization, and requires a binding design covering:

1. **Idempotency and payload bounds:** deterministic continuation keys on `processing_state` (D12/D67) with $O(1)$ payload size per slice.
2. **Readiness and caller semantics:** `pipeline_readiness` reporting while continuation slices remain pending, and whether synchronous callers (`DocumentArchiver`, `ReviewQueue`, `EntityClusterer.unmerge`, `EntityProfileRefresher.backfill`) remain inline or opt in.
3. **Archive and forget participation (D159):** automatic scrubbing/cancellation of pending continuation rows and frozen target references when a document is archived or forgotten.
4. **Mixed-version rollout (D160):** draining or compatibility handling for new stage payloads across rolling deploys and rollbacks.
5. **Fail-closed semantics:** ensuring all stale targets remain fail-closed cleared before continuation hands off across task boundaries, including when a calling worker swallows `ProfileRefreshContendedError`.

## Adoption trigger

Consider a binding decision for ledger continuation only when real hosted or benchmark workloads demonstrate converging refresh approaching the 1,800 s task ceiling under D164 — specifically any of:

- Sustained single-task convergence wall time exceeding **300 s** on production or benchmark corpora;
- Single documents routinely touching more than **~50,000 distinct alias lemmas** in one task; or
- Recurring `auto_merge_enabled=True` merge-storm retries approaching the 1,800 s cap.

Until an observed workload crosses one of those triggers, single-task linear convergence under D164 remains the complete, binding design.
