# Per-file processing levels and promotion (D185)

**Status:** binding design. **Decision:**
[D185](../../decisions.md#d185-per-file-processing-levels-and-explicit-per-version-promotion).
**Related designs:** [processing_layers_design.md](processing_layers_design.md) (D143),
[managed_layer_upgrade_design.md](managed_layer_upgrade_design.md) (D184).

A single RememberStack deployment may store files that require different depths of work while
sharing one access policy, one inventory, and one read-only corpus mount. D185 adds three
per-file processing levels — `files_only`, `sources`, and `full` — bounded by the deployment's
D143 layer ceiling, together with explicit per-version promotion that preserves paid work
(Rule 4) and O(1) search boundary disclosure (Rule 5).

## 1. Processing levels and ceilings

| Level | Stored & mounted original | Conversion, chunks & passage search | Claims, entities & facts |
| --- | --- | --- | --- |
| `files_only` | Yes | No | No |
| `sources` | Yes | Yes (`sources` layer) | No |
| `full` | Yes | Yes (`sources` layer) | Yes (`claims` + `facts` layers) |

Deployment-wide `deployment_processing_layers` remains the hard **ceiling**:

- `files_only` requires no AI layers (subject to managed storage-only admission below).
- `sources` is always permitted because the `sources` layer is always enabled.
- `full` requires both `claims_enabled` and `facts_enabled` in `deployment_processing_layers`
  (or an unconfigured deployment, where both are enabled by default).

Enabling `claims` and `facts` at the deployment level grants capability for `full` files in a
mixed deployment; it never authorizes or triggers automatic promotion of `files_only` or
`sources` files.

## 2. Schema (`p9_86_0107_file_processing_levels`)

Migration `p9_86_0107` (D160 rolling-deploy safe, additive only):

1. `document_versions.processing text` with check constraint
   `processing IS NULL OR processing IN ('files_only', 'sources', 'full')`. Legacy rows keep
   `NULL` so historical consent is never fabricated from a later default; every newly created
   version records its exact level.
2. `documents.corpus_pinned_path text` (nullable), persisted by corpus publication when a
   document is first published unconverted (`files_only`) and reused through promotion and
   archive/unarchive so mounted paths remain stable.

## 3. Ingestion, defaults, file policy, and conflict rules

1. **Default resolution.** New lineages with `processing=None` use:
   - `ManagedMeterScope.default_processing` when configured on a metered deployment, else
   - `SelfHostSettings.default_processing` when configured, else
   - the deployment layer ceiling (`full` when `claims_enabled and facts_enabled`, else `sources`).
2. **Lineage policy inheritance.** For a named source (`source_kind`, `source_ref`) with an
   existing live version, new revisions inherit the latest live version's effective level even
   if the deployment default changed afterwards.
3. **Duplicates and explicit conflicts.**
   - Re-sending identical bytes with `processing=None` is a D55 no-op returning the existing
     version and its effective level.
   - Re-sending identical bytes or a new revision of an existing named lineage with an explicit
     `processing` equal to the existing/lineage level is accepted without changing policy.
   - An explicit `processing` that differs from the existing duplicate version or existing
     lineage policy is refused before writing bytes or dispatching work with
     `ProcessingLevelConflictError` (HTTP `409`, `code="processing_level_conflict"`).
4. **Explicit HTTP contract and legacy safety.**
   - `POST /ingest` keeps its existing signature and behavior (omits `processing`).
   - `POST /ingest/with-processing?processing=files_only|sources|full&...` requires `processing`
     and reuses the exact `/ingest` authentication (`PerimeterScope.INGEST`), ASGI body limit,
     spend-lease route classification, trusted principal headers, tags, and effective-time rules.
     Older engines lacking this route fail closed with HTTP `404` instead of silently ignoring
     an unknown query parameter and triggering paid AI processing.
   - `GET /ingest/processing-levels` (`PerimeterScope.INGEST`) returns
     `{"levels": [...], "default": "..."}` reflecting the deployment ceiling and managed
     storage-only support so clients can verify support before sending bytes.
   - `POST /readiness?include_processing=true` returns the recorded level alongside the
     requested versions' existing stage information. This lets the console show each file's
     level without loading inventory pages or adding lookups to search.
   - `GET /documents?include_processing=true` (or filtering by level) exposes `latest.processing` on `DocumentVersionSummary` and accepts an
     optional `processing` query filter (included in the keyset cursor scope hash).

## 4. `files_only` registration and managed storage-only admission

When a new version resolves to `files_only`:

1. **Managed storage-only gate.** Unmetered self-hosted deployments allow `files_only` directly.
   When `ManagedMeterScope` is present, the engine fails closed unless:
   - `ManagedMeterScope.allow_storage_only` is `True` (otherwise HTTP `409`
     `storage_only_not_supported`), AND
   - the trusted host wrapper marked the request or call as synchronously storage-admitted
     (`STORAGE_ONLY_ADMITTED_STATE_KEY` on ASGI `scope["state"]` for HTTP routes, or
     `storage_only_admitted=True` on `UploadIngestor.ingest` / `ingest_observed` /
     `ingest_stored`; otherwise HTTP `403` `storage_only_admission_required`).
   On HTTP success, the engine attaches the committed `IngestedVersion` to
   `scope["state"][INGESTED_VERSION_STATE_KEY]` so host middleware can settle storage holds
   using `version_id`, `doc_id`, `content_hash`, and `created` without parsing response bodies.
2. **Registration outcome.** Registration commits `content_objects`, `documents`,
   `document_versions` (`processing='files_only'`, `status='ready'`,
   `current_representation_id=NULL`), `document_metadata`, advances
   `documents.current_version_id` (superseding prior versions on named lineages), and calls
   `corpus_changed_on` to enqueue read-only mount publication — all in one transaction. It
   creates zero `convert` work rows, zero `processing_layer_gaps`, and zero
   `managed_ingest_measurements` rows (`processing_admission="not_required"`).

## 5. Per-version boundaries, guards, readiness, and search disclosure

1. **Stage guards.** `ConvertHandler` refuses `processing='files_only'` immediately without
   conversion, metering, or AI calls. For `sources` and `full`, `ConvertHandler` derives the
   managed profile suffix (`-sources-v1` or `-standard-v1`) from `document_versions.processing`,
   enforces the deployment ceiling, and re-verifies profile agreement in `_require_v4_approval`.
   `BackfillSeeder` never seeds content stages for `files_only` or claims/facts stages for
   `sources`.
2. **Layer boundaries and backfill.** `complete_at_claims_boundary` routes versions with
   `processing IN ('files_only', 'sources')` through `claims_boundary_on` even on unconfigured
   deployments. `_VersionState` and `_LockedLineage` intersect deployment layers with each
   version's recorded level (plus any active accepted D184 `layer_upgrade` measurement).
   Deliberate `sources` versions record open claims/facts gaps for future promotion, but
   `layer_states_on` (`_OPEN_GAP_EXISTS`) and `ProcessingLayerCatalog.seed` ignore gaps of
   versions not admitted to that layer so deliberate omissions never trigger perpetual
   `backfilling` or automatic promotion on `setup`.
3. **Readiness.** When `PipelineReadinessCatalog.inspect` is called without explicit `layers`,
   each version is evaluated against its own target: `files_only` expects zero AI stages and is
   ready when `status='ready'`; `sources` (without an active `layer_upgrade`) expects only
   `sources` stages; `full` (and legacy `processing IS NULL`) expects `configuration.served`.
4. **Search boundary disclosure (Rule 5).** `admit_layers_on` adds zero extra SQL queries,
   zero indexes, zero counters, and zero filesystem reads. On configured file-level capable
   deployments (`configuration.configured == True`), it sets `LayerAdmission.partial` to the
   consulted layers so `disclose_layers` turns empty `known_empty` answers into a conservative
   static `NegativeKind.BOUNDARY` explaining that only indexed files in those layers were
   searched (files saved at a lower processing level are not included). Unconfigured
   deployments and all hit-returning queries are completely unchanged.

## 6. Explicit per-version promotion (`rememberstack.spine.file_promotion`)

Promotion is available only via explicit internal Python entry points (`inspect_file_promotion`
and `promote_versions`), never through default changes, re-uploads, `setup`, or unmanaged
public HTTP routes. Downgrades are refused.

- **Eligibility & snapshot ordering.** Promotions validate live non-deleted, non-archived
  state, current-version identity for `living` lineages, deployment layer ceiling, routable
  MIME (for `files_only`), and chronological snapshot ordering (including `files_only`
  predecessors: a later snapshot edition cannot promote to `full` ahead of an earlier
  `files_only` or unpromoted `sources` predecessor unless that predecessor is included in the
  same batch, nor can an earlier edition promote after a later edition entered `claims`).
- **`files_only -> sources | full`.** Under exclusive layer fence and sorted lineage locks,
  updates `document_versions.processing = target, status = 'converting', error = NULL` while
  keeping `documents.current_version_id` pointing at the version (so the mounted original stays
  readable during conversion and on failure) and enqueues `convert` on the backfill lane.
  Managed deployments automatically meter and gate this run via `ConvertHandler`'s normal v4
  `measurement_scope='ingest'` path.
- **`sources -> full`.** Preserves paid representations, chunks, and embeddings (Rule 4):
  - Managed (`meter_scope` provided): delegates to D184 `begin_managed_layer_upgrade` with
    `version_ids` and `enable_deployment_layers=False` (never flipping deployment ceilings).
    `ManagedMeterCatalog` updates `document_versions.processing = 'full'` atomically when the
    upgrade outcome succeeds; failed or cancelled upgrades leave `processing = 'sources'`.
  - Unmetered self-hosted (`meter_scope=None`): refuses any version carrying a
    `managed_ingest_measurements` row (preventing billing bypass), otherwise updates
    `document_versions.processing = 'full'` and calls `advance_on(..., CLAIMS)`.

## Retrying managed storage confirmation

The trusted host supplies its storage registration UUID at admission. Record it
on the stored version, separate from any processing measurement. Return it and
the original ingest timestamp to the host on both new writes and duplicate
receipts. Neither field is accepted from a customer or exposed over HTTP.
The host can replay confirmation after a lost response without creating
another billable registration.
