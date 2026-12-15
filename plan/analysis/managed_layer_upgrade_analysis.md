# Analysis: Separately authorized managed layer upgrades (sources to full)

**Non-binding analysis · 2026-12-15** · Baseline: RememberStack `v0.24.3` (`d5d8d56c0`).

## 1. Problem

A managed RememberStack deployment can start with the claims and facts layers
switched off (`REMEMBERSTACK_SELFHOST_CLAIMS_LAYER=false`,
`REMEMBERSTACK_SELFHOST_FACTS_LAYER=false`), producing searchable sources
(`convert`, `structure`, `chunk`, `embed_chunk`, and the read-only corpus mount)
under a `-sources-v1` managed metering profile (D143 §4.5, D150, D170). When
chunk embedding completes for each version, D143 records open `claims` and
`facts` gaps in `processing_layer_gaps`, and the managed meter closes the
version's original measurement receipt, terminal outcome, and sealed
provider-cost attestation once the four source stages finish.

Later, the deployment's owner may want to upgrade the deployment one-way from
sources-only to full processing (`claims` and `facts`) — including historical
eligible versions already in the database — without re-uploading files or
repeating conversion, OCR, structure analysis, chunking, or chunk embedding.

Today the engine deliberately blocks this path in five places to protect
customers from unapproved spend:

1. **Layer admission guard (`spine/processing_layers.py`).**
   `_SELECT_LINEAGE_VERSIONS` and `_SELECT_VERSION_LINEAGE` derive a managed
   version's `admitted_layers` from its single `managed_ingest_measurements`
   row. Because that row carries `-sources-v1`, switching
   `deployment_processing_layers` to `(claims_enabled=true, facts_enabled=true)`
   leaves both gaps unentered (`test_claim_backfill_respects_the_original_sources_only_admission`).
2. **One measurement per version (`managed_ingest_measurements`).**
   Two unique constraints — `managed_ingest_measurements_one_per_version
   (version_id)` and `managed_ingest_measurements_opaque_lineage_id_key
   (opaque_lineage_id, opaque_source_version_id)` — forbid attaching a second
   cost scope to an already-measured version.
3. **Closed provider-cost custody (`spine/provider_cost.py`).**
   The original `-sources-v1` measurement already has
   `provider_cost_closed_at IS NOT NULL`, a terminal row in
   `managed_ingest_outcomes`, and a sealed `ProviderCostAttestation`. Even if a
   `claims` or `facts` job is queued manually, `dispatch_for_work` and
   `ManagedProviderDispatch._issue` refuse it before any model call because the
   profile excludes those stages and the cost scope is closed.
4. **Snapshot ordering race during staged funding (`spine/processing_layers.py`).**
   `_VersionState.settled(layer)` currently returns `True` whenever
   `layer not in self.admitted_layers`. If an older snapshot edition `v1` is
   selected for upgrade and waiting for its funding quote, and a newer edition
   `v2` arrives after full mode is enabled, `v1` appears settled to `v2`. `v2`
   would enter `claims` before `v1`, breaking oldest-first snapshot order and
   Rule 4 claim reuse (D56/D140).
5. **Single-row joins in facts custody and work recovery.**
   `spine/provider_cost.py`, `spine/fact_applications.py`,
   `spine/work_ledger.py`, `spine/readiness.py`, and
   `spine/pending_processing_quotes.py` join `managed_ingest_measurements` by
   `version_id` under the assumption that each version has at most one row.

## 2. Constraints

- **Library boundary (D60/D61).** The engine knows nothing about customer UIs,
  wallets, or commercial caps. It owns version eligibility, ordering, stage
  execution, exact provider-call custody, and content-free receipts over
  `MeterReceiptPort`. Unmetered self-hosted deployments keep D143's exact
  automatic backfill with no receipt machinery.
- **Immutability of closed receipts.** The original `-sources-v1` measurement,
  terminal outcome, provider-call slots, and sealed cost attestation must never
  be mutated, reopened, or deleted.
