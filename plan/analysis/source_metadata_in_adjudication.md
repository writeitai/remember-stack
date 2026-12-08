# Source metadata in entity adjudication and related model-decided stages (Analysis)

**Date:** 2026-12-08.
**Status:** Non-binding analysis supporting [D174](../../decisions.md#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication).
**Affected binding designs:**
- [Entity identity and retrieval](../designs/entity_identity_and_retrieval_design.md) (§3.2, §3.3, §3.4, §9, §11)
- [Periodic identity convergence](../designs/periodic_identity_convergence_design.md) (§6, §7.1, §7.2, §11, §12, §13, §14, §15)
- [Concise evidence presentation for ordinary adjudication](../designs/concise_adjudication_inputs_design.md)
- [Configurable System One Jev fact adjudication engine](../designs/jev_adjudication_design.md) (§3, §5, §7)
- [Document tags](../designs/document_tags_design.md) (§2, §3.4)
- [Registries](../designs/registries_design.md) (summary alignment)
- [LoCoMo benchmark](../designs/locomo_benchmark_design.md) (§8.2 protocol identity rule)

---

## 1. The problem

One RememberStack deployment often holds documents from several repositories, products, or organizational containers in a shared memory (D156). That sharing is intentional: people, external vendors, and shared infrastructure recur across projects, and retrieval can filter by tags (`project:repo-a`, `kind:decision`) when an agent wants a narrower view.

However, the model-decided stages that link entities and adjudicate facts are almost completely blind to document provenance. Consider a single deployment that ingests two repositories:

- `repo-a:design/decisions.md` (tagged `project:repo-a`, `kind:decision`), whose `file_name` is `decisions.md` and whose lineage `title` falls back to `decisions`;
- `repo-b:design/decisions.md` (tagged `project:repo-b`, `kind:decision`), whose `file_name` is also `decisions.md` and whose lineage `title` also falls back to `decisions`.

Both documents refer to numbered decisions (`D12`), generic service names (`API`, `worker`, `billing`), and local concepts (`release checklist`, `auth service`). When a claim from `repo-a` says `"D12 sets a 30-second worker timeout"` and a candidate entity `D12` from `repo-b` has facts like `"D12 adopts a 60-second worker timeout"`, the adjudication models see almost nothing about where either claim came from:

1. **Entity recognition — T4 / Jev** (`src/rememberstack/spine/resolver.py`, `src/rememberstack/spine/recognition_question.py`): receives **zero** document metadata on either side. `state` contains only `mention: {name, claim}` and `candidates: [{handle, name, aliases, profile, facts, t3_score, t3_gate, selectable}]`. Neither the incoming mention's document nor the candidates' source documents are shown.
2. **Entity merging / periodic identity convergence — D166 / D172 / Jev** (`src/rememberstack/spine/identity_convergence.py`): `entity_a.sources[]` and `entity_b.sources[]` show only `{claim, document: documents.title, date}`. For the two files above, both sides show `"document": "decisions"`. `source_kind`, `source_ref`, `source_path`, `file_name`, `tags`, and `authors` are all absent.
3. **Fact and observation adjudication — D118 / D121 / D126** (`src/rememberstack/spine/fact_application_inputs.py`, `src/rememberstack/core/concise_adjudication.py`, `src/rememberstack/spine/fact_adjudication.py`): `presentation["sources"]` literally sends `[{"handle": "S1"}, {"handle": "S2"}]` with **no metadata fields at all**. Even though the prompt instructs the model to *"Use supplied source context"*, the model receives only opaque `S`-handles and each claim's `source_said_at` date.
4. **Claim extraction — E2** (`src/rememberstack/workers/e2.py`): `_header_text` includes `title`, `file` (basename `file_name`), `source` (`source_kind`), `date` (`text_origin_at`), and `language`, omitting `source_path`, `source_ref`, `tags`, and `authors` (except where a connector already emits typed D80 `LocationElement` rows such as `author`, `channel`, or `thread`).

The failure mode is two-sided:

- **False merges / false contradictions:** Local or project-scoped referents with identical names (`D12`, `API`, `worker`) from different repositories look compatible when their prose does not repeat the repository name in every sentence. Recognition (T4) or convergence (D166) can merge them, or fact adjudication can treat two repositories' independent statements on a shared generic entity as a contradiction or duplicate.
- **Needless splits / ambiguity:** Conversely, when two claims about `API` come from different files within the *same* repository (`repo-a:design/api.md` tagged `project:repo-a`, `kind:design` and `repo-a:infra/runbook.md` tagged `project:repo-a`, `kind:infra`), provenance confirms shared container scope alongside matching facts; and when an email from `Alice Novak <alice@example.com>` and a design document authored by `Alice Novak` discuss the same person or decision, authorship is concrete identifying context.

The goal of D174 is to surface the document provenance RememberStack **already stores in PostgreSQL** to the stages that need it — with **zero new tables, zero migrations, zero D56 extraction/embedding re-keying, zero stranded pending fact work, and full preservation of D159 erasure and D101 PII boundaries**.

---

## 2. Exact inventory of stored provenance in PostgreSQL

Before designing any prompt or state field, we audited every provenance column currently stored in PostgreSQL and how each ingest path populates it (`src/rememberstack/workers/e0.py`, `src/rememberstack/spine/document_metadata.py`, `src/rememberstack/spine/migrations/versions/p9_21_0042_ingest_principal.py`, `plan/designs/postgres_schema_design.md`):

| Table | Grain | Relevant columns | Populated on one-shot upload (`source_kind='upload'`) | Populated on observed / connector ingest (`git`, `google_drive`, `email`, …) | Erased by D159 document forget? |
|---|---|---|---|---|---|
| `documents` | Lineage (`doc_id`) | `source_kind`, `source_ref`, `source_uri`, `title`, `current_version_id`, `deleted_at` | `source_kind='upload'`, **`source_ref=<64-char SHA-256 content_hash>`**, `source_uri=NULL`, `title=declared or file stem` | `source_kind=<kind>`, `source_ref=<stable connector id, e.g. repo-a:design/decisions.md or Drive file id>`, `source_uri=source_ref` (or URL), `title=declared or file stem` | Hidden immediately (`deleted_at`), then row deleted by sweep |
| `document_metadata` | Version (`version_id`) | `file_name`, `source_path`, `title`, `family`, `language`, `thread_ref`, `created_at`, `modified_at` | `file_name=upload.filename`, `source_path=upload.source_path` (often `NULL`), `title=declared or converter title` | `file_name=upload.filename`, `source_path=upload.source_path` (often `NULL` when caller only passes `source_ref`), `title=declared or converter title` | Hidden via `document_versions.deleted_at`, then row deleted by sweep |
| `document_people` | Version (`version_id`) | `role` (`author` \| `recipient`), `ordinal`, `display_name`, `address`, `provenance` (`source` \| `connector`) | Shipped writer (`document_metadata.py:445`) inserts converter-extracted people (`provenance='source'`: email `From`, PDF/Office `Author`, etc.); schema also allows `connector`, though the current ingest API has no caller-supplied `authors` field | Same | Hidden via `document_versions.deleted_at`, then `DELETE FROM document_people` by sweep |
| `document_tags` + `tags` | Lineage (`doc_id`) | `tags.name` (1–128 chars, NFC, no whitespace/control) | Caller-assigned registered tags | Caller-assigned registered tags (e.g. `project:repo-a`, `kind:decision`) | Hidden via `documents.deleted_at`, then `DELETE FROM document_tags` by sweep (registry kept) |
| `document_versions` + `ingest_principals` | Version (`version_id`) | `kind` (`user` \| `api_credential` \| `service`), `external_ref` (opaque printable ASCII) | `NULL` unless trusted perimeter enabled; `external_ref` is **erasable PII** | `NULL` unless trusted perimeter enabled; automated syncs use `api_credential` or `service` | **No** (principal deletion is separate from document forget; D101 §2.5) |

### Three codebase subtleties that shape the design

1. **One-shot uploads put the SHA-256 content hash in `documents.source_ref`.**
   In `workers/e0.py`, `ingest()` (`e0.py:298`) and `ingest_stored()` set `source_kind = "upload"` and `source_ref = content_hash` (a 64-character hex digest) with `source_uri = None`. Showing a raw SHA-256 digest to Jev adds pure noise tokens and zero semantic signal. Therefore, `documents.source_ref` must **never** be used as a location fallback when `documents.source_kind == "upload"`.
2. **Version attribution must follow a visible carrying version, never a tombstoned lineage or version.**
   Normal E0 structure publication sets `documents.current_version_id` before chunking/E2/E3 run (`document_catalog.py:1108`, `e0.py:2098`). However, `documents.current_version_id` is **not** always the right version for a claim's metadata, for two concrete reasons:
   - **Multi-version lineages (`snapshot` mode and D140 periodised lineages):** A claim may originate from an older live version `v1` whose `file_name`, `source_path`, or `authors` differ from `current_version_id` (`v2`). Conversely, on a periodised lineage whose origin version was removed while a later live version still carries the claim (`v_memory_claim_carried_periodised`, `p9_48_0069_shared_eligibility.py:174`), `chunks.version_id` points to a deleted origin version, so metadata must come from a deterministically chosen eligible `chunk_claims` carrying occurrence (`document_versions.deleted_at IS NULL` with ready current representation, ordered by `version_no DESC, version_id DESC LIMIT 1`).
   - **D159 hide-to-sweep interval:** `POST /documents/{doc_id}/forget` tombstones `documents.deleted_at` and `document_versions.deleted_at` while leaving `documents.current_version_id` populated until the sweep runs (`archive_and_forget_design.md` §3.2). In fact adjudication, `fact_application_inputs.py:237` can still include a withdrawn claim from a hidden/forgotten document on a shared fact during that interval. Therefore, provenance lookups **must require `documents.deleted_at IS NULL` and `document_versions.deleted_at IS NULL`**, emitting **no provenance** (a bare `{"handle": "S<n>"}` in fact adjudication, and excluded by eligibility in T4/D166) whenever the lineage or carrying version is tombstoned.
3. **URL-valued `source_path` / `source_ref` / `source_uri` can contain credentials or signed query tokens.**
   Callers and web/cloud connectors may store full or scheme-relative URLs in `source_path`, `source_ref`, or `source_uri` (for example pre-signed S3/GCS URLs, URLs with `?token=...` query parameters, `https://user:pass@host/path`, or `//files.example.test/doc.md?sig=...`). Before clipping `location`, any value carrying a `<scheme>://` authority **or** a scheme-relative `//<authority>` prefix must be deterministically sanitized by stripping userinfo (`user:pass@`), query string (`?...`), and fragment (`#...`).

### Real multi-repository caller note

Observed multi-repository git sync callers typically invoke `ingest` with:
- `source_kind="git"`,
- `source_ref="<repo>:<path>"` (for example `"repo-a:design/decisions.md"`),
- `tags=["project:<repo>", "kind:<area>"]` (for example `["project:repo-a", "kind:decision"]`),
- `file_name` derived from the path basename (`"decisions.md"`), and
- `source_path` omitted (`None`).

Because `source_path` is frequently omitted by callers that already encode `<repo>:<path>` in `source_ref`, a location rule reading only `document_metadata.source_path` would lose the repository and directory path. Conversely, cloud-drive or email connectors often put an opaque identifier (`1BxiMVs0…`) in `source_ref` and a readable folder path (`Engineering/Billing/decisions.md`) in `source_path`.

---

## 3. Canonical document provenance shape, fallback, sanitization, and request budget

All three downstream stages use one shared builder (e.g. `spine/document_provenance.py`) so field names, priority, URL sanitization, truncation, ordering, and aggregate request budgets stay identical everywhere.

### Fields, fallback priority, and per-field caps

For a live, non-tombstoned document lineage (`documents.deleted_at IS NULL`) and its resolved visible carrying version (`document_versions.deleted_at IS NULL` — origin `chunks.version_id` when live and visible, else the newest live ready carrying version from `chunk_claims` ordered by `version_no DESC, version_id DESC LIMIT 1`):

| Field | Source & fallback | Cap & sanitization | Omission rule |
|---|---|---|---|
| `source_kind` | `documents.source_kind` | Control chars collapsed to space; max 64 chars | Always present for live document |
| `title` | First non-blank of `(document_metadata.title, documents.title)` | Trimmed, control chars collapsed; max 200 chars | Omitted if blank/absent |
| `location` | First non-blank of: (1) `document_metadata.source_path`; (2) `documents.source_ref` **only when `documents.source_kind != 'upload'`**; (3) `documents.source_uri`; (4) `document_metadata.file_name` | Trimmed, control chars collapsed; **if `<scheme>://` or scheme-relative `//<authority>`, strip userinfo, query string, and fragment**; max 256 chars | Omitted if all four are absent/blank |
| `tags` | Distinct `tags.name` via `document_tags` on `doc_id`, sorted by `(lower(name), name)` | Max **16 tags**; each clipped to 128 chars (already enforced by schema CHECK) | Omitted if empty |
| `authors` | Distinct formatted strings from `document_people` (`role = 'author'`) on the resolved carrying version, ordered by `ordinal ASC` | Format `"{display_name} <{address}>"` when both non-blank and distinct, else whichever is present; control chars collapsed; max **5 authors**, each clipped to 128 chars | Omitted if empty |

*(In D166 identity convergence, each string is further bounded by `min(field_cap, max_chars_per_text)` so lowering `max_chars_per_text` still bounds every text field.)*

### Why this 4-step `location` fallback beats alternatives

- **Alternative 1: Send `source_path`, `source_ref`, `source_uri`, and `file_name` as four separate fields.**
  *Rejected:* Repeats the same path/basename across fields while leaking 64-char upload SHA-256 digests and opaque Drive IDs into prompts.
- **Alternative 2: Send only `source_path` with fallback to `file_name`.**
  *Rejected:* Collapses git sync callers that omit `source_path` (encoding `<repo>:<path>` in `source_ref`) back to bare basenames like `"decisions.md"`.
- **Alternative 3: Always prefer `source_ref` over `source_path`.**
  *Rejected:* Degrades cloud-drive, email, and ticket connectors whose `source_ref` is an opaque ID while `source_path` holds the readable folder path.
- **Chosen 4-step fallback (`source_path` → non-upload `source_ref` → `source_uri` → `file_name`):** Handles git sync, cloud drives, and one-shot uploads cleanly without brittle heuristics. Callers supplying both `source_path` and `source_ref` should include the repository/container prefix in `source_path` (e.g. `"repo-a/design/decisions.md"`); even if omitted, `tags` still carries container labels.

### Aggregate request-level provenance budget and deterministic trimming

Per-field caps alone allow up to ~3,208 characters per source (`64 + 200 + 256 + 16×128 + 5×128`). Across a 100-document fact adjudication attempt (`_CLAIM_LIMIT = 100`), unconstrained provenance could reach ~320 KB before claims, facts, or instructions — risking HTTP 413 provider refusals and excessive token cost.

D174 therefore enforces a deterministic **aggregate provenance character budget per request** (sum of provenance string lengths across all provenance objects in the request; starting points, versioned with each stage's question/renderer version):

- **T4 recognition:** **4,000 chars** total across `mention.source` + all `candidates[].sources`. Priority order: `mention.source` first, then candidates in T3-relevance order (`C1`, `C2`, …), then each candidate's `sources[]` in rank order.
- **D166 identity convergence:** **4,000 chars** total — **2,000 chars per side** (`entity_a.sources` and `entity_b.sources` budgeted independently, in `sources[]` order) so one entity's long metadata can never starve the other and forward/reverse order swaps remain symmetric.
- **Fact adjudication (`concise_adjudication.py`):** **8,000 chars** total across `presentation["sources"]`. Priority order: the incoming assertion's source handle first (if present), then remaining `S`-handles in deterministic handle order (`S1`, `S2`, …).

**Deterministic trimming ladder** when total provenance characters exceed the budget — **never** dropping any candidate, claim, or `S`-handle (evidence membership is 100% preserved):
1. Drop `authors` starting from the lowest-priority source entries backward until within budget;
2. Trim `tags` from the tail of each list down to empty, lowest-priority sources first;
3. Drop `title`, lowest-priority sources first;
4. Drop `location`, lowest-priority sources first;
5. If still above budget (for example at `blocking_limit = 21` in T4, where 64 `source_kind` strings can reach 4,096 chars before `date`, or at extreme source counts in fact adjudication), drop `source_kind`, then `date` and trailing candidate `sources[]` entries in T4 (preserving `mention.source` first and never dropping any candidate itself; in fact adjudication, keeping bare `{"handle": "S<n>"}`), strictly guaranteeing the request stays within budget for every valid limit.

---

## 4. Document `authors` versus `ingest_principals`, outbound retention, and diagnostics (PII and erasure)

### 4.1 Why `document_people` (`role = 'author'`) is surfaced and `ingest_principals` is excluded

1. **`ingest_principals.external_ref` is opaque, erasable PII — not a human name.**
   Migration `p9_21_0042_ingest_principal.py` and [D101 (`ingest_principal_design.md`)](../designs/ingest_principal_design.md) define `external_ref` as an opaque caller identifier (auth subject ID, UUID, or API key ID) and classify it as **erasable PII**.
2. **Automated ingests are `api_credential` or `service`, never human authors.**
   D101 §2.1 forbids inferring a person from a machine credential; in automated syncs, `external_ref` carries zero semantic disambiguation signal.
3. **Principal deletion does not scrub adjudication snapshots.**
   Under D101 §2.5, deleting a row from `ingest_principals` runs `ON DELETE SET NULL` on `document_versions.ingested_by_principal_id` and does **not** run a D159 document forget sweep or `_CLEAR_APPLICATION_INPUTS`. Putting `external_ref` into `fact_applications.prepared` would strand erasable PII in PostgreSQL after principal deletion.
4. **By contrast, `document_people` (`role = 'author'`) is content provenance with complete D159 erasure.**
   Values are human-readable names/addresses extracted from source files (`provenance = 'source'` in the shipped writer `document_metadata.py:445`; schema also permits `provenance = 'connector'` for future connector writers, though the current ingest API has no caller-supplied `authors` parameter). D159 forget hides `document_versions` immediately and deletes `document_people`, clears `fact_applications.prepared` via `_CLEAR_APPLICATION_INPUTS`, and deletes `identity_pair_verdicts` for affected entities.

Therefore, D174 surfaces `document_people` (`role = 'author'`) and **excludes `ingest_principals` (`kind` and `external_ref`) from all model-decided stages** as a deliberate boundary. (`recipients` are also omitted as noisy distribution lists.)

### 4.2 Outbound provider retention policy

RememberStack does **not** mandate zero data retention on every deployment (`OpenRouterSettings.zdr` defaults to `False`, the direct `typesafe` route has no ZDR control, and generative prompt fact adjudication and its fallbacks use the deployment's configured provider). Outbound document provenance therefore follows the **deployment's configured provider retention policy** on each stage:
- T4 recognition and D166 identity convergence: the deployment's primary System One route (`typesafe` or `openrouter` with its configured `zdr` setting and account-level Safety Retention policy; [Jev adjudication §2](../designs/jev_adjudication_design.md#system-one-through-openrouter)).
- Fact adjudication: the deployment's configured fact engine route — System One (`typesafe` or `openrouter` + `zdr` + account-level Safety Retention policy), optional `openai_decisions` availability backup when enabled, and `ModelProviderPort` when `engine="prompt"` or `fallback_to_prompt=True`.

URL sanitization (§3) ensures embedded credentials and signed query tokens in `<scheme>://` and scheme-relative `//` URL locations are never sent out under any retention posture.

### 4.3 Content-free provider diagnostics (preventing cross-document forget leaks)

Code audit found three erasure leak hazards if raw provider responses or rejected output values are logged, captured, or persisted:
- `src/rememberstack/adapters/typesafe.py:320` embeds `response.text` directly in `TypeSafeProviderError` / `TypeSafeUnavailableError`.
- `plan/designs/jev_adjudication_design.md` §4 interpolated raw rejected `match_choice`, `stance_choice`, and `window_choice` values into `ProviderInvalidResponseError`, which `workers/base.py:147` persists into `processing_state.last_error` and `fact_adjudication.py:530` logs via `_logger.warning(...)`.
- `src/rememberstack/adapters/openrouter.py:655` supports an opt-in raw-completion capture directory outside D159's sweep.

If a provider's HTTP error body or invalid HTTP 200 answer echoes part of the request state (including document B's `title`, `location`, `tags`, or `authors`) while processing document A, forgetting document B clears B's own records and `_CLEAR_APPLICATION_INPUTS` — **but leaves document A's `processing_state.last_error`, logs, or raw captures holding B's metadata outside the forget inventory**.

**Requirement:** Provider error exceptions, validation/translation errors, exception chains, warning logs, and persisted `processing_state.last_error` on System One and model-provider paths used by T4, D166, and fact adjudication must be **content-free**: record only HTTP status code, typed error code/class, field name/expected constraint, route/provider identifier, and provider request ID — never raw response bodies, rejected provider output values, or echoed request/state text. Existing in-memory classification (including `jev_model_unknown` in [D166 §7.3](../designs/periodic_identity_convergence_design.md#73-provider-routing-and-metering)) runs over the parsed response **before** redacting provider error text into the raised exception. Opt-in debug capture (`adapters/openrouter.py:655`) writes raw completion content and full responses on accounting failure outside D159's sweep, so it must **suppress writing raw completion/response artifacts** (or redact all response content) on provenance-carrying adjudication calls.

---

## 5. Stage-by-stage scope analysis (including why E2 extraction stays unchanged)

### 5.1 Entity recognition — T4 / Jev (IN SCOPE)

**Current defect:** `recognition_question.py` passes only `mention: {name, claim}` and `candidates: [{handle, name, aliases, profile, facts, t3_score, t3_gate, selectable}]`. Neither side has document provenance.

**Design:**
- `mention.source`: the incoming claim's provenance object (`source_kind`, `title`, `location`, `tags`, `authors`, plus `date` = ISO UTC date of `claim.asserted_at` if present), resolved from the claim's visible carrying version (origin `chunks.version_id` when live and visible, else newest eligible `chunk_claims` carrying version). Omitted when a caller (such as an offline `judge_pair` fixture without document metadata) supplies `None`.
- `candidates[].sources`: for each selectable candidate (a candidate with profile evidence), up to **3 distinct live, unarchived source documents** (`SOURCES_PER_CANDIDATE = 3`) backing its salient facts, in salient-fact rank order (deterministic tie-break by `doc_id`).
  - **Multi-claim tie-break within one candidate document:** When multiple salient facts of a candidate cite claims from the same `doc_id` (potentially with different dates or carrying versions), the **highest-ranked salient fact's** first eligible supporting claim (ordered by `claim_id ASC`, matching D166's deterministic `LIMIT 1` per salient fact) supplies that document's `date` and resolved carrying version.
  - No duplicated `claim` text is added inside `candidates[].sources` because `facts` already supplies the candidate's salient statements.
- **Query cost & eligibility:** `resolver.py` switches candidate loading from `load_entity_profile_evidence_many()` (which currently wraps `_load_salient_facts_many()` and discards `fact_id`, `profile_refresher.py:730`) to also carry salient `(kind, fact_id)` rows (via `load_salient_fact_rows_many()`), and issues **one batched SQL query** for candidate sources **only when T4 is actually going to run** (zero extra queries on T0 replay, `mint_no_candidates`, `mint_names_only`, or sole-candidate T3 accept). The query enforces D153's live/carried eligibility predicate and `documents.archived_at IS NULL AND documents.deleted_at IS NULL`, so archived or forgotten document metadata never reaches T4.
- **T3 unchanged:** T3 still embeds only `(mention.name, claim)` against `ENTITY_INPUT_POLICY` (`entity-profile-v3:dated-history`, `ports/p1_index.py:54`). Putting document paths or mutable tags into `entity-profile-v3:dated-history` would force re-embedding every entity profile and couple vectors to mutable tags. Accepted residual: a sole candidate with nearly identical wording (`cosine >= t3_accept`) from another container can still accept at T3 without reaching T4; D22 qualification measures and reports this residual explicitly through production routing.
- **Versions & calibration:** `RECOGNITION_QUESTION_VERSION` advances to `recognition-t4-2026.12b`; `RESOLVER_VERSION` advances to `resolver-2026.12c`. Requires a fresh D22 calibration record in `benchmarks/d167.md` before `t4_match_accept` is set.
- **Audit:** `request.state` is never persisted in `resolution_decisions.features`.

### 5.2 Periodic identity convergence — D166 / D172 / Jev (IN SCOPE)

**Current defect:** `_build_states` (`spine/identity_convergence.py`) builds `sources[]` with only `{claim, document: title, date}`.

**Design:**
- Enrich each entry of `entity_a.sources[]` and `entity_b.sources[]` (still up to `sources_per_entity = 3`, one per leading salient fact) to `{claim, source_kind, title, location, tags, authors, date}` using the shared provenance builder and 2,000-char-per-side budget.
- **Keep cache hits and the merge lock lightweight (`identity_convergence.py:1693`, `2359`):**
  Today, `_build_states()` runs for both cache misses (`to_ask`) and cache hits (`usable`) so `_awaiting_withdrawal` can detect pending archives, and `_merge_pair()` calls `_fact_sources()` while holding the **exclusive identity-epoch lock** (`LOCK_IDENTITY_EXCLUSIVE`). Enriching `_SELECT_FACT_SOURCES` directly with joins to `document_metadata`, `document_people`, and `document_tags` would add multi-table joins to every cache hit and hold the exclusive identity-epoch lock across metadata reads during merges!
  Instead, D174 **splits eligibility checking from provenance hydration**:
  1. Keep the lightweight `_fact_sources` / `_awaiting_withdrawal` query (no metadata/people/tag joins) for cache hits (`usable`) and for `_merge_pair()`'s locked pending-archive check.
  2. Hydrate full document provenance (`document_metadata`, `document_people`, `document_tags`, visible carrying version) in a separate batched query **only for cache-miss pairs in `to_ask`** that passed the pending-archive check and are about to be sent to Jev.
- **Versions & declared paid re-key:**
  - `IDENTITY_STATE_RENDERER_VERSION`: `identity-state-2026.11b` → `identity-state-2026.12a` (changes `state_fingerprint()`).
  - `IDENTITY_PAIR_QUESTION_VERSION`: `identity-pair-2026.11a` → `identity-pair-2026.12a`.
  - `IDENTITY_CONVERGENCE_VERSION`: `identity-convergence-2026.12b` → `identity-convergence-2026.12c`.
  - Setup reseeds every profiled root once and every nominated pair is **re-asked once** under the provenance-bearing state and question (never silently reusing pre-D174 blind verdicts).
- **Calibration:** Requires a fresh D22 calibration record in `benchmarks/d166.md`.

### 5.3 Fact and observation adjudication — D118 / D121 / D126 (IN SCOPE)

**Current defect:** `project_concise_inputs` (`core/concise_adjudication.py:477`) builds `"sources": [{"handle": handle} for handle in sources]` — bare handles `S1`, `S2`, … with no metadata.

**Design:**
- `application_snapshot()` (`spine/fact_application_inputs.py`) loads bounded provenance for each distinct `doc_id` in the snapshot's `claims` in one batched SQL query, **strictly filtering `documents.deleted_at IS NULL` and `document_versions.deleted_at IS NULL`**:
  - **Tombstoned lineage** (`documents.deleted_at IS NOT NULL`, e.g. a withdrawn claim on a shared fact between D159 hide and sweep): emits bare `{"handle": "S<n>"}` with zero metadata fields (never falling back to `documents.current_version_id`).
  - **Live lineage** (`documents.deleted_at IS NULL`) — **multi-version & unresolved-carrier consensus rule:** lineage-level fields (`source_kind`, and non-empty `tags`) are eligible for emission subject to the aggregate provenance budget, while version-level fields (`title`, `location`, `authors`) require complete carrier consensus across all claims attached to that `doc_id` in the snapshot:
    - If **any** attached claim lacks an eligible live carrier (including when zero attached claims resolve to one, or an uncopied claim from an independently tombstoned V1 sits beside a claim carried by live V2), **omit all version-level fields** (`title`, `location`, `authors`) on that `S`-handle while keeping lineage-level fields eligible for emission subject to the aggregate budget.
    - If all attached claims resolve to live carrying versions but their resolved values disagree on a version-level field, omit that conflicting field rather than attributing one version's author or path to older claims.
- `project_concise_inputs()` attaches `{source_kind, title, location, tags, authors}` (respecting the 8,000-char aggregate budget, incoming assertion's source prioritized first) onto each `S`-handle in `presentation["sources"]`, once per document.
- **Attempt-only versioning (critical operational safety):**
  `adjudicator_version` is part of the durable `fact_applications` application key (`fact_applications.py:641`, `fact_adjudication.py:712`), and `active_flush_version()` gates queued `AdjudicateObservationsHandler` work (`workers/e3.py:598`). Bumping `RELATION_APPLICATION_VERSION*`, `OBSERVATION_APPLICATION_VERSION*`, or `active_flush_version()` would:
  - cause later versions carrying reused `claim_id`s (whose normalization receipts already exist) to miss the fact registration barrier looking for the new `adjudicator_version` (or restage duplicate applications for the same assertion),
  - cause workers to fail already-queued flush jobs with `NonRetryableHandlerError`, and
  - cause already-admitted pending heads to fail `prepare()`'s version check!
  Instead, D174 keeps `RELATION_APPLICATION_VERSION`, `OBSERVATION_APPLICATION_VERSION`, `RELATION_APPLICATION_VERSION_JEV`, `OBSERVATION_APPLICATION_VERSION_JEV`, and `active_flush_version()` **unchanged**, and versions **only the attempt contract** already hashed by `snapshot_hash()` (`fact_applications.py:625`):
  - `PROMPT_RENDERER_VERSION`: `concise-handles-2` → `concise-handles-3`
  - `JEV_ADJUDICATOR_VERSION`: `jev-adjudicator-2026.09a:choice-match-3` → `jev-adjudicator-2026.12a:choice-match-4`
  - Prompt question identity: `fact-prompt-v1` → `fact-prompt-v2`
  Because `snapshot_hash()` hashes `{"renderer_version": f"{PROMPT_RENDERER_VERSION}:{engine}:{question_identity}", "snapshot": ...}`:
  - Applied receipts (`applied_at IS NOT NULL`) remain 100% valid and reusable with no schema migration or receipt re-keying (relying on quiescent worker replacement);
  - Queued flush work and admitted pending heads drain normally without stranding;
  - Any in-flight unapplied attempt prepared under `concise-handles-2` has a mismatched `input_hash`, so `prepare()` re-prepares it under `concise-handles-3` and `apply()` rejects any stale pre-cut reply cleanly via CAS! Both `prepare()` and `apply()` compute `snapshot_hash()` over the **budgeted** provenance projection (so tag edits leave `input_hash` unchanged whenever the entire final budgeted provenance projection is unchanged, such as description-only edits).
  - **Worker cutover:** D174 requires **quiescent worker replacement** at rollout (stop old fact workers before starting new ones); if old and new workers briefly overlap on one head, CAS protects committed facts while repeated attempt replacement (`prepare()` / publish loss retry) can occur until only one worker version remains, without corrupting facts or (below the work ledger's existing `smallint` ceiling `max_attempts = 32767`) stranding the head.
  - **Per-delivery hash-driven retry cap:** `FactAdjudicator.drain()` (`fact_adjudication.py:310,892`) currently loops without a per-head hash-driven retry cap; D174 caps consecutive hash-driven retries — covering **both** hash-driven publication losses (retries before reaching `apply()`) and `apply()` `input_hash` mismatches — at **3 per head per delivery**, deferring via `defer_fact_stream` (`work_ledger.py:1111`, preserving attempt identity and retry allowance on ordinary deliveries — including the final ordinary delivery — up to the work ledger's existing `smallint` ceiling `max_attempts = 32767`, `work_ledger.py:2810`; at `attempts = max_attempts = 32767` the row cannot be claimed again because `attempts < max_attempts`, an existing ledger-wide deferral boundary outside D174).
- **Erasure:** Every `doc_id` in `snapshot["sources"]` has at least one `claim_id` in `fact_applications.input_claim_ids`, so D159 forget's `_CLEAR_APPLICATION_INPUTS` scrubs `prepared`/`decision`/`attempt_id`/`input_hash` automatically, and the `deleted_at IS NULL` filter blocks hidden sources from entering new attempts during the hide-to-sweep interval.

### 5.4 Claim extraction — E2 (DELIBERATE NON-GOAL / OUT OF SCOPE)

Extending E2's `_header_text` (`workers/e2.py:1841`) with `source_path`, `source_ref`, `tags`, or `authors` is rejected as a deliberate architectural boundary (not a deferred phase):

1. **Tags in E2 violate D56 and D156:** Putting mutable tags into `_undated_header_facts` makes every tag edit/rename re-extract entire documents; leaving them out of the hash breaks determinism and allows grounding on unkeyed strings.
2. **`source_path` / `source_ref` in E2 triggers a deployment-wide D56/D140 reuse cliff:** Changing `_undated_header_facts` (`workers/e1.py:1029`) and `E2_EXTRACTOR_VERSION` invalidates `extraction_input_hash` and `reuse_identity_hash`, forcing full LLM re-extraction on the next version of every document and hitting `CLAUDE.md` Rule 4 Known Gap #5 (unchanged chunks lose inherited `text_origin_at`).
3. **D32 grounding union pollution:** `_source_grounding_elements` (`workers/e2.py:1678`) includes `_header_text`, so connector keys (`repo-a:design/decisions.md` or opaque IDs) would enter Layer-2 grounding and leak into `claim_text`.
4. **`authors` already has a typed D80 path:** `_LOCATION_ELEMENT_KINDS` (`workers/e2.py:1711`) already supports `author`, `channel`, and `thread` elements with `source`/`connector` provenance.
5. **Downstream provenance solves the root problem cleanly** without re-extraction cost or synthetic prefixes in `claim_text`.

---

## 6. Prompt semantics: container scope vs within-project paths and `kind` tags

A naive prompt rule saying *"different paths or different tags are strong negative evidence against identity"* would cause **false splits** inside a single project: for example, `repo-a:design/api.md` (tagged `project:repo-a`, `kind:design`) and `repo-a:infra/runbook.md` (tagged `project:repo-a`, `kind:infra`) have different file paths and different `kind:*` tags yet both describe the **same** local service `API`!

Therefore, T4 and D166 instructions draw a precise distinction:
- **Distinct containers/projects/workspaces** (indicated by distinct project/repository tags or distinct repository/workspace roots in `location`) weigh **against** identity for local or project-scoped names (`D12`, `API`, `worker`, `billing`).
- **Different files, folders, document kinds (`kind:*`), or authors within the same project or repository** are **compatible** with identity and do not weigh against it.
- **Cross-project shared referents** (people, external organizations, shared tools, or explicitly cross-referenced items) may still be the same across different containers when specific identifying facts agree.
- **Shared provenance** (same repository, folder, or tag) is context only, **never** proof of identity on its own.

---

## 7. Cache keys, tag mutability (D156), and verdict reuse

### Amending D156 narrowly

D156 §3.4 originally stated: *"Tags never reach processing... Tagging a document cannot change a claim extracted from it, an entity it mentions, or a fact it supports."*

D174 amends that boundary cleanly:
- **Preserved (D56):** Tags never enter E0 conversion, E1 chunking/packing, D80 location headers, `embedding_text_hash`, `extraction_input_hash`, `reuse_identity_hash`, the D122 Claimify window, `entity-profile-v3:dated-history`, or D166's `decision_state_hash`. Tag writes (`update_document_tags`, `update_tag`, `delete_tag`) never create a document version, enqueue **zero** background jobs, and never re-run completed recognitions, cached D166 pair verdicts, or already-applied facts.
- **Amended:** When T4 recognition, D166 identity convergence (on a cache miss), or fact adjudication runs, it reads each source lineage's current tag names as bounded provenance context.
- **Exact in-flight cutoff for fact adjudication:** Under D118's lock posture (no lock held across inference), both `prepare()` and `apply()` compute `snapshot_hash()` over the **budgeted** provenance projection, and the cutoff is that provenance read inside `apply()`'s final locked `application_snapshot()` (`fact_adjudication.py:877`). A tag write visible before that read that changes the final budgeted provenance projection on an unapplied in-flight attempt triggers a hash-driven retry (capped at **3 consecutive retries per head per delivery** across both publish losses and `apply()` hash mismatches, deferring via `defer_fact_stream` on ordinary deliveries including the final ordinary delivery, up to the ledger's existing `smallint` ceiling `max_attempts = 32767`). Tag edits leave `input_hash` unchanged whenever the entire final budgeted provenance projection is unchanged (for example, description-only edits), and tag writes committed after `apply()` commits leave settled facts untouched.

### Why tag mutations do NOT invalidate cached `identity_pair_verdicts`

Keeping `sources[]` provenance outside `decision_state_hash` preserves D166 §6 ("no state is rebuilt to check a verdict") and D156's zero-queue tag writes. Note an important precision about reseeds: **a reseed with the same verdict key (`state_fingerprint`, `question_version`, `jev_release`) still reuses cached verdicts.** Therefore, post-hoc tag edits reach Jev for an already-decided pair only on a **cache miss** (when either root's published profile, closure alias digest, or linking facts change, or when the verdict key itself changes or forget clears the verdict row). Callers that need immediate correction after a post-hoc retag can use explicit `merge`, `keep_apart`, or `unmerge` decisions.

### D134 same-byte rename behavior (accurate boundary)

Under D134, re-ingesting identical bytes under a new `file_name`, `title`, or `source_path` appends a row to `document_names` and does **not** mutate `document_metadata` or `documents.title`. Because D174 reads `document_metadata` and `documents` (not `document_names`), a same-byte metadata-only rename stays **invisible even on a fresh ask**, until a new version (changed bytes or a new `version_key`) creates a new `document_metadata` row.

---

## 8. Prompt-injection threat model, calibration, and verification requirements

### Prompt-injection defenses

Every surfaced provenance string (`title`, `location`, `source_kind`, `tags`, `authors`) is untrusted input:
1. **Explicit data-not-instructions framing** in T4, D166, Jev fact adjudication, and generative prompt fact adjudication.
2. **Closed outputs:** categorical `Choice` distributions (T4, D166, Jev facts) or closed typed-handle validation (prompt facts) never execute instructions or copy metadata into authoritative IDs.
3. **Strict sanitization and aggregate budgets:** URL credential/query/fragment stripping, control-character collapsing, per-field caps, and aggregate per-request character budgets (4,000 / 4,000 / 8,000 chars) with deterministic trimming that never drops evidence membership.
4. **Content-free provider diagnostics (§4.3)** prevent echoed metadata from persisting in `processing_state.last_error` or logs.

### Calibration and verification requirements (D22)

1. **T4 recognition calibration (`benchmarks/d167.md`):**
   - Extend the D22 suite with optional `mention_source` and candidate `sources` metadata and four mandatory provenance strata:
     1. **Same-container, different-file/path/kind positives:** same local referent (`API`, `D12`, `worker`) across e.g. `repo-a:design/api.md` (`project:repo-a`, `kind:design`) and `repo-a:infra/runbook.md` (`project:repo-a`, `kind:infra`).
     2. **Cross-container same-name hard negatives:** distinct local referents (`D12`, `API`, `worker`) across distinct containers (`repo-a:design/decisions.md` + `project:repo-a` vs `repo-b:design/decisions.md` + `project:repo-b`), **measured through production routing** (including T3; because same-lemma negatives are hard canaries in D22 calibration, any measured cross-container T3 bypass fails D22's pooled zero-canary gate and **blocks release** of D174's T4 threshold until T3 is adjusted or D22's pooled gate itself is amended by a reviewed design decision).
     3. **Cross-container same-referent positives:** shared people, external organizations, or shared tools across distinct containers.
     4. **Same-container same-name hard negatives:** two distinct referents sharing a name inside the same project/repository.
   - Re-select `t4_match_accept` on `recognition-t4-2026.12b` with pinned `jev-1.14` under the Wilson 95% lower bound ≥ 0.97 and zero hard-canary false match rule.
2. **D166 identity convergence calibration (`benchmarks/d166.md`):**
   - Extend the D166 fixture with the same four provenance strata and re-run calibration on `identity-pair-2026.12a` + `identity-state-2026.12a` with pinned `jev-1.14`.
3. **Fact adjudication & security verification:**
   - Hide-to-sweep tests: (a) a new attempt on a surviving document during D159 hide-to-sweep emits bare `{"handle": "S<n>"}` with no metadata for the hidden source; (b) a late reply to an earlier mixed-source attempt fails `apply()` revalidation.
   - Multi-version & unresolved-carrier lineage test: when a snapshot spans two live carrying versions of one `doc_id` with conflicting `source_path`/`authors`/`title`, conflicting version-level fields are omitted; when any attached claim for that `doc_id` lacks an eligible live carrier (e.g. uncopied claim from tombstoned V1 beside live V2), all version-level fields are omitted while `source_kind` and `tags` stay.
   - Rollout & retry-cap tests: pending `fact_applications`, queued flush units, and reused `claim_id`s across versions succeed without stranding under unchanged `adjudicator_version` / `active_flush_version()`; overlapping old/new workers recover cleanly via `defer_fact_stream` (including on the final ordinary delivery below the ledger's `smallint` ceiling `32767` without dead-lettering) from repeated attempt replacement without corrupting facts or stranding the head; flapping tag writes hit the 3-retry per-delivery cap (covering both publish losses and `apply()` mismatches) and defer cleanly via `defer_fact_stream` even on the final ordinary delivery.
   - URL sanitization test: `https://user:secret@host/path/doc.md?sig=xyz#top` renders as `https://host/path/doc.md`, and scheme-relative `//files.example.test/doc.md?sig=marker` renders as `//files.example.test/doc.md`.
   - Content-free diagnostic test: both HTTP error bodies and invalid HTTP 200 answers echoing a synthetic marker from document B on both Jev and prompt engines — with OpenRouter debug capture explicitly enabled, exercising both `_capture_invalid_completion` on invalid completion content and `_capture_accounting_failure` on unrecoverable usage accounting separately — produce exception text, logs, `processing_state.last_error`, and capture directory containing zero occurrences of that marker, while `jev_model_unknown` classification remains intact.
   - Max-size & prompt-injection stress tests: maximum-size metadata across max sources (including T4 at `blocking_limit = 21`) plus instruction-like strings through both Jev and prompt engines stay strictly within the aggregate provenance budgets and preserve complete candidate/claim/source handle membership.
4. **LoCoMo benchmark protocol identity:**
   - Full-v49 pins `resolver-2026.12b`, `identity-convergence-2026.12b`, `concise-handles-2`, and the `adjudicate_observations` flush component (`benchmarks/locomo/protocol.py:50,133`). D174's new versions (`resolver-2026.12c`, `recognition-t4-2026.12b`, `identity-convergence-2026.12c`, `identity-pair-2026.12a`, `identity-state-2026.12a`, `concise-handles-3`, `jev-adjudicator-2026.12a:choice-match-4`, `fact-prompt-v2`) define a new protocol identity rather than altering Full-v49.
