# Managed layer upgrades: sources to full (D184)

**Status:** binding design. **Decision:**
[D184](../../decisions.md#d184-managed-sources-to-full-layer-upgrades-use-a-separate-immutable-upgrade-measurement-scope).
**Analysis:** [managed layer upgrade analysis](../analysis/managed_layer_upgrade_analysis.md).
**Companion designs:** [processing layers (D143)](processing_layers_design.md),
[managed metering contract](../../docs/development/d123-managed-metering.md).

A managed deployment configured for sources-only processing
(`claims_enabled=false, facts_enabled=false`) may upgrade one-way to full
processing (`claims_enabled=true, facts_enabled=true`) and explicitly enroll
its eligible historical versions for paid `claims` and `facts` processing.
Original `-sources-v1` receipts stay immutable and closed; each eligible
historical version receives a separate `layer_upgrade` cost scope that runs only
the missing layers without repeating conversion, OCR, structure analysis,
chunking, or chunk embedding. Unmetered self-hosted deployments keep D143's
unchanged automatic backfill.

## 1. Scope and invariants

1. **One-way `sources` to `full` only.** An upgrade scope targets `claims` and
   `facts` on a version whose original `ingest` measurement completed under a
   `-sources-v1` profile with provider-cost tariffs attached. Downgrades and
   claims-only upgrades are out of scope. Under [D185](file_processing_levels_design.md),
   per-version promotion in a mixed deployment reuses this same `layer_upgrade`
   scope with explicit `version_ids` and `enable_deployment_layers=False` without
   mutating `deployment_processing_layers`, excludes `files_only` versions in their
   own skipped bucket, and treats earlier live `files_only` snapshot editions as
   unsettled predecessors.
2. **Original receipt immutability.** The parent `'ingest'` row in
   `managed_ingest_measurements`, its `managed_ingest_outcomes` row, its
   `managed_provider_calls` slots, and its `managed_provider_cost_attestations`
   row are never modified or reopened.
3. **Fail closed without explicit approval.** Switching
   `deployment_processing_layers` to `(claims_enabled=true, facts_enabled=true)`
   alone never admits historical `-sources-v1` versions. A historical version
   enters `claims` and `facts` only after its `layer_upgrade` measurement is
   enrolled and receives an authenticated `approved` decision with an unexpired
   `ManagedDispatchAuthorization` from the control plane.
4. **No repeated source work (Rule 4).** A `layer_upgrade` scope authorizes
   only `{claims, facts}` stages. Provider dispatch structurally refuses
   `convert`, `structure`, `chunk`, and `embed_chunk` under a `layer_upgrade`
   measurement.
5. **No unapproved archived, deleted, superseded, or incompatible work.**
   Eligibility excludes archived documents, deleted or forgotten versions,
   superseded living versions, unread `card` routes, failed or incomplete
   sources, and versions whose stored chunk grid is incompatible with the
   current `E1_EMBED_VERSION`. Eligibility is re-checked before meter delivery
   and before accepting admission.

## 2. Schema (`p9_85_0106_managed_layer_upgrades`)

All existing custody tables (`managed_ingest_outcomes`,
`managed_provider_calls`, `managed_provider_cost_conflicts`,
`managed_provider_projection_sources`, `managed_provider_projection_reuse`,
`managed_provider_cost_attestations`) already key on
`managed_ingest_measurements(measurement_id)`. The migration extends
`managed_ingest_measurements` additively (D160-safe for rolling upgrades):

- `version_id` becomes nullable (`ALTER COLUMN version_id DROP NOT NULL`) so
  `managed_ingest_measurements_one_per_version UNIQUE (version_id)` stays
  **untouched** for D160 rolling-deploy compatibility: previous-release workers
  running `INSERT ... ON CONFLICT (version_id) DO NOTHING` and `JOIN ... USING
  (version_id)` continue working unchanged and never see `'layer_upgrade'` rows.
- `measurement_scope text NOT NULL DEFAULT 'ingest' CHECK (measurement_scope IN ('ingest', 'layer_upgrade'))`
- `upgrade_version_id uuid` (holds the target version for `'layer_upgrade'`
  rows; `NULL` for `'ingest'` rows)
- `parent_measurement_id uuid REFERENCES managed_ingest_measurements(measurement_id) ON DELETE RESTRICT`
- `upgrade_request_id uuid`
- Check constraint `managed_ingest_measurements_scope_contract`:
  - when `measurement_scope = 'ingest'`: `version_id IS NOT NULL AND upgrade_version_id IS NULL AND parent_measurement_id IS NULL AND upgrade_request_id IS NULL`;
  - when `measurement_scope = 'layer_upgrade'`: `version_id IS NULL AND upgrade_version_id IS NOT NULL AND parent_measurement_id IS NOT NULL AND parent_measurement_id <> measurement_id AND upgrade_request_id IS NOT NULL AND v4_measurement IS NOT NULL AND provider_cost_tariffs IS NOT NULL AND provider_dispatch_profile IS NOT NULL`.
- Unique constraints and indexes:
  - keep `managed_ingest_measurements_one_per_version UNIQUE (version_id)` intact;
  - replace `UNIQUE (opaque_lineage_id, opaque_source_version_id)` with
    `UNIQUE (opaque_lineage_id, opaque_source_version_id, measurement_scope)`;
  - add partial unique index `uq_managed_ingest_measurements_upgrade_version` on
    `(upgrade_version_id) WHERE upgrade_version_id IS NOT NULL` (at most one
    upgrade per version, O(1) lookup);
  - add partial unique index `uq_managed_ingest_measurements_parent_upgrade` on
    `(parent_measurement_id) WHERE parent_measurement_id IS NOT NULL` (enforces
    at most one upgrade per parent measurement);
  - add partial index `ix_managed_ingest_measurements_upgrade_request` on
    `(upgrade_request_id, upgrade_version_id) WHERE upgrade_request_id IS NOT NULL`.

No new tables are added to `public`, so native storage-capture guards require
no table allowlist change, and `storage_capture_catalog.py` automatically
exports terminal outcomes for both `'ingest'` and `'layer_upgrade'`
measurements.

## 3. Wire contract

### 3.1 Upgrade measurement (`rememberstack.layer_upgrade_measurement.v1`)

`ManagedLayerUpgradeMeasurementV1` is a frozen, `extra="forbid"`, content-free
receipt serialized as compact sorted ASCII UTF-8 JSON with UTC `Z` timestamps
and digested by plain SHA-256 (same canonicalization as v4):

| Field | Meaning |
| --- | --- |
| `contract_version` | Literal `"rememberstack.layer_upgrade_measurement.v1"` |
| `role` | Literal `"layer_upgrade"` (never `"primary"`) |
| `measurement_id` | Deterministic `uuid5` derived from `(upgrade_request_id, version_id)` so retries never mint duplicate IDs |
| `upgrade_request_id` | Caller-supplied UUID binding this row to one authorized upgrade |
| `parent_measurement_id` | Original closed `-sources-v1` measurement ID |
| `parent_measurement_digest` | SHA-256 of canonical parent v4 measurement bytes |
| `parent_outcome_digest` | SHA-256 of canonical parent v4 succeeded outcome bytes |
| `ingest_attempt_id` | `f"layer-upgrade:{upgrade_request_id}:{version_id}"` |
| `org_id`, `project_id`, `deployment_id` | Deployment commercial scope |
| `opaque_lineage_id`, `opaque_source_version_id` | Same opaque IDs as the parent measurement |
| `format_family`, `cost_class`, `canonical_source_bytes`, `classifier_version`, `measurement_algorithm_version` | Copied from the parent measurement |
| `processing_profile_id` | Current runtime's `d123-<current_digest>:<cost_class>-standard-v1` (pinned to the upgrade runtime's tariffs and dispatch profile) |
| `from_layers` | `("sources",)` |
| `target_layers` | `("claims", "facts")` |
| `measured_at` | Aware UTC timestamp when the upgrade measurement was enrolled |
| Token operands (`converter_version`, `tokenizer_version`, `normalizer_version`, `encoder_sha256`, `measured_tokens` or `source_unit`+`source_quantity`+`max_tokens`) | Copied from the parent measurement |