- **Fail closed by default.** Toggling `deployment_processing_layers` alone must
  continue to refuse historical `-sources-v1` versions until an explicit,
  separately authorized upgrade measurement is accepted by the control plane.
- **Zero repeated source work (Rule 4 / D56).** An upgrade must start at
  `extract_claims` using the stored chunks and chunk vectors. Its provider
  dispatch scope must structurally refuse `convert`, `structure`, `chunk`, and
  `embed_chunk`.
- **Exact D143 version semantics.** Snapshot lineages upgrade every eligible
  live version oldest first. Living lineages upgrade only their current live
  version; superseded edits are discharged and never upgraded. Archived,
  deleted, forgotten, failed, card-routed, or generation-incompatible versions
  are never silently upgraded or charged.
- **Migration compatibility (D160, no manual migrations).** Schema changes must
  be strictly additive and run automatically inside `setup` without requiring a
  drain-then-upgrade pause or manual `alembic` steps.
- **Proportional reads (Rule 5 / D180).** Eligibility inspection and admission
  lookups must use indexes and bounded batches; no unindexed deployment scans or
  offset pagination.

## 3. Alternatives considered

### Option A: Scoped upgrade row on `managed_ingest_measurements` (`measurement_scope = 'layer_upgrade'`) + explicit `rememberstack.layer_upgrade_measurement.v1` receipt

Add `measurement_scope` (`'ingest'` default, `'layer_upgrade'`),
`upgrade_version_id` (holds the version UUID for `'layer_upgrade'` rows while
`version_id` becomes nullable and `NULL` on upgrade rows),
`parent_measurement_id` (FK to `managed_ingest_measurements`), and
`upgrade_request_id` to `managed_ingest_measurements`. Keep
`managed_ingest_measurements_one_per_version UNIQUE (version_id)` intact so
previous-release workers running `INSERT ... ON CONFLICT (version_id) DO NOTHING`
and `version_id` joins stay D160-compatible during rolling deploys. Enforce
`UNIQUE (upgrade_version_id) WHERE upgrade_version_id IS NOT NULL`,
`UNIQUE (parent_measurement_id) WHERE parent_measurement_id IS NOT NULL`, and
`UNIQUE (opaque_lineage_id, opaque_source_version_id, measurement_scope)`. Emit a distinct content-free receipt
contract `rememberstack.layer_upgrade_measurement.v1` (`role="layer_upgrade"`)
that binds `parent_measurement_id`, `parent_measurement_digest`,
`parent_outcome_digest`, `upgrade_request_id`, `from_layers`, `target_layers`,
and the current runtime's profile pin (`d123-<digest>:<cost_class>-standard-v1`).
Reuse `ManagedDocumentVersionOutcomeV4` and `ProviderCostAttestation` unchanged,
keyed on the upgrade's own `measurement_id`.

**Why this wins:**

- Every downstream custody table in the engine (`managed_ingest_outcomes`,
  `managed_provider_calls`, `managed_provider_cost_conflicts`,
  `managed_provider_projection_sources`, `managed_provider_projection_reuse`,
  `managed_provider_cost_attestations`) and the native retained-storage capture
  catalog (`storage_capture_catalog.py`) already reference
  `managed_ingest_measurements(measurement_id)` as the single atomic custody
  unit. Reusing that foreign-key root avoids duplicating six tables, their
  conflict/locking protocols, and the storage-capture schema.
- Original `'ingest'` rows remain 100% untouched. Every existing `'ingest'` row
  gets `measurement_scope = 'ingest'` via `DEFAULT` (instant metadata-only
  `ALTER TABLE` in PostgreSQL 18).
- Stage-scoped joins in `provider_cost.py` cleanly separate source stages
  (`'ingest'` only) from claims/facts stages (`'layer_upgrade'` if present, else
  `'ingest'`), guaranteeing zero repeated source spend while preserving exact
  shared-entity attribution when an upgraded historical version and a newly
  ingested full version touch the same entity.
