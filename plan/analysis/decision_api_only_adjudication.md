# Analysis: Decision-API-only adjudication (D175)

**Date:** 2026-12-08  
**Audited revision:** `origin/main` at `cf9e73b2a` (includes D174 `#797`).  
**Related binding designs:** [System One fact adjudication](../designs/jev_adjudication_design.md), [concise adjudication inputs](../designs/concise_adjudication_inputs_design.md), [mutable fact windows](../designs/mutable_fact_windows_design.md), [processing prompt clarity](../designs/processing_prompt_clarity_design.md), [effective time and section references](../designs/effective_time_and_section_references_design.md), [entity identity and retrieval](../designs/entity_identity_and_retrieval_design.md), [LoCoMo benchmark](../designs/locomo_benchmark_design.md), [observations](../designs/observations_design.md).  
**Decision:** [D175](../../decisions.md#d175-decision-api-only-adjudication).

---

## 1. Problem

RememberStack already moved all three model-decided classification stages onto the Decision API (`SystemOnePort`, powered by TypeSafe's Jev with an optional `openai_decisions` availability backup for fact adjudication):

- **T4 entity recognition** (D167): Jev only, no generative fallback; `REMEMBERSTACK_OBS_SMALL_MODEL` already deleted.
- **Periodic entity identity convergence** (D166/D172): Jev only, no generative fallback.
- **Fact and observation adjudication** (D126): Jev became the default engine on 2026-11-25, and both the hosted service and LoCoMo Full-v49 (and the published 94.09% Nov 16, 2026 run) ran Jev exclusively with `fallback_to_prompt=false`.

Despite that, two legacy generative LLM decision paths still live in the codebase on `cf9e73b2a`:

1. **`FactAdjudicator`'s generative prompt engine and `fallback_to_prompt` path** (`src/rememberstack/spine/fact_adjudication.py`, `src/rememberstack/profiles/selfhost.py`, `src/rememberstack/core/concise_adjudication.py`, `compose.yaml`, `src/tests/conftest.py`).
2. **Retired `ObservationAdjudicator`** (`src/rememberstack/spine/observation_adjudication.py`) and its sole non-test caller `src/rememberstack/eval/contradiction.py` (whose write methods already raise `RuntimeError`, leaving only a legacy generative small/frontier LLM pair ladder), plus its dead companion types (`ObservationOutcome`, `ObservationVerdict`) and orphaned `RankEmbedCache` (`src/rememberstack/spine/rank_embed_cache.py`).

Keeping those dormant generative paths imposes real ongoing cost before launch:

- **Multiplied design and security surface:** D174 had to specify a second prompt version (`fact-prompt-v2`), dual-engine `snapshot_hash()` branches, dual-engine ZDR validation for `fallback_to_prompt`, and raw-completion capture suppression in `adapters/openrouter.py` solely because fact adjudication still supported a generative `ModelProviderPort` path.
- **Test divergence:** `src/tests/conftest.py` (`pin_prompt_fact_engine`) still forces the entire fake-provider test suite onto the retired `"prompt"` engine instead of exercising the actual Decision API path.
- **Configuration confusion:** `compose.yaml` and `FactAdjudicationSettings` still expose `REMEMBERSTACK_FACT_MODEL`, `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE`, and `REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT` (plus an orphaned unused `TypeSafeSettings.fallback_to_prompt` in `adapters/typesafe.py:66`) even though production runs Decision API exclusively.

Because RememberStack is pre-launch, outright deletion with zero deprecation shims or compatibility flags is cleaner and safer than carrying dead fallback machinery forward.

---

## 2. Kept vs. removed inventory

### 2.1 Kept (untouched or explicitly retained)

| Component | Location | Role |
| :--- | :--- | :--- |
| Decision API port | `src/rememberstack/ports/systemone.py` (`SystemOnePort`) | Sole adjudication inference port (`evaluate`). |
| Primary System One adapter | `src/rememberstack/adapters/typesafe.py` (`TypeSafeSystemOneClient`, `TypeSafeSettings` minus unused `fallback_to_prompt`) | Jev via OpenRouter `/systemone` (default, ZDR-capable) or direct TypeSafe API. |
| Decision API availability backup | `src/rememberstack/adapters/openai_decisions.py` (`OpenAIDecisionsClient`, `OpenAIDecisionsSettings`) & `src/rememberstack/adapters/systemone.py` (`AvailabilityFallbackSystemOne`, `validate_systemone_routing`, `build_systemone_provider`) | Opt-in (`REMEMBERSTACK_TYPESAFE_BACKUP=openai_decisions`) Decision API backup for fact adjudication only; never used for T4 recognition or D166 convergence. |
| Concise snapshot projector & decision translator | `src/rememberstack/core/concise_adjudication.py` (`project_concise_inputs`, `AttemptMapping`, `PROMPT_RENDERER_VERSION`, `translate_prompt_decision`) & `src/rememberstack/model/concise_adjudication.py` (`PromptFactDecision`, `PromptNewFact`, `PromptGroundedWindow`) | Builds the compact System One `state` and validates/translates System One's choices into `FactApplicationDecision`. `FactWindowReviewer` also uses `PromptGroundedWindow`. |
| Non-decision generative LLM stages | E0 (structure fallback, skeleton check, section roles, summaries, vision/image description), E2 (Selection & Claimify), E3 normalization (`NormalizeRelationsHandler`), query answering, knowledge compilation | Freeform extraction, normalization, and synthesis stages — not closed-choice decisions. |
| D140 §8.2 post-hoc window review | `src/rememberstack/spine/fact_window_review.py` (`FactWindowReviewer`, `PipelineStage.REVIEW_FACT_WINDOWS`) | Synthesizes arbitrary canonical UTC `FactWindow` bounds when declared in-force periods change after fact creation; stays generative on `ModelProviderPort` (see §4.2). |
| PostgreSQL audit & application tables | `observation_adjudications`, `relation_adjudications`, `fact_applications`, `fact_window_review_attempts` | Live append-only audit transcripts and durable application state written by `FactAdjudicator`, `FactWindowReviewer`, `LifecycleCatalog`, and `ReviewQueue`; **zero schema migrations**. |
| Follow-up stage shell | `src/rememberstack/spine/supersession.py` (`SupersessionAdjudicator`, `ADJUDICATOR_VERSION = "fact-followup-2026.09:mutable-window-1"`) | Still wired into `PipelineStage.ADJUDICATE_SUPERSESSION` (`AdjudicateSupersessionHandler`) for profile-refresh/lifecycle follow-up and pinned in `_expected_components()` / Full-v49. Makes zero LLM calls (`adjudicate_new_relation` already raises `RuntimeError`). Explicitly out of scope for D175. |

### 2.2 Removed (pre-launch outright deletion)

| Item | Location(s) | Audited callers & replacement |
| :--- | :--- | :--- |
| Generative fact prompt & renderer | `src/rememberstack/spine/fact_adjudication.py`: `_FACT_PROMPT`, `_IN_FORCE_GUIDANCE`, `render_fact_prompt()`, `_adjudicate_prompt()` | Called only by `FactAdjudicator.drain()` when `engine="prompt"`, by `_adjudicate_jev()` when `fallback_to_prompt=True`, and by `src/tests/core/test_period_adjudication.py`. Delete all; remove prompt-rendering tests from `test_period_adjudication.py` (keep D140 period tests for `_jev_new_fact` / `FactWindowReviewer`). |
| Prompt translator retry note | `src/rememberstack/core/concise_adjudication.py:617-655` (`translator_rejection_note`) | Sole production caller is `FactAdjudicator._adjudicate_prompt()` (line 401); tested in `src/tests/core/test_concise_adjudication.py`. Delete function and its unit tests. |
| `FactAdjudicationSettings` prompt/engine fields | `src/rememberstack/spine/fact_adjudication.py:248-270`: `model` (`REMEMBERSTACK_FACT_MODEL`), `engine` (`REMEMBERSTACK_FACT_ADJUDICATION_ENGINE`, `REMEMBERSTACK_FACT_ENGINE`), `fallback_to_prompt` (`REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT`, `REMEMBERSTACK_TYPESAFE_FALLBACK_TO_PROMPT`) | `FactAdjudicationSettings` keeps only `confidence_floor: float = Field(default=0.75, ge=0.0, le=1.0)` with `env_prefix="REMEMBERSTACK_FACT_"`, `extra="ignore"`. |
| Orphaned `TypeSafeSettings.fallback_to_prompt` | `src/rememberstack/adapters/typesafe.py:66` | Zero runtime callers anywhere in `src/`. Delete field. |
| `FactAdjudicator` `ModelProviderPort` & `fallback_to_prompt` branch | `src/rememberstack/spine/fact_adjudication.py`: `model_provider` param, `self._provider`, lines 519-541 | `FactAdjudicator.__init__` drops `model_provider` and requires `systemone_provider: SystemOnePort` (fail closed if missing/`None`). `ProviderCallError` propagates directly to the worker boundary for single metering and retry/DLQ. |
| Prompt-mode durable version constants & `engine` parameter | `src/rememberstack/spine/fact_adjudication.py:60-99`, `src/rememberstack/spine/fact_applications.py:618-638`, `src/rememberstack/workers/e3.py:45-84,286,447,600`, `src/rememberstack/spine/work_ledger.py:1574,1625,1690,2151` | Remove prompt strings `RELATION_APPLICATION_VERSION` (`2026.09d:...`) and `OBSERVATION_APPLICATION_VERSION` (`2026.09d:...`), and `"fact-prompt-v1"` / `"fact-prompt-v2"`. Helpers take no `engine` argument (see §3). |
| Profile dual-engine & prompt-fallback ZDR checks | `src/rememberstack/profiles/selfhost.py:1092-1155,2205-2230,2426-2428,2712-2798` | Unconditionally run `validate_systemone_routing` and tariff backup check at profile build; delete prompt-fallback ZDR check (lines 1096-1109) and `_checked_fact_settings()` (lines 1120-1141); `_jev_systemone_provider()` unconditionally returns `SystemOnePort`; `_model_bindings()` unconditionally binds `fact_adjudication = systemone.model` and `systemone_backup*`. |
| Compose env passthroughs | `compose.yaml:111-114` | Remove `REMEMBERSTACK_FACT_MODEL`, `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE`, `REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT`; keep `REMEMBERSTACK_FACT_CONFIDENCE_FLOOR`, `REMEMBERSTACK_TYPESAFE_*`, `REMEMBERSTACK_OPENAI_DECISIONS_*`. |
| Test suite prompt pin | `src/tests/conftest.py:55-71` (`FACT_ENGINE_TEST_PIN`, `pin_prompt_fact_engine`) | Delete autouse prompt pin; migrate fake-provider tests to fake `SystemOnePort` / transport doubles. |
| Retired `ObservationAdjudicator` | `src/rememberstack/spine/observation_adjudication.py`, `src/rememberstack/spine/__init__.py:35-36,79-80` | Delete module and remove `ObservationAdjudicator` / `OBSERVATION_ADJUDICATOR_VERSION` exports. Every write method already raised `RuntimeError`. |
| Legacy contradiction eval suite | `src/rememberstack/eval/contradiction.py`, `src/rememberstack/eval/__init__.py:21-24,43-44,48,52,71-78,85-88,98-101` | Sole non-test caller of `ObservationAdjudicator.judge_statements()`. Delete module and lazy exports. Delete legacy diagnostic test (`test_legacy_contradiction_diagnostic_records_and_rejects_missed_conflicts`) from `src/tests/spine/test_observation_adjudication.py` while keeping the two live D118 `WriterCase` tests in that file. |
| Dead `_date_text` helper test | `src/tests/spine/test_canonical_bounds_sql.py:184-196` (`test_prompt_dates_render_the_utc_calendar_day`) | `_date_text` was a private helper called solely by `_render_said_on` / `_render_about` for `ObservationAdjudicator._VERDICT_PROMPT`. Live code renders UTC ISO timestamps via `core/concise_adjudication.py:_jsonable()` and `spine/fact_applications.py:canonical_json()`. Delete the dead helper's unit test; keep all SQL `canonical_bounds` tests (lines 1-181). |
| Dead observation verdict models | `src/rememberstack/model/adjudication.py:65-82` (`ObservationOutcome`, `ObservationVerdict`), `src/rememberstack/model/__init__.py:3-4,569-570` | Used only by `observation_adjudication.py`, `eval/contradiction.py`, and stale fake-provider test dict entries. Delete models and stale test-double entries. |
| Orphaned `RankEmbedCache` | `src/rememberstack/spine/rank_embed_cache.py`, `src/tests/spine/test_rank_embed_cache.py` | Only production import was `observation_adjudication.py:25` (immediately discarded via `del rank_embed_cache`). Delete module and unit test; reduce `plan/designs/observation_rank_embedding_cache_design.md` to a short successor pointer. |

---

## 3. Verified compatibility of durable keys and `snapshot_hash()`

All durable keys and in-flight Jev fingerprints remain **100% byte-identical** with zero schema migration:

1. **Durable adjudicator versions (`fact_applications.adjudicator_version`):**
   - Production (hosted service and LoCoMo Full-v49) already stores:
     - `RELATION_APPLICATION_VERSION_JEV = "relation-adjudicator-2026.09a:jev-choice-match-3"`
     - `OBSERVATION_APPLICATION_VERSION_JEV = "obs-adjudicator-2026.09a:jev-choice-match-3"`
   - Deleting the prompt-mode constants (`"relation-adjudicator-2026.09d:..."`, `"obs-adjudicator-2026.09d:..."`) leaves both Jev constants unchanged. `active_adjudicator_versions()` takes no `engine` parameter and returns `(RELATION_APPLICATION_VERSION_JEV, OBSERVATION_APPLICATION_VERSION_JEV)`.
2. **Flush component version (`active_flush_version()` / `FACT_FLUSH_VERSION` / `OBS_FLUSH_VERSION`):**
   - Currently `FACT_FLUSH_VERSION` in `fact_adjudication.py:76-79` (re-exported as `OBS_FLUSH_VERSION` in `workers/e3.py:84`) still concatenated the *prompt* constants, whereas every live call site (`selfhost._expected_components()`, `workers/e3.py`, `work_ledger.py`, `fact_applications.py`) called `active_flush_version("jev")`.
   - Under D175, `FACT_FLUSH_VERSION` (and `OBS_FLUSH_VERSION`) and `active_flush_version()` (now taking no `engine` parameter) all resolve to the single Jev flush string:
     ```text
     e3-obs-flush:entity-fanout-1:{FACT_NORMALIZER_VERSION}:relation-adjudicator-2026.09a:jev-choice-match-3:obs-adjudicator-2026.09a:jev-choice-match-3
     ```
   - Every queued `obs_flush_entity_units` / `processing_state` flush row, applied receipt for reused claims, and admitted pending head stays 100% compatible.
   - Pre-launch, neither the hosted service nor LoCoMo Full-v49 ran prompt mode, so no production prompt-mode `fact_applications` rows exist. Any hypothetical abandoned unapplied prompt-mode row in a developer store is simply ignored by `admit_head(..., adjudicator_versions=(RELATION_APPLICATION_VERSION_JEV, OBSERVATION_APPLICATION_VERSION_JEV))`; no migration or cleanup query is needed.
3. **Attempt fingerprint (`snapshot_hash()` in `src/rememberstack/spine/fact_applications.py:618-638`):**
   - Currently, for Jev, `snapshot_hash()` computes:
     `renderer_version = f"{PROMPT_RENDERER_VERSION}:jev:{question_identity}"`
   - Removing the `engine` parameter and the legacy `if engine == "prompt" and question_identity == "fact-prompt-v1"` branch while retaining `renderer_version = f"{PROMPT_RENDERER_VERSION}:jev:{question_identity}"` (defaulting `question_identity` to `JEV_ADJUDICATOR_VERSION`) keeps every Jev attempt fingerprint byte-identical before D174 (`concise-handles-2:jev:jev-adjudicator-2026.09a:choice-match-3`) and under D174 (`concise-handles-3:jev:jev-adjudicator-2026.12a:choice-match-4`).

---

## 4. Subtle contracts verified against `origin/main`

### 4.1 Metering, readiness bindings, and `provider_dispatch_profile` (D170)

- **Metering:** `FactAdjudicator` records calls exclusively on `tier="fact_adjudication_jev"` with `call_key=f"{base_receipt_key}:jev"` (preserving the `:jev` namespace suffix for receipt stability). Removing `fallback_to_prompt` deletes `FactAdjudicator`'s internal `f"{jev_receipt_key}:failure"` branch; propagated `ProviderCallError`s carrying usage continue to be metered once by the worker boundary. `OpenAIDecisionsClient` (via `AvailabilityFallbackSystemOne`) continues recording its actual serving model (`openai-decisions/gpt-6-luna`) and billed cost on `tier="fact_adjudication_jev"`.
- **Readiness (`_model_bindings()` in `profiles/selfhost.py:2682-2803`):** Already returns `"fact_adjudication": systemone.model`, `"systemone_backup": systemone.backup`, `"systemone_backup_*"`, and optional `"systemone_route"` when `engine == "jev"`. Removing the `if facts.engine == "jev":` branch leaves readiness bindings **byte-identical** for every Jev deployment.
- **D170 `provider_dispatch_profile` (`profiles/selfhost.py:1735-1778`):** `_provider_dispatch_profile()` hashes the `model_dump(mode="json")` of every composed settings object, including `self._systemone_settings` (`TypeSafeSettings`) and `self._fact_settings` (`FactAdjudicationSettings`). Removing `model`, `engine`, and `fallback_to_prompt` from `FactAdjudicationSettings` and `fallback_to_prompt` from `TypeSafeSettings` **changes the serialized JSON and therefore changes the `provider_dispatch_profile` SHA-256 digest**. Under D170, that is normal for a settings-schema change: hosted control-plane release automation recomputes the pinned digest on engine release, and pre-launch clean deletion takes precedence over preserving obsolete fields to hold an old hash.

### 4.2 D140 §8.2 `FactWindowReviewer` decoupling

Inspection of `src/rememberstack/spine/fact_window_review.py` and `src/rememberstack/profiles/selfhost.py:2126-2136` surfaced an important coupling:

- `FactWindowReviewer` (`PipelineStage.REVIEW_FACT_WINDOWS`, D140 §8.2) reviews one already-formed fact's window when its evidence's declared in-force periods later change. It synthesizes arbitrary canonical UTC `FactWindow` bounds (`valid_from`, `valid_until`, `valid_precision`, `supporting_claims`) via `ModelProviderPort` (`PromptWindowReview`). Because it synthesizes structured date bounds rather than choosing among closed candidates, it is not a Decision API step and stays generative.
- Today `FactWindowReviewer` imports `FactAdjudicationSettings` solely for `self._settings.model` (formerly `REMEMBERSTACK_FACT_MODEL`, default `"openai/gpt-6-luna"`) and `self._settings.confidence_floor` (default `0.75`), metering on `tier="fact_adjudication"`.
- When D175 removes `FactAdjudicationSettings.model`, `FactWindowReviewer` takes `model: str = "openai/gpt-6-luna"` explicitly (wired by `SelfHostProfile` from `E3Settings.model_validate({}).normalize_model`, i.e. `REMEMBERSTACK_E3_NORMALIZE_MODEL`, default `"openai/gpt-6-luna"`) alongside `settings: FactAdjudicationSettings | None = None` for `confidence_floor`.
- This adds zero new environment variables, zero new readiness bindings (`relation_normalization` is already in `_model_bindings()` and `E3Settings` is already hashed in `_provider_dispatch_profile()`), and keeps `FactWindowReviewer`'s `confidence_floor` and `tier="fact_adjudication"` metering intact.

### 4.3 LoCoMo benchmark (`benchmarks/locomo/`)

Verified directly against `benchmarks/locomo/protocol.py`, `benchmarks/locomo/sharding/store_backup.py`, `benchmarks/locomo/sharding/run_shard.sh`, and `src/tests/benchmarks/test_locomo_luna6_profile.py`:

- **Published baseline unaffected:** Both the published **94.09% Nov 16, 2026 LoCoMo run** and **Full-v49** already ran Jev exclusively (`REMEMBERSTACK_FACT_ADJUDICATION_ENGINE=jev`, `REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT=false`, `fact_adjudication=jev-latest`). Nothing those runs relied on is removed.
- **Runtime env handling:** Because `FactAdjudicationSettings` and `TypeSafeSettings` both set `extra="ignore"`, `pydantic-settings` ignores any leftover `REMEMBERSTACK_FACT_MODEL`, `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE`, or `REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT` in a shell environment rather than failing.
- **Full-v49 pin preservation:** `_model_bindings()` and `_expected_components()` remain byte-identical, so Full-v49's `EXPECTED_INGEST_MODEL_BINDINGS`, `EXPECTED_INGEST_COMPONENT_VERSIONS`, and `protocol_fingerprint` do not change under D175.
- **Compose / shard runner / store backup alignment:**
  - Removing `REMEMBERSTACK_FACT_MODEL`, `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE`, and `REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT` from `compose.yaml` means `benchmarks/locomo/sharding/run_shard.sh`'s `frozen_variables` container-attestation check drops those three removed variables so `attest_worker_environment` does not fail on Compose containers that no longer declare them.
  - `benchmarks/locomo/sharding/store_backup.py:46` currently maps `"fact_adjudication": "REMEMBERSTACK_FACT_MODEL"` (a pre-`full-v40` prompt-engine leftover; modern runs with `execution_profile` replay `execution_profile.ingest_environment` directly). Update `MODEL_BINDING_ENVIRONMENT["fact_adjudication"]` to `"REMEMBERSTACK_TYPESAFE_MODEL"` for Jev restores while retaining `--unset` of the three removed legacy variables in `_compose_runtime_command()` for historical-image restore hygiene (matching `LEGACY_ENTITY_RESOLUTION_VARIABLE = "REMEMBERSTACK_OBS_SMALL_MODEL"` after D167).
  - The next LoCoMo protocol identity (qualified with D174+D175) omits the three deleted env vars from `INGEST_ENVIRONMENT` completely.

### 4.4 D174 alignment and OpenRouter raw-completion capture

Verified directly against `src/rememberstack/adapters/typesafe.py`, `src/rememberstack/adapters/openai_decisions.py`, and `src/rememberstack/adapters/openrouter.py`:

- `_capture_invalid_completion` and `_capture_accounting_failure` exist **only** in `OpenRouterModelProvider` (`adapters/openrouter.py:543,572,655,692,979`).
- Neither `TypeSafeSystemOneClient` (`adapters/typesafe.py`) nor `OpenAIDecisionsClient` (`adapters/openai_decisions.py`) ever calls `OpenRouterModelProvider` or writes raw-completion/accounting debug artifacts (`TypeSafeSystemOneClient` imports only `explicit_unbilled_rejection`, `has_wrapped_provider_charge`, and `OpenRouterSettings` from `adapters/openrouter.py` and posts directly via `httpx.Client`).
- Because D175 lands immediately before D174 implementation:
  1. D174 drops `fact-prompt-v2`, dual-engine prompt instructions, and OpenRouter debug-capture suppression requirements from fact adjudication — all three D174 provenance-carrying stages (T4 recognition, D166 convergence, and fact adjudication) run exclusively on `SystemOnePort`.
  2. D174's **content-free provider diagnostics** contract continues to apply in full and now explicitly covers **`TypeSafeSystemOneClient`, `OpenAIDecisionsClient`, `FactAdjudicator`, exception chains, logs, and `processing_state.last_error`**. (`OpenAIDecisionsClient` lines 144-178 already construct content-free status/type messages and fixed-string `__cause__` exceptions; `TypeSafeSystemOneClient` lines 248, 321, 330, 372 and `FactAdjudicator` lines 563, 566, 569, 686 still interpolate raw response/choice text and remain D174's cleanup targets.)

---

## 5. Alternatives considered

1. **Keep `engine="prompt"` and `fallback_to_prompt` behind a deprecation flag.** Rejected: RememberStack is pre-launch, production and benchmarks already run Jev exclusively, and retaining a dormant generative path forces D174 to maintain dual prompts (`fact-prompt-v2`), dual ZDR checks, and OpenRouter debug-capture suppression for an unused code path.
2. **Remove `OpenAIDecisionsClient` / `AvailabilityFallbackSystemOne` as well.** Rejected: `OpenAIDecisionsClient` is a typed Decision API substrate behind `SystemOnePort` (not a generative prompt fallback), already priced and tested for opt-in availability backup during TypeSafe outages on non-ZDR deployments.
3. **Rewrite D140 §8.2 `FactWindowReviewer` onto `SystemOnePort`.** Rejected: `FactWindowReviewer` synthesizes arbitrary canonical UTC start/end timestamps and precisions across up to 40 evidence claims with multi-interval `source_in_force` lists; that is structured generation, not a closed-choice decision. Decoupling it onto `REMEMBERSTACK_E3_NORMALIZE_MODEL` is simpler and keeps D140's contract intact.
4. **Delete `SupersessionAdjudicator` / `PipelineStage.ADJUDICATE_SUPERSESSION` in D175.** Rejected: `AdjudicateSupersessionHandler` currently carries live profile-refresh and lifecycle follow-up work and is pinned in `_expected_components()` and LoCoMo Full-v49; its legacy `adjudicate_new_relation` method already raises `RuntimeError` with zero LLM calls. Retiring that stage shell is an independent cleanup outside D175.