### 3.2 Outcomes, dispatch authorizations, and provider cost attestations

`MeterAdmissionResult`, `ManagedDispatchAuthorization`,
`ManagedDocumentVersionOutcomeV4`, and `ProviderCostAttestation` are reused
unchanged, bound to the upgrade's `measurement_id` and its canonical digest:

- On enrollment, `v4_final_tokens` and `v4_completed_pages` are copied from the
  parent `'ingest'` measurement onto the `'layer_upgrade'` row so conversion
  proof verification succeeds without re-running `convert`.
- On completion of `{claims, facts}`, `_materialize_outcomes` emits a
  `ManagedDocumentVersionOutcomeV4` for the upgrade `measurement_id` and seals
  `ProviderCostAttestation` over only `managed_provider_calls` belonging to the
  upgrade `measurement_id`.
- On early cancellation before admission (`source_forgotten`, `source_archived`,
  `gap_discharged`, `upgrade_cancelled`, `pipeline_terminal_failure`),
  `document_version_id` is omitted (matching v4 early-terminal custody) so the
  control plane can acknowledge cancellation cleanly without holding funds.

## 4. Eligibility, enrollment, and atomic mode transition

`rememberstack.spine.layer_upgrade` exposes three deployment-local primitives:

1. **`inspect_layer_upgrade_eligibility(engine)`** — read-only, bounded by
   indexed queries over open gaps and versions. Returns:
   - `eligible`: ordered tuple of eligible historical versions (snapshot
     lineages ordered by `(doc_id, version_no ASC)` oldest first; living
     lineages current version only) with their parent measurement/outcome
     digests and token operands;
   - `skipped`: explicit counts by reason (`archived`, `superseded_living`,
     `card_or_unmetered`, `sources_incomplete_or_failed`,
     `incompatible_representation`, `already_full`).
   A version is eligible iff:
   - `v.deleted_at IS NULL`, `d.deleted_at IS NULL`, `d.archived_at IS NULL`,
     and `v.status NOT IN ('failed', 'deleted')`;
   - for `living` lineages, `v.version_id = d.current_version_id`;
   - it has an open, unentered, undischarged `claims` gap in
     `processing_layer_gaps`;
   - its `'ingest'` measurement is a succeeded v4 `-sources-v1` measurement with
     `provider_cost_tariffs IS NOT NULL`, `provider_cost_closed_at IS NOT NULL`,
     `v4_final_tokens IS NOT NULL`, and a succeeded `managed_ingest_outcomes`
     row;
   - it has a succeeded `embed_chunk` row at the active `E1_EMBED_VERSION`;
   - it has no terminal succeeded `'layer_upgrade'` measurement.
