# LoCoMo full-system benchmark design

Current owner-requested contract, updated 2026-11-11 for complete dialogue context;
the model-profile delivery was tracked in PR #514. Acceptance of a design does not establish a runtime result. See
[implementation analysis](../analysis/locomo-models-and-independent-judging-20261023.md)
and [answer-policy analysis](../analysis/locomo_best_supported_answers_20261109.md)
and [image-input parity analysis](../analysis/locomo_image_input_parity_20261110.md)
and [unpublished-branch audit](../analysis/locomo_unpublished_branch_audit_20261111.md)
and [superseded protocol history](../analysis/locomo-protocol-history-through-v38.md).

> **Amended by D166 (2026-12-02); delivered in slice 6 ([plan](../plans/periodic_identity_convergence.md)).** Identity convergence
> leaves the ingestion stages and becomes a periodic job whose merges change stored
> identity when auto-merge is on. `RS-LoCoMo-Full-v48` (`full-v48`), the protocol
> identity after `full-v47`, runs with auto-merge on and adds the identity
> settlement step in [§5.1](#51-identity-settlement-d166). Contract:
> [periodic identity convergence](periodic_identity_convergence_design.md).
>
> **Amended by D167 (2026-12-06); delivered in WP-R.5 ([plan](../plans/conservative_recognition.md)).**
> `RS-LoCoMo-Full-v49` (`full-v49`) is D167's final protocol identity: Full-v48's
> pins plus the recognition bindings and `document-t0-v2` of [§8.2](#82-d167-recognition-qualification).
>
> **Amended by D171 (2026-12-07).** Full-v49's `resolver_version` pin is
> `resolver-2026.12b`; the protocol name is unchanged
> ([§8.2](#82-d167-recognition-qualification)).
>
> **Amended by D172 (2026-12-08).** Full-v49's identity environment also pins
> `REMEMBERSTACK_IDENTITY_SAME_NAME_MERGE_THRESHOLD=0.6`, the merge bar for two
> entities with the same name; the protocol name is unchanged
> ([§5.1](#51-identity-settlement-d166), [§8.2](#82-d167-recognition-qualification)).
>
> **Amended by D174, D175 and D176 (2026-12-08/09).** `RS-LoCoMo-Full-v50`
> (`full-v50`) pins the provenance-aware Decision API stages, T4-only
> recognition (`resolver-2026.12d`), and OpenRouter System One routing
> (`REMEMBERSTACK_TYPESAFE_ROUTE=openrouter`) in [§8.2](#82-d167-recognition-qualification).

## 1. Acceptance boundary

The adapter is repository tooling around the public `MemoryClient`. Every real
run must satisfy these gates:

- exact dataset and manifests validate locally;
- the stock self-host profile composes all eleven continuous handlers;
- D155 P3 publications for selected versions are complete over the same stores
  the API reads; full reconcile is available as repair. Live-graph readiness and
  committed-edge visibility are verified directly in PostgreSQL;
- readiness is machine-verifiable through the public API;
- the answer agent can use the complete shipped read plane: assured operations,
  direct primitives, open query, P1/live graph, and the published P3 mount;
- all tool calls, responses, model usage, costs, and failures checkpoint;
- pure and synthetic tests pass; and
- the operator supplies explicit execution, isolated-deployment, call-budget,
  and spend acknowledgements.

No provider run follows from accepting a protocol design. Every paid run still
requires explicit authorization for its exact revision, surface, call budget,
and spend ceiling.

## 2. Fixed protocol

```text
protocol                 RS-LoCoMo-Full-v50 (full-v50)
dataset commit           3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376
dataset SHA-256           79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4
categories               1, 2, 3, 4
ingestion LLM            openai/gpt-6-luna, low reasoning, Flex then standard OpenAI
visual-description LLM   openai/gpt-6-luna, low reasoning, Flex then standard OpenAI
OCR                      configured dedicated Mistral OCR lane
adjudication             jev-latest, confidence floor 0.75, Decision-API-only (D175)
answer-agent model       openai/gpt-6-luna, high reasoning, temperature 0
judge model              openai/gpt-6-luna, high reasoning, temperature 0
judge policy             restored branch core-fact semantic CORRECT/WRONG scorer
max tool calls/question  8
max agent calls/question 9
invalid-completion retry 2 additional attempts within the 9-call cap
answer word cap          off
judge repetitions        1
API transport budget     300 seconds
primary metric           judge accuracy
secondary metric         official LoCoMo F1
```

Execution has one current protocol. Superseded keys and their provider/model
branches are removed from preparation and execution; no runtime fallback to a
historical implementation is supplied. Historical run files retain their exact
models, generations, fingerprints and outcomes and may be inspected or
summarized against their own recorded identity without becoming executable.
One exception is stated in [§8.2](#82-d167-recognition-qualification): a
Full-v49 run that settled before D172 is read with the revision that
produced it.

The query-surface hash, prompt/schema hashes, repository revision, manifests,
rendered documents, complete tool-catalog hash and expected component generations
are stored. The execution profile also stores its non-secret ingestion bindings,
worker environment and approved provider order. CI compares every required component
and effective model binding with the composed current engine; a worker generation
change cannot leave a stale executable benchmark pin unnoticed.

### 2.1 Model roles and independent judging

Ingestion LLM work and visual descriptions use low reasoning. Only answering and
judging use high reasoning, set on each request so the ingestion effort map cannot
silently change their setting. Jev is the adjudication engine, not a dormant LLM
model-name label. OpenRouter generation prefers `openai/flex`, with normal
`openai` Luna as the owner-approved fallback. Both `only` and `order` contain
exactly that pair, so no other provider can enter the route. Standard processing
can cost more; recorded provider usage determines the cost. The routing policy
is part of the run identity and cannot be changed under an existing checkpoint.
Transient capacity errors, including explicit uncharged Flex rejections in
HTTP-200 envelopes with gateway code 502, use bounded retries. An admission ID
alone does not imply generated output; responses carrying choices or usage,
and generic ID-bearing errors, are not regenerated by that capacity path.

Answer and judge remain separate roles with separate prompts, schemas, budgets
and accounting even though they use the same model. The canonical semantic
judge uses the historical branch's explicit core-fact acceptance template.
An answer is correct if it identifies or encompasses the reference's core
fact, entity, date or event. Synonyms and additional contextual detail do not
invalidate that core match; a contradiction, fundamentally different
fact/entity/time or missing/Unknown answer is wrong. Calendar and relative
expressions must denote equivalent time; the template introduces no fixed
date-error tolerance. The exact restored template SHA256 is
`72a063630a0b8a916d1e9c2c5f5c592e3cad42baa337004a139cd2eb92ff8900`.
Luna high remains the judge model; historical Sol grades are not relabeled.
Full-v42 records the grader change in its own fingerprint, with old answers
and grades retained unchanged. This policy and the separate Mem0-like sidecar
are identified independently. See
[`locomo_semantic_judge_restoration_20261110.md`](../analysis/locomo_semantic_judge_restoration_20261110.md).
Model or policy changes alone do not establish a score gain.

The optional `benchmarks.locomo.mem0_style_judge` reads saved answers and
produces separate results. `--run` identifies the retained run/dataset/manifest;
optional `--answers` identifies a saved retrieval-ablation execution. Its outer
and nested state fingerprints must equal the execution fingerprint, and the
execution's source fingerprint must equal the retained run's fingerprint.
Selected items must be unique members of that source manifest and belong to
the declared sample. Executing requires a complete declared answer set; dry
runs can report missing answers without model calls. Classic saved `run/state.json`
remains an input layout when `--answers` is omitted. Full trace classes are not
required to read either layout. `--judge-model` configures the grading model,
with HIGH reasoning always set; the Pro comparison uses Luna Pro for both
judges. Flex-first and normal-OpenAI fallback routing are pinned in the identity.
Its identity pins the source run/state hashes, selected items, category-three
reference preprocessing, prompt/schema hashes, model/effort/routing and optional
source-evidence mode. It does not change canonical answers or grades or invoke
retrieval or ingestion. The permissive policy accepts one correct list item,
fourteen-day date differences and fifty-percent duration differences. Evidence
mode supplies reference-turn text/dates to the judge and can only increase
acceptance; image pixels are not implicitly available. Alternate-policy scores
must be reported separately with those differences disclosed.

Sidecar execution requires an explicit execution flag and call/reported-cost
ceilings. Each attempted call has a durable in-flight marker followed by its
terminal result and usage. An uncertain or unaccounted paid attempt requires
reconciliation and must not be automatically repeated. Changed input snapshots
or policies require a new output identity. Output must overlap neither source
directory in either direction. A source change during execution stops completed
summary publication while retaining billed outcomes. Missing source answers, failed source
attempts, failed judgments and successful labels remain distinguishable.

### 2.2 Provenance: the serving image, not the checkout

`repository_revision` is read with `git rev-parse HEAD` in the directory the CLI
runs from. The work, however, is done by containers, and Compose resolves a
**published image unless explicitly told to build** — so a checkout at one commit
can drive an engine built from another. Observed 2026-07-25 on a fresh host: the
file tree was at a development branch while the running engine was the released
`0.1.0` image, which predates the ten-stage pipeline. Eight workers exited
immediately; had they not, the run would have recorded a commit that never
produced its numbers.

The image therefore carries its own source revision. `Dockerfile` accepts a
`REMEMBERSTACK_BUILD_REVISION` build argument and bakes it in, and the self-host
profile reports it — together with its model bindings — from `GET /deployment`,
which needs no version ids and so can be read *before* any work is submitted.

The revision is checked at **both** boundaries, because they answer different
questions. At **ingest** it binds the code that will *process* the corpus; at
**answer** it binds the code that *serves* it. Checking only the latter leaves a
hole: process under the wrong image, fail at answer, rebuild to the prepared
revision without re-ingesting, and the answer stage then passes over data that
other code produced.

An **unstamped image is a hard stop, not a warning**: "unknown" is not evidence of
agreement, and a benchmark that cannot name the code it measured has no claim on
reproducibility (WP-8.6). Build with:

```bash
REMEMBERSTACK_BUILD_REVISION=$(git rev-parse HEAD) docker compose build
```

Released images are stamped by the release workflow with the tag's commit, so a
run against a published release is verifiable in exactly the same way.

### 2.3 Provider preflight before ingestion

Ingest makes no provider calls, so a bad credential stays invisible until the
first pipeline stage needs a model — after documents are uploaded, and then only
as per-stage dead-letters that read like partial progress. This was observed
directly: a run configured with the `.env.example` placeholder key ingested all
nineteen sessions successfully and then failed every model-calling stage with
HTTP 401.

The ingest stage therefore runs a preflight after its authorization guards and
before any upload: one structured chat call on the answer-agent model and one
embedding call on the **deployment's** `chunk_embedding` binding, read from
`GET /deployment` rather than from the CLI host's environment, so the check
covers the model the pipeline will actually use. A probe that returns `ok=false`
fails as loudly as a transport error — reachable is not the same as usable. A
provider-resolved chat model other than the pinned Luna identity also fails.
Each successfully parsed usage record checkpoints immediately and contributes
to the same positive finite run-absolute cost threshold used by answer and
judge; reaching it stops before another probe or an upload. A failure raises
`ProviderPreflightError` and no document is sent. The preflight is
skipped when every session is already ingested, since a full resume has no
upload left to protect. The cost is two trivial calls;
the alternative is discovering the same fact after a full ingest and a retry
budget per stage.

This is benchmark-scoped. The same failure would meet any new self-hoster
following the quickstart, and an engine-side check at `setup` time is a
worthwhile follow-up, but it is deliberately not part of this protocol change.

### 2.4 Provider schema compliance is not guaranteed

Requests set `"strict": true` on a JSON schema, but the provider does not
reliably honour it. Two distinct violations were observed in real runs against
`deepseek/deepseek-v4-flash` through OpenRouter:

- **Out-of-vocabulary enum value.** Selection returned `drop_boilerplate`, which
  is not one of the twelve declared `outcome` values.
- **Schema ignored entirely.** Fact labelling returned the bare sentence
  `Caroline knows about advocacy.` as plain text instead of a JSON object, with
  `finish_reason: stop` — a clean completion that simply did not use the schema.
- **Strict mode enforced only by some providers.** The same request shape is
  accepted by the providers serving the extraction models but rejected with
  HTTP 400 by Azure serving `gpt-4o-mini`, which requires every schema object
  closed (`additionalProperties: false`). A free-form object is therefore
  unrepresentable under strict mode — the reason `AnswerAgentStep` carries tool
  arguments as a JSON-encoded string (v3).
- **String contamination.** At temperature 0, `gpt-4o-mini` was observed
  appending a sentence period inside the `arguments_json` string, after the
  closing brace. The agent loop parses the first complete JSON object and
  records the trailing text on the trace row (§7).
- **2026-07-29 — `z-ai/glm-5.2` cap exhaustion and mitigation.** OpenRouter
  requests sent no `max_tokens`, so production E1/E2 calls exhausted the
  provider default on reasoning: `finish_reason='length'`, `content=null`, and
  `reasoning_present=True`, or truncated JSON (`Unterminated string`), produced
  dead-letters. The adapter now sends a 32,000-token reasoning-plus-content
  budget by default; the provider account cap remains the monetary boundary.

Neither is reproducible on demand: the same fact-label prompt succeeded on 24
consecutive retries after failing once, and three prompt variants each returned
valid JSON 8 times out of 8. The rate has **not** been measured, so no claim is
made about how often it happens.

The consequence for this protocol is that a schema is a request, not a
constraint. Adapters must fail with a diagnosable error rather than a bare
decode failure, and any invariant that matters must be expressible *within* the
schema — which is why Selection's verdict and drop reason were collapsed into a
single enum rather than paired by a validator.

An unusable completion is therefore reported with provider metadata: finish
reasons, whether content was null or blank and its length, reasoning and refusal
flags, an error code, and for non-JSON content a length and digest. Model output
can restate customer material and these strings reach `processing_state.last_error`
and the logs, so the text itself is never included.

Retries do not belong inside the shared adapter because engine workers already
own their work-ledger retry policy. The measured answer-reader failure above is
handled only in the benchmark answer loop, where its two additional attempts
are fingerprinted and charged to the existing agent-call budgets.

Full-v46 inherits the Full-v45 reader, including the PR593 completeness update,
and adds `desc-prompt-v2` image readings. It requires new visual products;
ingested representations can differ. The document-adapter format stays at the
reader-catalog-v45 generation because that wire/rendering format is unchanged.
Full-v47 kept Full-v46's models and reader, attests per-version corpus markers and
frozen ready-folder inventories, and tells the answer agent that the P3 mount is a
live corpus with frozen run inventories. Full-v48 kept all of that, pinned the
current (D163) query surface, and added D166's identity pins and settle step
(§5.1). Full-v49 adds D167's recognition identity (§8.2). Full-v50 pins the
D174 recognition, convergence and adjudication versions and the D175
Decision API environment (adapter generation
`locomo-full-adapter-2026.12-provenance-v50`).

## 3. Ingestion mapping

Each conversation runs in a clean isolated deployment. Each session is one immutable Markdown
document. Every turn is rendered:

```text
[D1:3 | 1:56 pm on 8 May, 2023 | UTC assumed] Caroline: ...
```

Before offline preparation, `prepare-images` resolves source image URLs and runs
the shared `ImageOcrDescriptionConverter`: dedicated Mistral OCR plus Luna visual
description at low reasoning. Both lanes consume actual source pixels. The
operation requires explicit execution and finite conversion-attempt and reported
cost ceilings. Bound preparation concurrency and each image's byte/pixel limits;
never use a question, reference answer or gold evidence to choose images or guide
their description. Dataset captions and queries remain explicitly derived data.
Session summaries and event summaries are never ingested.

### 3.1 Immutable image input and cost provenance

A required image bundle binds every selected source image to sample, session,
turn, speaker, ordinal and URL. It retains original image bytes/hash, MIME,
converter identity, complete typed conversion output (including origin/source
map and derived assets), requested model/effort/routing and actual component and
usage records. The ordinary renderer inserts its OCR and visual reading below
the owning dialogue turn, labeled as derived image content rather than a quote
from the speaker. Observation and interpretation labels are preserved. The
session is then ingested through ordinary E0 as Markdown; its passthrough ranges
must not be described as native image-origin ranges. The converter's original
typed provenance remains in the image bundle for inspection.

Offline `prepare --images <bundle>` validates complete source-reference coverage,
hashes and the current image profile, copies the immutable input into its run,
and fingerprints the image index as well as the rendered documents. It makes
no provider call. Resume revalidates those same frozen files without consulting
an ambient cache or refetching a URL. Changing an image, conversion identity or
reading requires a new prepared run and fresh ingestion. It does not relabel an
old checkpoint. Historical reads validate saved manifests and file hashes
without retaining an executable old renderer.

Missing/corrupt bundle files or failed required conversion lanes stop preparation.
Remote originals can be permanently inaccessible in this fixed dataset. An
explicit allow-unavailable policy may retain a typed fetch/format failure and
display that unavailability beside the labeled dataset caption; it must report
converted and unavailable counts. It never treats a missing conversion cache
entry as proof of remote unavailability. Unexpected provider/accounting failures
remain errors regardless of that policy.

A separate persistent preparation cache holds original bytes, content-addressed
readings and the native independent lane checkpoints. The paid-work identity is
image bytes plus the shared lane configuration, not turn ordinals or model
output. Unchanged images reuse paid results, including OCR when only vision
changes; different images cannot share checkpoints accidentally. A cache writer
lock prevents duplicate concurrent preparation. Record usage before publishing
reusable success, and preserve a conversion's write-ahead attempt marker so an
uncertain interruption cannot automatically repeat a paid call. A known
retryable lane failure can resume while reusing its successful sibling.

The finite cost ceiling checks recorded cost before admitting another bounded
conversion. Calls already admitted may finish over that ceiling; the existing
provider hard allowance remains unchanged. OCR's configured page-price meter
and OpenRouter's returned vision usage are identified separately from a fully
reconciled provider invoice. Preserve prior receipts when resuming; cache hits
are not billed or counted as new calls. All original pixels, readings and frozen
accounting/provenance files are inside the run archive uploaded to GCS.

This replaces the caption-only Full-v40 preparation contract. Answer/judge
templates, Luna/Jev roles, retrieval budgets and core component generations do
not change as part of image restoration. The changed rendered image content is
the declared one-time ingestion boundary; no global engine reuse key is bumped.

```text
source_kind       locomo
source_ref        <dataset-commit>/<sample-id>/<session-id>
source_modified_at <parsed session wall time with +00:00>
source_timezone_basis assumed_utc (run artifact and rendered disclosure)
versioning_mode   snapshot
source_version_ref <dataset-commit>
```

The dataset has no timezone. The adapter preserves the literal timestamp, parses its fixed
English month grammar without consulting process locale, and assigns UTC. This is an explicit
comparability convention rather than a claim about the speakers' civil timezone. The prepared
document manifest records `source_timezone_basis=assumed_utc`; the Markdown states that the
source timezone is absent and the adapter assumes UTC. Ingest passes the aware UTC value as
`source_modified_at`, giving E2's deterministic document header an absolute date and giving
derived claims their assertion-event time.

The public SDK does not gain a global fallback: ordinary naive datetimes remain invalid because
silently treating a known local wall time as UTC would corrupt it. The HTTP API and durable
`UTCDateTime` models enforce the same invariant, and E0 validates before writing raw bytes. A
wholly absent timestamp stays unknown; it is never replaced by ingestion time. A LoCoMo
timestamp that does not match the pinned grammar or is not a real calendar date fails local
`prepare` before any deployment or provider call. Loading a prepared run recomputes the parsed
timestamp, rendered bytes, and document manifest, so changing either the time or its assumption
prevents resume.

At the catalog boundary, an identical-byte observation may advance `source_version_ref` so
connector polling converges, but it cannot mutate or clear the existing version's
`source_modified_at`. The latter already participated in E2's header, extraction hash, and
derived claims. This preserves D55 version immutability and prevents metadata/extraction drift.
The change prevents future drift; it does not infer or repair timestamps for versions processed
by older code. V6's mandatory clean isolated deployment is the benchmark recovery boundary.

## 4. Runtime composition

### Continuous services

`docker compose up` starts one process for each implemented steady route:

```text
convert
structure
chunk
embed_chunk
extract_claims
normalize_relations
adjudicate_supersession
embed_claim
reconcile
label_relation
```

All use the same deployment ID, PostgreSQL authority/P1 database, object stores, and OpenRouter
adapter. One route per process preserves the existing queue/rate-limit design; no workflow engine
is introduced.

### Corpus publication and repair (D155)

Ordinary per-document `publish_corpus` work publishes source folders; answering
waits for selected sessions' pipeline/P1 and matching nullable P3 publication markers.
An operator can run the existing one-shot projection service as full reconcile:

```bash
docker compose --profile operations run --rm projections
```

This repairs the same live corpus store; it is not a prerequisite after each
upload. The graph is already queryable from PostgreSQL after authority commits;
no graph build or snapshot bucket exists.

The answer adapter reads the ordinary read-only P3 directory/mount. Before model
calls, verify selected folder `document.json`/ready-index identities against
checkpointed public `p3` readiness and its publication markers. Freeze
publication identities and a sorted file-inventory hash for the run; a mismatched
or changing input refuses answering rather than mixing runs. No benchmark-only
object-store reader, engine snapshot layout or HTTP endpoint is introduced.

D155 P3 content/attestation is a protocol change and requires a fresh protocol
identity and results. Historical source-pinned runs retain their original global
snapshot marker/build evidence; no existing Full-v43 or earlier result is
reinterpreted as a document-folder measurement.

### Plane K

The benchmark records that the stock profile has no K planner/writer runtime. A later
K-enabled LoCoMo run needs an explicit public operation, routing rules,
repository/runtime fingerprints, K settlement in readiness, and a new protocol
name.

## 5. Lifecycle ordering and readiness

Normalization fans out as:

```text
normalize_relations
  ├── embed_claim
  └── adjudicate_supersession
        └── reconcile
              └── label_relation
```

This ensures labels enter P1 only after supersession and testimony reconciliation. A
no-claims document still creates the no-op terminal rows, so readiness has one deterministic
shape.

`POST /readiness` receives one bounded capability request:

```json
{
  "version_ids": ["…"],
  "require": {
    "pipeline": true,
    "p1": true,
    "live_graph": true,
    "p3": false
  }
}
```

All four `require` keys are mandatory; there is no `require_projections`
compatibility form. The response contains:

- every expected stage and exact component version;
- its status and completion time;
- exact `pipeline`, `p1`, `live_graph`, and `p3` capability members, each with
  `required`, `ready`, `checked_at`, and a typed non-secret reason;
- P3 version/publication evidence when P3 is required, plus PostgreSQL 18
  live-graph view, grant, helper-version, role-limit, and
  same-snapshot proven-absent-anchor execution checks when live graph is required;
- an overall `ready` that is the conjunction of the requested capabilities;
- every non-secret ingestion/query model binding; and
- the non-secret `document_binding_generation`, which the protocol pins
  exactly and stores in `run.json` plus the protocol fingerprint. Full-v38
  through Full-v48 pin `document-t0-v1`; every protocol that includes D167
  recognition pins `document-t0-v2` (§8.2).

The answer command refuses a false report and checkpoints a true one; `attest`
makes the same checks and checkpoints for a sample answered only through the
§8.1 comparison controls (§8.2). The old `--confirm-index-ready` flag is
removed.

Public readiness never inserts or expects a synthetic tenant sentinel. The
benchmark's committed-edge and invalid-short/valid-longer probes are separate
acceptance checks over the already-isolated sample fixture and do not redefine
the machine-client readiness capability.

### 5.1 Identity settlement (D166)

Identity convergence runs after ingestion, in the periodic `converge_identities` job
([design](periodic_identity_convergence_design.md)). With auto-merge on, its merges
change which entity `resolve_entity` and the graph return, so answers must not start
while it is still working. The protocol therefore:

1. pins `REMEMBERSTACK_IDENTITY_AUTO_MERGE_ENABLED=true` (the engine default, pinned
   explicitly), the thresholds the engine ships — `merge_threshold` and
   `different_threshold` from the D166 flip and D172's `same_name_merge_threshold`,
   each chosen by the owner and never below the latest passing calibration record's
   cutoff (D166 design §11 item 5) — and the `ask_both_orders` value it ships in **one identity environment
   shared by setup, the workers and the settle command**, so all three compute the same
   convergence generation (a mismatch would make the workers and the settle command
   yield, D166 design §4.1), and requires the identity bindings (configured Jev
   release, question version, thresholds, auto-merge) in the readiness report to equal
   the pinned values;
2. after the sample's readiness report is true, runs
   `remember ops converge-identities --deployment "$REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID" --until-settled --max-wait-s <pinned>`,
   where the `--max-wait-s` value is fixed by the protocol and part of its
   fingerprint, and answers only when the command's JSON reports `settled = true`,
   `stopped_because = null` and every count in `remaining` equal to zero.
   `remaining` is the object D166 defines once (design §10): the `unparked` and
   `parked` counts of identity check requests;
3. stores the settlement report (merges, cannot-links, outcomes by kind, the report's
   `current_guard_refusals` by guard, Jev calls and cost) and its SHA-256 in the
   run's checkpoint `state.json` (`run.json` is immutable once prepared), through the
   harness `settle` command, which refuses a report that is not settled under the
   pinned identity generation; the answer stage refuses a sample without one, and
   repeats the readiness check before answering; and
4. records no explicit decision: the job decides every pair itself (D166 has no
   review queue), and the identity administration operations (list merges, unmerge,
   decide a pair) are neither called by the protocol nor part of the answer catalog
   in §6, so operator action cannot become a hidden answer tool (the D99 rule).

With auto-merge off the job writes no identity change and the settlement step is a
diagnostic only; a protocol identity that measures identity convergence runs with it
on.

## 6. Complete retrieval surface

The answer catalog is the exact union of:

- assured operations: `resolve_entity`, `claims_and_sources_context`, `facts_context`,
  `combined_context`;
- direct primitives: `resolve`, `lookup_relations`, `transcript_relation`,
  `lookup_observations`, `search_claims`, `search_chunks`, `hydrate_relation`;
- open query: `query_sql`, `explain_sql`, `describe_query_space`,
  `search_query_space`, `list_saved_queries`,
  `describe_saved_query`, `run_saved_query`; and
- mounted P3: `p3_list`, `p3_search`, `p3_read`.

These are all read paths. Ingest, connector administration, projection builds,
readiness, raw originals, artifacts, internal-only primitive names, and Plane K
are absent. “Complete” means the agent may choose any shipped retrieval
channel; it does not mean every question must call every channel.

The protocol pins the checked-in `surface_manifest_hash`, verifies it against
`GET /query/space` before ingestion and again before answering, and requires
`GET /operations` to equal the canonical four descriptors at both boundaries.
Each descriptor carries an `implementation_plan_hash` computed from the live
registry row, so equality covers the plan the executor will actually run, not
only its name and schema. This catches both implementation-contract drift and
registry bootstrap drift before remote processing or answer-model spend.

The seven open-query descriptors come from the same static authority used by the
MCP surface; the seven primitive descriptors adapt the exact public SDK
methods; and the three P3 schemas and their output limits are pinned by the
benchmark adapter. The canonical descriptor hash is part of `run.json`.
P3 listing visits at most 2,000 entries and returns at most 200. P3 search
visits at most 10,000 entries, reads at most 2,000 files / 8 MiB, and returns at
most 50 matches. P3 read accepts a start line no larger than 10,000,000 and
returns at most 400 lines from a file no larger than 256 KiB. These operative
limits are present in the hashed descriptors, not only in implementation
constants.

No benchmark tool reads Postgres, the object store, graph files, or internal
handlers directly. Product reads go through `MemoryClient`; filesystem reads
stay inside the normal P3 mount.

## 7. Answer loop

For each question:

1. Render the frozen answer-agent prompt with the question, all 22 tool
   descriptors, and prior trace.
2. Ask for strict `AnswerAgentStep`.
3. For `action="tool"`, validate the name against the catalog, decode
   `arguments_json` by taking its first complete JSON object (trailing text is
   recorded on the trace row, not discarded silently — see §2.4), and dispatch
   it through `MemoryClient` or the bounded P3 adapter.
4. Append arguments, latency, and the complete JSON wire response. Single-layer
   assured and primitive responses retain their complete envelopes;
   `combined_context` retains both complete child envelopes in `ContextBundle/v2`.
5. For `action="answer"`, require at least one tool call. The prompt requires
   the shortest phrase that fully names the requested entities or values and
   forbids explanations or reasoning. Enforce a numeric word cap only when the
   prepared protocol's `answer_word_cap` is set; v20 leaves it unset. If the
   normalized answer is `Unknown` and no successful content-bearing tool has
   been attempted, reject that step, render bounded guard feedback, and continue
   the same loop. Content-bearing tools are the three context operations;
   relation/observation/transcript/search/hydration primitives; row-returning
   SQL or saved queries; and P3 search/read. Identity resolution and schema,
   explain, list, or P3-list metadata do not satisfy the guard.
6. Retry a completion that cannot produce the required JSON step up to two
   times, including before the first tool call. The allowance is shared across
   the loop; every attempt counts toward the normal per-question, run-wide, and
   cost budgets. Plain provider outages are never retried.
7. The forced continuation consumes the ordinary model-call, run-wide cost, and
   tool budgets; it has no private retry allowance. If a guard fires when no
   model call remains, the item terminates as the same visible wrong/`Unknown`
   rather than exceeding a cap.
8. Stop at eight tools or nine model calls; budget exhaustion is a visible wrong.
9. Checkpoint the terminal answer or failure. `reader_attempts` counts only
   reader-position attempts after tool results; `first_step_retries` counts
   additional calls made before any tool result; `unknown_guard_retries` counts
   rejected terminal `Unknown` steps.

The agent is instructed to choose the cheapest suitable channel:
`claims_and_sources_context` for what sources said, `facts_context` for current or
historical truth, `combined_context` when both authority layers are useful, and
`resolve_entity` alongside an independent content read when a named entity can
narrow retrieval, in parallel when the runtime supports it and otherwise in
consecutive steps; returned entity ids make follow-up reads precise. Identity
metadata never replaces content evidence. Direct primitives serve
targeted evidence and audit, discovery before unfamiliar SQL, SQL for live
composition and P1 search functions, bounded graph helpers or typed graph
operations for graph questions, saved queries for shipped patterns, and P3 for
filesystem orientation/grep/read. It must inspect graph truncation/work-bound
fields and respect grain, validity, freshness, typed negatives, and hydration
drops. It receives no gold answer, evidence IDs, or summaries and must not seek
gold or evaluator artifacts through another channel.

Loop guards in the frozen answer prompt: never repeat a tool call with the
same tool and the same arguments; if a tool yields nothing useful, switch tools
rather than retrying it; and try at least one content-bearing retrieval path
before any final answer. The first two remain prompt discipline. D99 makes
only the content-before-`Unknown` rule a harness guard as specified above; the
harness does not try to judge whether evidence was subjectively “useful.”

Full-v46 (and Full-v47, Full-v48 and Full-v49, which inherit it) requires the best-supported answer to each scored question, including
an inference when the conclusion is not stated verbatim. Prefer direct statements,
then clear conversational implications, then the most plausible interpretation
of retrieved clues using ordinary general knowledge. For a relative-date question,
the final answer names an explicit calendar date, range or named period using
the source timestamp at supported precision. For incomplete or competing
evidence, qualify an actual answer with `likely` or `possibly`; do not replace it
with `Unknown`, `not mentioned`, `cannot determine`, or equivalent abstention.
This does not authorize invented source details, certainty, or substitution of
another entity or date. Source evidence remains authoritative about what happened.

Hypothetical and counterfactual questions follow the same policy: reason from
causal or motivational relationships, select the better-supported outcome, and
qualify uncertainty. These are prompt instructions. The existing harness does
not classify inferred question types, repair an abstention after content retrieval,
or manufacture answers. A noncompliant answer or infrastructure failure remains
visible under the fingerprinted judge and existing budgets. There is no hidden retry or
category-specific execution path. Engine negatives and ingestion semantics do
not change. Changed prompt bytes require a new evaluation identity. This
prompt-policy change does not add cross-revision ingestion adoption; §9 remains
the canonical run contract.

Interpret a responsive reply together with the question or prompt that elicited
it. If a relevant confirmation or reference lacks that initiating context,
read adjacent chunks before deciding what it affirms, even if another session
already supplies a plausible candidate. A direct reply can identify the requested
choice without repeating the question's words. Preserve source, session,
speaker, chronology and the initiating question's scope: a preference qualified
to one period or situation does not establish an unrestricted preference.
When the complete exchange is visible, no extra read is required.

An attached description belongs to its labeled source turn and speaker, not
the nearest title. Read across chunk boundaries if needed to verify ownership
or inspect the description. Derived visual observations and interpretations
remain distinct from direct dialogue. A question about what a work is about
requires its supported subject, premise, setting or theme, rather than praise
about its quality. These are general answer-agent instructions, not source
rewriting, a reranker, forced answer pooling or dataset-specific answer examples.

For constraint deductions, name the compatible category and the criteria that
make it compatible; examples illustrate that category rather than replacing it.
For ambiguous preferences/references, independently search claims and sources
for credible candidates across sessions before narrowing every follow-up to one
name, then choose the supported referent or preserve a supported ambiguity.
Use an unscoped claims/source query for this independent search, because an
unnamed recommendation or attachment may have no resolved mention of its owner.
Check the owning exchange, requested kind and medium; a preference for an
adaptation does not establish a preference for the original work. A non-exclusive
endorsement does not establish a unique favorite. Answer the requested attribute
of the best-supported candidate first, with brief source-qualified alternatives
only when needed; do not pool casual mentions or substitute another kind of object.

Interpret informal personal-memory wording by its practical intent. Retain all
relevant source-stated restrictions in that domain, even when their labels differ,
and keep precise source categories parenthetically. This does not establish a
stronger category or diagnosis, nor the absence of another category. Source
qualifiers are affirmative labels, not unsolicited classification corrections.
Negative claims require source support or valid exclusion. In an image-dependent
question, retain concrete subjects and recurring motifs with a visual qualifier
rather than replacing them with generic praise or inventing plot events. Give
the requested values directly; omit search commentary before supported details.
These rules contain no benchmark-specific values.

For emotional-recall questions, include attitudes conveyed by the person's own
clauses as well as explicitly named states. Distinguish when the attitude is held
from the date of an event it concerns: a future object does not alone put the
attitude in the future. Translate supported clauses into concise requested state
values, preserving person, subject and time scope. This does not authorize later
changed reactions or an attitude invented from an event alone. It is a general
meaning/coverage instruction and contains no expected state names.

Resolved entity IDs are a starting semantic filter, not a guarantee of complete
context. A description of a related object may lack a resolved mention of its
owner. When a required detail remains unresolved after entity-scoped reads,
search claims and sources for that detail or object class without `entity_ids`,
then verify ownership in the source and adjacent chunks. The same deployment,
source-visibility and temporal boundaries apply. The engine never silently
relaxes a caller's explicit entity filter, and broader retrieval does not prove
attribution. This conditional search uses the existing public tools and the
same call budget; it adds no ranking model or ingestion work.

Full-v45 introduced these reader changes under a new identity; the restored
Full-v42 judge, models, retrieval depth, eight-tool/nine-model-call cap and all
ingestion/reuse generations were unchanged by those reader changes. Missing context can require another
public tool read and reader continuation within that same cap. Budget exhaustion
or provider/tool failures remain visible; no hidden retry or answer repair is
introduced. Offline checks establish identity integrity, not a score gain.

The frozen v20 prompt additionally requires complete direct-value coverage:
when several retrieved values each satisfy the requested action or
relationship, include every one, while excluding adjacent facts that do not.
The harness does not attempt semantic list-completeness classification and
adds no retry; this remains answer-agent prompt discipline.

The ordinary reader's displayed tool catalog omits each descriptor's complete
`result_schema`, which otherwise repeats large response envelopes on every
continuation. It retains the full input schema and descriptor contracts, grain,
intent and descriptions. Public schemas, catalog hashing, runtime validation
and durable tool records remain complete. MCP-shaped catalogs are unchanged.
This rendering change retains the Full-v45 reader-catalog adapter identity; it changes no
paid ingestion input or reuse generation. The reader observes actual typed
response fields in its unfiltered trace. Omitting schemas establishes neither
better answers nor faster inference; those need separate development evidence.
See [the analysis](../analysis/locomo_reader_catalog_projection_20261111.md).

The answer agent sees a compact projection of each trace response: all facts,
claims, chunks, sources, timestamps, freshness, negatives, truncation, and
hydration-drop counts remain, while rank-score bookkeeping and empty containers
are omitted from envelopes. SQL/discovery/P3 response content is not
silently reduced. Default-valued temporal and validity fields are retained
rather than being silently classified as noise. The complete response remains
in the durable `ToolCallRecord`.

Evidence claims found anywhere in the trace are de-duplicated in first-seen
order for the coarse session diagnostic. Because SQL and P3 do not
necessarily return typed envelope claims/chunks, the diagnostic is explicitly
envelope-evidence only. It remains separate from the primary score.

## 8. Commands

Local preparation:

```bash
uv run --extra benchmark python -m benchmarks.locomo prepare-images \
  --dataset /absolute/path/locomo10.json --tier smoke \
  --cache /private/locomo-image-cache --output /private/locomo-image-inputs \
  --max-conversions 1000 --max-cost-usd 10

# Review the plan; execute it explicitly with the OCR and vision keys.
# With the resulting immutable image bundle, prepare without provider calls:
uv run --extra benchmark python -m benchmarks.locomo prepare \
  --dataset /absolute/path/locomo10.json \
  --tier smoke \
  --protocol full-v50 \
  --images /private/locomo-image-inputs \
  --output .benchmark-runs/locomo-smoke
```

`--protocol` exists only on `prepare`. Execution uses `full-v50`; later stages
read the immutable current choice from the saved run. Historical protocols are
read-only and cannot be selected as an execution fallback.

Per isolated sample:

```bash
uv run --extra benchmark python -m benchmarks.locomo ingest \
  --run .benchmark-runs/locomo-smoke \
  --sample conv-26 \
  --max-documents 19 \
  --max-evaluator-cost-usd 1.00 \
  --execute \
  --confirm-isolated-deployment conv-26

# §5.1: settle identity convergence, then record the settled report with
# the §8.2 identity snapshots taken just before and just after it.
uv run --extra benchmark python -m benchmarks.locomo identity-report-sql \
  --deployment "$REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID" > identity-report.sql
docker compose exec -T postgres sh -c 'psql --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" --no-psqlrc --tuples-only --no-align --quiet \
  --set ON_ERROR_STOP=1' < identity-report.sql > conv-26-pre-settle.json
docker compose exec -T api remember ops converge-identities \
  --deployment "$REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID" \
  --until-settled --max-wait-s 1800 > conv-26-settle.json
docker compose exec -T postgres sh -c 'psql --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" --no-psqlrc --tuples-only --no-align --quiet \
  --set ON_ERROR_STOP=1' < identity-report.sql > conv-26-post-settle.json
uv run --extra benchmark python -m benchmarks.locomo settle \
  --run .benchmark-runs/locomo-smoke \
  --sample conv-26 \
  --report conv-26-settle.json \
  --pre-settle conv-26-pre-settle.json \
  --post-settle conv-26-post-settle.json \
  --execute

docker compose --profile operations run --rm projections

mkdir -p "$PWD/.benchmark-mounts"
docker compose --profile operations run --rm \
  --user "$(id -u):$(id -g)" \
  -v "$PWD/.benchmark-mounts:$PWD/.benchmark-mounts" \
  projections mounts --root "$PWD/.benchmark-mounts"

uv run --extra benchmark python -m benchmarks.locomo answer \
  --run .benchmark-runs/locomo-smoke \
  --sample conv-26 \
  --p3-root "$PWD/.benchmark-mounts/$REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID/p3" \
  --max-questions 8 \
  --max-agent-calls 72 \
  --max-evaluator-cost-usd 1.00 \
  --execute

uv run --extra benchmark python -m benchmarks.locomo judge \
  --run .benchmark-runs/locomo-smoke \
  --sample conv-26 \
  --max-judge-calls 8 \
  --max-evaluator-cost-usd 2.00 \
  --execute
```

The limits are run-absolute across resumed sample commands. The harness never creates or destroys
the deployment.

### 8.1 Explicit development comparisons

The `retrieval-ablation --profile full` comparison supports an explicit answer
template/model, bounded answer workers, `--judge-model`, explicit
`--use-current-judge-prompt` and repeatable `--item`
selection. Selected IDs must be unique and belong to the source sample; use
canonical source order, and keep the full source corpus available to retrieval.
Omission selects the entire sample. A subset is a development result rather
than a full-conversation or held-out score. Retain all candidates and trials.

The effective judge model and selected item IDs are part of the immutable
experiment identity. A different model or selection requires a new output;
resume never silently replaces answers or grades. Runtime judging uses the
recorded model, effort and temperature. The override keeps the judge prompt,
schema and provider policy; default canonical grading remains unchanged.

An older source protocol name is metadata, not an alternate executable path.
For a full comparison, first require all non-prompt source contracts to match
the current protocol: processing profile/generations, provider policy, models,
schemas, judge wording and loop settings. The explicit
`--use-current-judge-prompt` option permits only the saved judge-wording hash
to differ: judging uses the current canonical prompt, and both the opt-in and
effective prompt hash are frozen into the new evaluation identity. Default
commands still reject that difference. The source identity, old grades and
reference answers remain unchanged; switching the choice on resume fails.
All other source contracts remain required. Use that matching current contract
for checkpoint/live readiness checks, retaining exact source build revision,
live ingests, query surface and P3 attestation. A different ingestion contract
is rejected; no historical registry or source-identity rewrite is introduced.
Canonical ingestion and answering still require their current protocol.
These comparison controls change no ingestion or D56 paid-reuse boundary.

### 8.2 D167 recognition qualification

D167 makes recognition mint when unsure and relies on D166's periodic
convergence to merge later
([analysis](../analysis/conservative_recognition_split_early_merge_late.md#9-locomo-qualification)).
Full-v47 could not measure it: it pinned the pre-D163 query-surface manifest,
pinned `document-t0-v1`, and had no convergence settle step. The qualification
therefore runs under D167's protocol identity, `full-v49`: the bump after
D166's own identity (`full-v48`), which keeps D166's pins (the current D163 surface, the settle step of
§5.1 with the convergence job and auto-merge enabled, and the identity
bindings) and adds D167's recognition identity. D166's identity is never
scored; its gate is replay qualification. The single paid `conv-42` run for
both decisions happens on D167's identity, after D167's implementation has
landed. D167 defines no protocol without the settle step.

**Settled means settled.** Answering waits for the identity settlement of
§5.1: the pinned `--max-wait-s`, and a result with `settled = true`, no parked
requests and no stop reason, by D166's definition of settled.

**What the protocol pins for recognition.** `E3_NORMALIZER_VERSION` does not
change under D167, so the stage component versions alone cannot fingerprint
recognition. The protocol therefore requires, stores in `run.json` and
fingerprints these readiness values: `document_binding_generation =
document-t0-v2`, `resolver_version` (`resolver-2026.12b`), `t4_match_accept`
and the `entity_resolution` binding (the pinned Jev release, `jev-1.14`). A
change to any of them is a new protocol identity.

**One correction inside Full-v49 (D171).** Full-v49 first pinned
`resolver-2026.12a`, which did not hold D167's bound of one entity per
document and name
([analysis](../analysis/one_entity_per_document_and_name.md)). No Full-v49
result was published on it. D171's generation `resolver-2026.12b` replaces
the pin without a new protocol name: a stated exception to the rule above,
made once. The protocol fingerprint contains the pin, and the commands that
execute or continue a run compare its recorded pins with the current
protocol, so a run started on the earlier pin cannot be continued, and runs
are pooled under one recorded identity only when their fingerprints are
equal.

**The same exception covers D172's pin, and no more.** The first `conv-42`
ingestion on Full-v49 also showed that D166's job, as Full-v49 pinned it, did
not join the entities D167 splits: 1 % of the `same` verdicts in force
between two entities of one name reached the single merge bar, and the hub
guard recorded five refusals of pairs between one speaker's entities that did
([analysis](../analysis/same_name_merge_bar.md)). D172 gives same-name pairs
their own bar, and the identity environment of §5.1 gains
`REMEMBERSTACK_IDENTITY_SAME_NAME_MERGE_THRESHOLD=0.6`. Both corrections are
made before any Full-v49 result exists, so the current Full-v49 is one set of
pins: `resolver-2026.12b`, the identity environment with the new threshold,
and the convergence generation they give under
`IDENTITY_CONVERGENCE_VERSION = identity-convergence-2026.12b`. The paid run
starts from a revision that holds both: D171's WP-R.8
([plan](../plans/conservative_recognition.md)) and D172's slice 8
([plan](../plans/periodic_identity_convergence.md#8-same-name-merge-bar-hub-guard-exemption-and-one-order-refusal-d172)).
From here a change to any of these pins is a new protocol identity.
(Full-v49 also pins fact adjudication's `EXPECTED_PROMPT_RENDERER_VERSION =
concise-handles-2` and `adjudicate_observations` flush component in
`benchmarks/locomo/protocol.py`. Both the published 94.09% Nov 16, 2026 run and
Full-v49 already ran Jev exclusively with `fallback_to_prompt=false`, so
[D175](../../decisions.md#d175-decision-api-only-adjudication)'s removal of the
legacy prompt engine leaves Full-v49's readiness bindings and component versions
unchanged. Because `store_backup.py` validates every saved `execution_profile`
environment key against rendered Compose and pins the recorded API image
revision, historical Full-v49 (and earlier pre-D175) backups replay against
their recorded historical image **and** matching historical `compose.yaml`
revision (keeping `store_backup.py`'s legacy no-profile restore branch intact).
The current executable identity, `full-v50`, uses D175,
[D174](../../decisions.md#d174-surface-document-provenance-to-entity-recognition-identity-convergence-and-fact-adjudication)
and [D176](../../decisions.md#d176-remove-t3-auto-accept-in-entity-recognition-decision-api-only-matching):
`resolver-2026.12d` (T3 ranking only; T3 auto-accept removed after the
unqualified `resolver-2026.12c` failed D22's pooled zero-canary gate on a
cross-container T3 bypass), `recognition-t4-2026.12b`,
`identity-convergence-2026.12c`, `identity-pair-2026.12a`,
`identity-state-2026.12a`, `concise-handles-3`, and
`jev-adjudicator-2026.12a:choice-match-4`. Its `INGEST_ENVIRONMENT` omits
`REMEMBERSTACK_FACT_MODEL`, `REMEMBERSTACK_FACT_ADJUDICATION_ENGINE` and
`REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT`, and pins
`REMEMBERSTACK_TYPESAFE_ROUTE=openrouter` (`systemone_route=openrouter` in
readiness bindings) and pins the measured `t4_match_accept` of 0.51.
Publishing any Full-v50 result requires passing D22
calibration records on the pinned OpenRouter route (identifying
`resolver-2026.12d`, `recognition-t4-2026.12b`, and the verified served build
in `benchmarks/d167.md`, and `identity-pair-2026.12a`,
`identity-state-2026.12a`, and the verified served build in
`benchmarks/d166.md`). Both records passed on 2026-12-09 with served build
`typesafe/jev-1.14-20261014`.

The fingerprint hashes the execution profile, which holds the identity
environment and the identity bindings, so the paragraph above applies to them
too: a run recorded with the earlier pins cannot be continued. `prepare`
checks the local checkout and never talks to a deployment; `ingest` refuses a
deployment whose build information (`GET /deployment`) reports other identity
bindings; `settle` requires the deployment's readiness to match the protocol
and accepts a report only under the pinned convergence generation.

**A run that settled before D172 is not loaded by the current checkout.** A
stored settlement is validated against the current convergence generation
whenever a run is loaded, so such a run is refused by every command, those
that only summarize a finished run included. This is the exception to §2's
rule that a historical run can be summarized against its own recorded
identity, and no reader for earlier generations is added: no result was
published on those pins. The one such run is the 2026-12-07 `conv-42`
ingestion; its measurements are recorded in the two analyses, and its
artifacts are read with the revision that produced them.

**Models and depths.** Ingestion uses the protocol's ingestion bindings
unchanged except recognition: T4 uses the pinned Jev release instead of the
former generative simple-model seat. To be comparable with the baseline,
answering and both judges use the published run's settings rather than the
protocol's default answer model: `openai/gpt-6-luna-pro` at high reasoning and
temperature 0 for the answerer, the native judge and the Mem0-style judge,
retrieval `k=50` and `candidate_k=200` per channel, through the explicit
comparison controls of §8.1. Answer prompt, tool catalogue and loop limits are
the protocol's. Because the protocol's own `answer` step never runs, `attest`
checkpoints the settled sample's answer-time evidence (its exact readiness,
live ingests, query surface, P3 publications and mount inventory) without
answering, and the comparison re-verifies it against the live deployment.

The run ingests `conv-42` (29 sessions, 199 scored questions) into one fresh
deployment from the D166-plus-D167 implementation revision, lets the settle
step finish, then answers and grades with both judges. Its baseline is the
`conv-42` subset of the published result (the 2026-11-16 re-answer run over
retained Full-v45 ingestion): 182 of 199 correct with the native judge and 191
of 199 with the Mem0-style judge, per that run's external record; per-question
answers and grades come from its retained artifacts. Because the identities
differ, the comparison is a development result, not a publishable score.

It passes when all of these hold:

1. at least 182 of 199 correct with the native judge **and** at least 191 of
   199 with the Mem0-style judge;
2. every question that was correct in the baseline under **either** judge and
   is wrong now under that judge is explained from its saved tool trace, and
   none of those is caused by identity (an unmerged fragment, a wrong merge, or
   a fact split across fragments);
3. each `conv-42` speaker is exactly one active entity after settle, no merge
   joins two people, and no current guard refusal (D166 §8.3's query: a
   current `guard_refused` outcome, a pair a hub or closure guard tripped that
   stayed below `guarded_merge_accept`) involves a speaker.
   `guard_merged` pairs (a guard tripped, merged at the stricter bar) are
   reported, not gated; and
4. the D22 same-name canaries stay at zero false merges. A
   `document_default` assignment (D171) is not a merge; the run reports it
   in the `recognition_basis` distribution.

The run also reports active entities before and after settle, merges applied,
guard refusals by kind, the `recognition_basis` distribution, Jev T4 and
identity call counts, latency and any rate-limit backoff under their combined
load on one key, and spend by tier. The settle report gives the merges, outcomes
and current guard refusals by kind; two read-only identity snapshots of the
deployment, taken just before and just after the settle command and
checkpointed with it, give the entity counts, the `recognition_basis`
distribution, every merge, the `guard_merged` and current guard refusal pairs
with both canonical names, and provider calls by ledger, stage and metering
tier (calls, calls on a retried work attempt, failures, spend, median and 95th
percentile latency). A provider's own retries within one call show only in its
latency. A failure is a defect in the shipped
system: it is fixed by a reviewed design or code change and a fresh run, never
by a switch back to match-biased recognition. The paid run needs the usual
explicit authorization of revision, call budget and spend ceiling.

## 9. State and failure rules

`run.json`, manifests, and rendered document hashes are immutable. `state.json` is atomically
replaced after each ingestion, readiness checkpoint, answer, and judge.

### No cross-revision ingest adoption

One protocol run is produced by the exact repository revision, component
generations, model bindings, and 11-stage readiness contract recorded in its
`run.json`. Checkpoints may resume that same run, and verified store backups may
restore it. They must not be copied into a run with a different pipeline or
repository identity. This keeps the scored system unambiguous and avoids a
second compatibility surface for an unused benchmark harness.

Transport/server errors, invalid tool decisions, schema failures, provider accounting failures,
step exhaustion, and missing records remain explicit and score zero. Typed
caller-correctable parse, argument, allowlist, and saved-query-state failures,
plus rejected P3 arguments, are retained as failed tool results so the bounded
agent can correct its plan. Classification uses the public query error code for
both HTTP errors and HTTP-200 `QueryResult/v1` failures; auth, quota,
concurrency, schema drift, projection/store unavailability, transport, timeout,
resource, and execution failures remain terminal. Successfully parsed provider
usage is added to the shared answer/judge ledger. A call that crosses the CLI reported-spend
threshold is recorded as a failure and stops the run. Later unanswered items remain explicit
zero-scored missing records unless the operator resumes with an explicitly higher threshold.
Provider-side account limits remain the hard monetary boundary because a process can die after
billing but before checkpointing.

A missing, unreadable, updating, or publication/inventory-mismatched P3 mount is a terminal
pre-answer failure for every remaining item. The command checkpoints those
zeroes to preserve the denominator; a repaired mount therefore requires a
fresh prepared run and fresh ingestion rather than resuming over those records.

## 10. Pre-run checklist

- Clean git revision equals `run.json`.
- Local dataset hash and manifest validate.
- One fresh deployment is dedicated to exactly one conversation.
- Before each upload, the public join from `documents_live` to
  `document_versions_visible` on both `deployment_id` and `doc_id` contains
  exactly the checkpointed `(deployment_id, source_ref, doc_id, version_id)`
  tuples (therefore none on a fresh deployment). This uses visible-version
  identity because `documents_live.current_version_id` is a readiness pointer
  and remains null until processing publishes ready content. Every ingest
  response says a new version was created; before answering, the same exact
  checkpointed tuples equal the complete prepared sample.
- Explicit ingestion model IDs are set; no rotating model router.
- All eleven workers are running.
- Every prepared session has an ingest record.
- Selected document P3 publication markers match current export inputs; live-graph
  catalog/grant/helper readiness and a committed-edge visibility probe passed.
- The ordinary corpus mount's ready-folder publication identities and frozen
  file inventory match checkpointed readiness; no global snapshot marker is used
  for D155 runs.
- Public readiness is true; current serving-process model bindings are reviewed as
  configuration, not processing-time provenance.
- Public readiness reports the protocol's pinned `document_binding_generation`
  (`document-t0-v1` through Full-v48, `document-t0-v2` with D167), and the
  checkpointed/fingerprinted value matches.
- Public surface hash, assured-operation descriptors, live implementation-plan hashes,
  seven open-query names, and the fingerprinted complete answer catalog match.
- Account/provider hard limits and the CLI reported-spend stop threshold are acceptable.
- No claim is made that K ran.
- Raw artifacts and failures will be retained for publication review.

### Concrete values and bounded continuation (2026-11-13)

The reader consolidates list and final-answer reminders rather than growing its
prompt. It retains supplied concrete names/dates, accounts for distinct supported
items, and expands missing owner/reply context from returned edge chunk IDs within
existing limits. A short adjacency side means a boundary only without missing
center, drops or truncation. The reader-only PR593 checkpoint changes no
ingestion/image/model/judge profile or budget and retains v45 for independent
retained-store comparisons. The visual-label profile is v46; prompt hashes and immutable
fingerprints identify each reader. Old-prompt runs remain inspectable but cannot
resume under changed instructions. Prepare a new retained-ingestion fork; do not
edit prior records. This instruction change establishes no score improvement.