- The wire contract `rememberstack.layer_upgrade_measurement.v1` is explicitly
  typed and cannot be confused with a primary upload by an older receiver (an
  older receiver rejects the unknown contract cleanly with 422 rather than
  misbilling it).

### Option B: Separate `managed_layer_upgrade_measurements` + parallel outcome/call/projection/attestation tables

Build a parallel set of six custody tables dedicated to upgrades.

**Why it lost:** Duplicates the entire D170 provider-call slot, conflict,
projection-ownership, reuse-tracking, outcome-replay, and storage-capture
machinery. Worse, shared-entity fact applications (`adjudicate_observations` and
`label_relation`) combine incoming memberships from both newly ingested full
versions and upgraded historical versions; splitting custody across two table
families would require polymorphic foreign keys (impossible in PostgreSQL
without trigger workarounds) or unioning every locking query across two schemas,
creating far more failure modes for zero functional gain.

### Option C: Reopen or mutate the original `-sources-v1` measurement row in place

Update `processing_profile_id`, clear `provider_cost_closed_at`, and replace
the outcome and attestation.

**Why it lost:** Violates receipt immutability, corrupts settled accounting
records, breaks retained-storage capture matching for the original purchase, and
mixes source-stage costs with upgrade-stage costs in one attestation.

### Option D: Re-ingest each historical file as a new document version

Re-upload or synthetically create a new `version_no` under full mode.

**Why it lost:** Violates Rule 4 (repeats conversion, OCR, structure analysis,
and chunk embedding), alters version numbers and document history, breaks
mounted original/reader continuity, and discards existing chunk identities.

## 4. Compatibility and cost checks

- **Stored representation compatibility.** An engine release between initial
  sources ingestion and upgrade may have changed `E1_EMBED_VERSION` or the
  chunker grid. Eligibility inspection checks that the version has a succeeded
  `embed_chunk` row at the active `E1_EMBED_VERSION` and a verified
  `v4_final_tokens` conversion proof on its succeeded `-sources-v1` measurement.
  Incompatible versions are reported explicitly as `incompatible_representation`
  and never entered or silently re-converted.
- **PDFs without repeating OCR.** A PDF ingested in `sources` mode already ran
  OCR once under `doc-scan-sources-v1` and committed exact `v4_final_tokens` and
  `v4_completed_pages` on its parent measurement. Its upgrade measurement keeps
  `cost_class="doc-scan"` and copies the frozen operands plus the verified
  conversion counts from the parent measurement without re-running `convert`.
  Because provider-cost custody meters actual model calls during the upgrade
  (`extract_claims`, `embed_claim`, `normalize_relations`,
  `adjudicate_observations`, `label_relation`, `reconcile`) and structurally
  refuses `convert`, zero OCR calls can ever occur or be billed.
- **No reuse boundary changes (Rule 4).** No converter, blockizer, chunker,
  embedding, extractor, or normalizer version changes. Snapshot upgrades run
  oldest edition first through the ordinary D143 `advance_on` procedure, so
  later editions reuse earlier editions' claims and text origins identically to
  always-on full ingestion.
- **Lock ordering.** Upgrade enrollment and acceptance follow the existing
  canonical lock order: layer fence (`processing-layers`) -> lineage lock
  (`documents FOR UPDATE`) -> measurement row (`managed_ingest_measurements FOR
  UPDATE`). No new deadlock cycles are introduced.
- **Read performance (Rule 5 / D180).** No `memory_v1` view or read-path query
  is modified. The new partial index on
  `managed_ingest_measurements (version_id) WHERE measurement_scope = 'layer_upgrade'`
  keeps every per-version scope lookup an O(1) index probe, and eligibility
  inspection scans only open `processing_layer_gaps` rows via the existing
  `ix_layer_gaps_open` partial index in bounded keyset batches.