2. **`begin_managed_layer_upgrade(engine, *, deployment_id, scope, upgrade_request_id, version_ids=None)`** —
   runs under the **exclusive layer fence** (`processing-layers`):
   - requires `scope.provider_cost_tariffs is not None` and
     `scope.provider_dispatch_profile is not None`;
   - requires the deployment to be configured (`deployment_processing_layers`
     row present) and either in `sources` mode (`claims_enabled=false,
     facts_enabled=false`) or already in `full` mode (`claims_enabled=true,
     facts_enabled=true`) for idempotent retries or post-setup enrollment;
   - computes the eligible versions (if `version_ids` is provided, refuses any
     version not currently eligible rather than silently skipping or expanding
     the requested set, and for snapshot lineages enforces chronological prefix
     closure: an explicit selection cannot enroll a newer eligible snapshot
     edition while omitting an earlier eligible edition of the same lineage,
     nor enroll an older edition after a newer edition has already entered
     `claims` or ahead of an older edition still completing `sources`);
   - inserts one `'layer_upgrade'` row per eligible version with deterministic
     `measurement_id = uuid5(_UPGRADE_MEASUREMENT_NAMESPACE, f"{upgrade_request_id}:{version_id}")`,
     `delivery_state = 'pending'`, `lane = 'backfill'`, and `ON CONFLICT DO NOTHING`
     (100% idempotent on retries for the same `upgrade_request_id`, while
     refusing a conflicting second `upgrade_request_id` on an already-upgraded
     version);
   - updates `deployment_processing_layers` to `(claims_enabled=true,
     facts_enabled=true)` in the same transaction.
3. **`layer_upgrade_status(engine, *, upgrade_request_id)`** — summarizes the
   per-state counts (`waiting_for_funds`, `running`, `succeeded`, `failed`,
   `cancelled`) for an upgrade request using the indexed `upgrade_request_id`
   column.

## 5. Admission, D143 ordering, and snapshot race prevention

### 5.1 Lock order

Every transaction obeys the existing canonical lock order:
`layer fence ('processing-layers')` -> `lineage lock (documents FOR UPDATE)` ->
`measurement lock (managed_ingest_measurements FOR UPDATE)`.

### 5.2 Layer admission and `settled()` reservation

In `spine/processing_layers.py`, each version's `_VersionState` resolves two
sets from its `'ingest'` and optional `'layer_upgrade'` measurements:

- **`admitted_layers`**:
  - Unmetered / pre-tariff version (`ingest.provider_cost_tariffs IS NULL`):
    all layers (unchanged).
  - Active accepted upgrade (`upgrade.delivery_state = 'accepted'`,
    `upgrade.provider_cost_closed_at IS NULL`, no terminal outcome on `upgrade`,
    and `upgrade.v4_dispatch_authorization.dispatch_expires_at > clock_timestamp()`):
    `profile_layers(upgrade.processing_profile_id)` (`{sources, claims, facts}`).
  - Otherwise: `profile_layers(ingest.processing_profile_id)`.
- **`pending_upgrade_layers`**:
  - If `upgrade` exists with `delivery_state IN ('pending', 'parked')` and no
    terminal outcome: `profile_layers(upgrade.processing_profile_id) - {sources}`.
  - Otherwise: empty.

`_VersionState.settled(layer)` becomes:

1. If the version's gap for `layer` is discharged -> `True`.
2. If the version has reached `layer`'s frontier -> `True`.
3. If `layer in self.pending_upgrade_layers` -> `False` (holds the version's
   place in snapshot order until its upgrade is funded and finishes, or is
   deleted/cancelled).
4. Otherwise -> `layer not in self.admitted_layers` (unchanged for unupgraded
   sources-only versions).

Consequences:

- **Snapshot lineages:** enrolling `v1`'s upgrade atomically with flipping to
  `full` mode ensures a fresh upload `v2` waits behind `v1` even while `v1` is
  still `pending` or `parked` for funding. Once `v1` is funded, enters `claims`,
  and reaches its `claims` frontier, `v2` enters and reuses `v1`'s claims under
  Rule 4.
- **Living lineages:** if a new edit `v2` arrives while `v1`'s upgrade is still
  `pending` or `parked`, `advance_on` discharges `v1`'s unentered gaps; `v1` is
  immediately settled, `v2` runs without waiting, and `_materialize_outcomes`
  cancels `v1`'s unadmitted upgrade (`gap_discharged`) at zero cost.

### 5.3 Meter delivery and acceptance

`ManagedMeterCatalog.drain_once()` delivers due `'layer_upgrade'` measurements
through the same bounded batch loop as `'ingest'` measurements:

- Before calling `admit_measurement`, `_V4_UPGRADE_ADMISSION_STILL_LIVE`
  verifies the version is live, not archived, has an open unentered
  undischarged `claims` gap, still has a succeeded `embed_chunk` row at the
  active `E1_EMBED_VERSION`, and `deployment_processing_layers` has
  `claims_enabled = true AND facts_enabled = true`.
- When the control plane returns `approved`, the acceptance transaction takes
  `layer fence (shared)` -> `lineage lock` -> `measurement lock`:
  - if the version was deleted, failed, archived, lost active `E1_EMBED_VERSION`
    compatibility, or its gap was discharged in the meantime, it cancels the
    unadmitted upgrade, writes a terminal `failed` outcome (`source_forgotten`,
    `source_archived`, `gap_discharged`, `processing_profile_changed`, or
    `pipeline_terminal_failure`) so holds are released immediately without
    entering work, and calls `advance_on` for `CLAIMS` and `FACTS` so waiting
    snapshot successors wake up;
  - otherwise, it marks the upgrade `accepted`, stores its holds and
    `v4_dispatch_authorization`, and invokes `advance_on(doc_id, CLAIMS)` in
    the same transaction so the version enters `extract_claims` on the
    `backfill` lane (or waits in snapshot order behind an earlier predecessor).
- When `embed_claim` finishes (`claims` frontier) and `extract_claims` barrier
  reaches `facts_boundary_on`, the accepted upgrade keeps `facts` in
  `admitted_layers` so the version proceeds straight into `facts` and finishes
  with full `reconcile` and `label_relation`.

## 6. Stage-scoped provider-cost attribution

Every query that resolves a version's measurement chooses by stage layer:

- **Source stages** (`convert`, `structure`, `chunk`, `embed_chunk`): match
  `measurement_scope = 'ingest'` only. A `layer_upgrade` measurement can never
  authorize or record calls for source stages.
- **Claims and facts stages** (`extract_claims`, `ground_claims`, `embed_claim`,
  `normalize_relations`, `adjudicate_observations`, `adjudicate_supersession`,
  `label_relation`, `reconcile`): prefer `measurement_scope = 'layer_upgrade'`
  when present for that `version_id`, otherwise `measurement_scope = 'ingest'`.
- **`_profile_allows_stage`**: when `measurement_scope = 'layer_upgrade'`,
  requires `stage_layer in (profile_layers(profile_id) - {sources})`.
- **Shared-entity fact applications (`provider_cost.py`, `fact_applications.py`,
  `work_ledger.py`)**: when an upgraded historical version and a fresh full
  upload both contribute to an entity's `fact_application`, each `version_id`
  resolves its own governing measurement (`layer_upgrade` for the upgraded
  version, `ingest` for the fresh upload). Single-version applications charge
  the exact owning measurement; multi-version applications follow D170's
  existing operator-custody rule with active-quote verification on every
  member.

## 7. Failure, recovery, and cancellation

- **Parked on balance, cap, or upgrade limit:** the upgrade row remains
  `parked` with exponential backoff (`_next_attempt`) and reports
  `defer_reason = 'admission'` in readiness; no work is enqueued and no provider
  call occurs. When funds/limit become available, the next meter drain approves
  and advances it without repeating any already-completed versions.
- **Quote expiry before completion:** provider dispatch checks
  `dispatch_expires_at > clock_timestamp()` before every call and refuses
  expired quotes with `ProviderDispatchDenied`. When an accepted upgrade stalls
  past `dispatch_expires_at` with no `pending` or `running` work (for example,
  waiting behind a snapshot predecessor), `_materialize_outcomes` re-verifies
  expiry under the canonical lineage and measurement locks, emits a terminal
  `failed` outcome (`dispatch_authorization_expired`), and advances `CLAIMS`
  and `FACTS` so waiting successors proceed.
- **Quarantine and stale-cancellation safety:** quarantining an upgrade row
  takes the lineage lock and wakes waiting snapshot successors via `advance_on`.
  `_materialize_outcomes` acquires the canonical lock order (`layer fence ->
  lineage -> measurement`), re-verifies cancellation conditions under lock, and
  requires `_CANCEL_UNADMITTED` to match the row before persisting a terminal
  outcome, preventing a stale read (for example before unarchive + approval)
  from closing a funded upgrade.
- **D160 rolling-deploy boundary:** this release ships the schema migration
  (`p9_85_0106`), scope-aware meter/outcome/readiness/provider-cost readers,
  and the library primitives with zero automatic callers. Previous-release
  workers (`v0.24.3`) only ever read `measurement_scope = 'ingest'` rows while
  rolling onto this release; live UMC upgrade enrollment may only emit
  `'layer_upgrade'` rows after a deployment is running this scope-aware release
  and verified by capability check.
- **D180 indexed readiness path:** `_VERSION_PROJECTION_STATES` queries
  `managed_ingest_measurements` through a two-arm `UNION ALL` over
  `version_id = ANY(:version_ids)` and `upgrade_version_id = ANY(:version_ids)`
  (and companion queries avoid `COALESCE` in `WHERE`/`JOIN` filters) so every
  lookup uses the two unique B-tree indexes rather than scanning deployment-wide
  measurements.
- **Archive, forget, or deletion:**
  - Archived documents are never admitted before approval; if archived while
    `pending`/`parked`, `_materialize_outcomes` cancels the upgrade with
    `source_archived`.
  - Forgotten or deleted versions cancel unadmitted upgrades with
    `source_forgotten` and fail admitted upgrades cleanly, releasing holds and
    sealing the cost scope as failed.
- **Stage dead-letter:** if an upgrade stage dead-letters, `_materialize_outcomes`
  emits a terminal `failed` outcome (`pipeline_terminal_failure`), seals
  `provider_cost_closed_at` with `source_failed`, and releases the upgrade holds.
- **Idempotency:** re-running `begin_managed_layer_upgrade` with the same
  `upgrade_request_id` after a partial crash creates no duplicate measurements
  and never re-enqueues completed versions.
