# RS-LoCoMo-Full-v50 setup

One current execution profile uses Luna 6 for ingestion and vision at low
reasoning, Luna 6 for answering and judging at high reasoning, and Jev
for adjudication. All Luna seats prefer OpenAI Flex and allow normal OpenAI
Luna as the only fallback; actual provider usage records the higher price when
standard processing serves a call. Historical protocols are retained in saved run artifacts
and Git, not as runnable branches.

Full-v50 pins D174's provenance-aware Decision API stages, uses T3 only
for ranking in recognition (D176), and serves Jev through OpenRouter. The ingestion profile exports
`REMEMBERSTACK_TYPESAFE_ROUTE=openrouter` and readiness must report
`systemone_route=openrouter`.

| Stage | Versions |
|---|---|
| Recognition | `resolver-2026.12d`, `recognition-t4-2026.12b` |
| Identity convergence | `identity-convergence-2026.12c`, `identity-pair-2026.12a`, `identity-state-2026.12a` |
| Fact adjudication | `concise-handles-3`, `jev-adjudicator-2026.12a:choice-match-4` |

`prepare` checks the checkout against these pins. `ingest` checks the
deployment's readiness bindings, including `document-t0-v2`, `jev-1.14` for
recognition and convergence, and the configured recognition threshold of
`0.51`. Recognition and identity convergence passed D22 qualification on
2026-12-09 on OpenRouter, served by `typesafe/jev-1.14-20261014`. The
settle step records identity snapshots before and after the convergence job.
See the [recognition record](../d167.md#calibration-run-2026-12-09),
[identity convergence record](../d166.md#calibration-run-2026-12-09) and
[design §8.2](../../plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification).

D175 removed `REMEMBERSTACK_FACT_MODEL`,
`REMEMBERSTACK_FACT_ADJUDICATION_ENGINE` and
`REMEMBERSTACK_FACT_FALLBACK_TO_PROMPT` from the Full-v50 ingestion profile.
Use the recorded image and Compose revision to restore a Full-v49 backup.

D172 added one identity pin to Full-v49:
`REMEMBERSTACK_IDENTITY_SAME_NAME_MERGE_THRESHOLD=0.6`, in the identity
environment and the readiness bindings beside the Full-v48 identity settings
below. It was added before any Full-v49 result was published, under the same
protocol name. A run recorded with the earlier pins cannot be continued, and a
run that settled under them is not loaded by this checkout
([design §8.2](../../plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification)).

Full-v48 kept Full-v47's models, processing generations, reader and corpus
attestation. It measures the current (D163) query surface and identity
convergence with automatic merging on (D166): the identity settings
(`REMEMBERSTACK_IDENTITY_AUTO_MERGE_ENABLED=true`, `ASK_BOTH_ORDERS=true`,
`MERGE_THRESHOLD=0.8`, `DIFFERENT_THRESHOLD=0.9`, Jev release `jev-1.14`) are
pinned in the ingest environment and readiness bindings, and each sample's
answers wait for a settled `remember ops converge-identities --until-settled
--max-wait-s 1800` report, recorded with the `settle` command
([design §5.1](../../plan/designs/locomo_benchmark_design.md#51-identity-settlement-d166)).
No Full-v48 benchmark has been run; D166's identity is never scored.

Full-v47 kept Full-v46's models, processing generations and bounded visual-label
readings. It changes only corpus attestation: per-version nullable publication
markers replace global snapshot state. Ready `document.json` / folder indexes
must match exact ingests, and the run freezes streamed file hashes (including
binary originals/media and navigation). Reads and resumes reject changed bytes.
The run stores publication identities and inventories; ablations require that
same evidence. A multi-version readiness response has no global version or
publication timestamp. No Full-v47 benchmark has been run by this change.
Old evidence stays pinned to its original protocol and source revision.

Full-v46 introduced the bounded visual-label description prompt. Old image bundles
are not relabelled: preparing this profile requires matching new visual readings,
while independent OCR checkpoints may be reused. For a reader-only comparison
on retained v45 stores, use the PR593 reader revision before adopting this
profile; v46 retires the executable v45 name. The published results below reuse
v45 ingestion and frozen image inputs; they measure fresh answering and judging
on that saved data.

## Published results

**94.09% LLM-judge accuracy: 1,449 / 1,540 correct** with the Mem0-style judge,
completed November 16, 2026. Both grading passes cover the same saved answers
to all category 1–4 questions in ten conversations:

| Grading policy | Correct answers | Accuracy |
| --- | ---: | ---: |
| Native semantic judge | 1,390 / 1,540 | 90.26% |
| Mem0-style judge | 1,449 / 1,540 | 94.09% |

The answerer and both judges used `openai/gpt-6-luna-pro` with high reasoning
and temperature zero. The retained ingestion used Luna at low reasoning for
ingestion and vision, Jev for fact adjudication, and frozen OCR/Luna image
inputs. Fresh answering used `k=50`, `candidate_k=200` per search channel, eight
simultaneous questions per conversation and up to three conversations. The
separate Mem0-style pass then graded the completed answers without ingestion
or answer regeneration. All answers, tool traces, grades and ingested stores
were saved and their GCS backups verified.

Serving/native-evaluator revision: `78a83408011fddbd1d62ed8957b799f456b23bbd`;
ingestion revision: `13ce4a5224709b3e3cda65c429d5915d47e95e89`;
answer-prompt revision: `79e80a7e4ef0f4d4cfdcf7662786da7ee07eeace`;
Mem0-style scorer revision: `17c1e7e0ace092b7c1596ad832699c73566d2d9b`.

### How the two judges differ

The [native judge](protocol.py) evaluates whether the answer conveys the
reference's core fact, entity, date or event. It accepts paraphrases, equivalent
calendar/relative dates and extra context that preserves that meaning; a
contradictory or fundamentally different fact, entity or time is wrong.

The separate [`mem0_style_judge`](mem0_style_judge.py) uses a Mem0-inspired
acceptance policy with explicit allowances for partial lists, approximate
times and broader descriptions:

| Case | Native semantic judge | Mem0-style judge |
| --- | --- | --- |
| Reference lists several items | Applies the core-fact semantic rule; no blanket one-item exception. | One correct reference item is sufficient. |
| Dates | Accepts expressions identifying the same date/event; no fixed error tolerance. | Accepts dates within fourteen days of the reference. |
| Durations | Applies the core-fact semantic rule; no fixed percentage tolerance. | Accepts durations within fifty percent of the reference. |
| Emotions | Checks the reference's essential meaning about the event. | Accepts words in the same positive/negative family about the same event. |
| Descriptive details | Extra context is accepted when the essential reference truth is conveyed. | Identifying the same referent can suffice even when descriptive details differ. |
| Category 3 reference text | Uses the full reference answer. | Uses the reference text before the first semicolon. |

The Mem0-style pass accepted 64 answers rejected by the native judge and
rejected five native successes, for a net increase of 59. Every question keeps
both labels. These are LLM-judged accuracy scores; the harness also records
official token-overlap F1 separately.

### Separately published Mem0 and Hindsight results

Each vendor published results from its own evaluation. The runs use different
retrieval setups, answer models and judges. The scores support conclusions about
each run under its own setup.

- **Mem0 Platform.** Mem0's results table reports **92.5% (1,425/1,540)** with
  its managed v3 pipeline at top-200 retrieval and **91.8% (1,414/1,540)** at
  top 50. [Mem0's benchmark results](https://github.com/mem0ai/memory-benchmarks/blob/4b61c5d31b9c668a12b4f5e78064248a02c82d2b/README.md#locomo)
  (retrieved 2026-11-25).
- **Mem0's other published figures.** The linked top-200 data file records
  **91.56% (1,410/1,540)** for categories 1–4, using `gpt-5` on Azure to answer
  and grade. Those settings describe the file's 91.56% result. The Mem0 paper
  reports LLM-judge scores of **66.88%** for Mem0 and **68.44%** for its graph
  variant. [Top-200 data file](https://github.com/mem0ai/memory-benchmarks/blob/4b61c5d31b9c668a12b4f5e78064248a02c82d2b/results/platform/locomo_results.json),
  [Mem0 paper](https://arxiv.org/html/2504.19413) (both retrieved 2026-11-25).
- **Hindsight v0.4.19.** Vectorize's Agent Memory Benchmark reports **92.0%
  (1,417/1,540)** in single-query mode. One retrieval call supplies context to
  `gemini-3.1-pro-preview` for answering, and `gemini-2.5-flash-lite` grades the
  answers. [Hindsight's benchmark post](https://hindsight.vectorize.io/blog/2026/03/23/agent-memory-benchmark#hindsight-on-the-new-baseline),
  [published run data](https://github.com/vectorize-io/agent-memory-benchmark/blob/9905feb48f7f0a820629ac06a88b75ecfef77b7f/outputs/locomo/locomo-hindsight/rag/locomo10.json.gz)
  (both retrieved 2026-11-25).
- **Hindsight's other published figures.** The conversations leaderboard
  reports **85.5%** on a filtered set of 1,502 questions across ten
  conversations, using Hindsight's `reflect` operation with `gemma-4-26b-a4b`
  and a `gemini-3.1-flash-lite` judge. The Hindsight paper reports **83.18%**
  with OSS-20B, **85.67%** with OSS-120B and **89.61%** with Gemini 3 Pro.
  [Conversations leaderboard](https://benchmarks.hindsight.vectorize.io/leaderboards/conversations),
  [Hindsight paper, Table 4](https://arxiv.org/html/2512.12818#S7.T4)
  (both retrieved 2026-11-25).

### Running the separate judge on saved answers

The separate scorer writes its own identities, per-question grades and usage;
the original answers and native grades remain unchanged. For a saved
`retrieval-ablation` answer execution, explicitly supply `--answers`:

```bash
uv run --extra benchmark python -m benchmarks.locomo.mem0_style_judge \
  --run /private/source-run \
  --answers /private/generated-answers \
  --output /private/mem0-style-grades \
  --judge-model openai/gpt-6-luna-pro \
  --max-calls 1700 --max-cost-usd 4
```

This plans grading without making model calls; add `--execute` to run it.
Omit `--answers` only when the answers to grade are in the source run's own
`state.json`. Output must be separate from both input directories. The scorer
checks frozen input hashes and preserves completed grades on resume; uncertain
billed attempts require reconciliation before replay. The published comparison
used the default question/reference/answer inputs, without `--with-evidence`.

## Reader protocol

Since Full-v45, the reader uses stronger conversational context instructions: when a relevant
reply lacks its initiating question, the answerer reads adjacent chunks even
if another candidate looks plausible. It checks which turn owns an attached
description and answers questions about a work's content with its supported
subject or premise. These remain prompt instructions within the existing
eight-tool/nine-model-call budget. Those reader changes left models, judge and
ingestion generations unchanged; prompt changes require a new immutable identity.
Full-v46 inherits that reader, including PR593, and adds new `desc-prompt-v2`
visual readings, so its ingested image representations can differ.

The Full-v45 reader additionally preserves source-qualified restrictions under informal
question wording, checks object kind/medium and unnamed references, and combines
concrete subjects from owned images with source text. It prefers compact requested
values with affirmative qualifiers. These instructions contain no named answers
or source labels; the draft's targeted and full regression results are separate
from the protocol's offline checks.

For emotional recall it includes attitudes conveyed by a person's own clauses
and distinguishes the time of the attitude from a future event it concerns,
while preserving identity, subject and time scope. No expected state names are
provided. The broader failed completeness candidate is not retained.

Since Full-v45, the reader omits repeated output JSON Schemas from the reader's displayed
tool catalog while retaining full inputs and result contracts. Public schemas,
runtime validation and retrieved evidence remain complete. This is a prompt-size
change, with no score or latency improvement established by offline checks.

The reader-only PR593 checkpoint consolidates completeness reminders, preserves
concrete requested values and continues bounded adjacency only when needed.
That checkpoint retains the v45 family and identical processing/image profile for retained
store comparisons; each prompt has a distinct saved hash/fingerprint. Quote that
fingerprint in results. Prior-prompt runs remain inspectable/summarizable, but
cannot resume under a different prompt. Prepare a separate reuse-ingestion fork;
never edit a finished run's identity. No new score is established by this change.

This directory contains the unshipped full-system LoCoMo adapter. It does not vendor or
auto-download LoCoMo. Supply the exact pinned `locomo10.json` only after confirming its
CC BY-NC 4.0 terms.

Install the repository plus deterministic scorer dependencies:

```bash
uv sync --extra benchmark
```

Plan source-image preparation first. Without `--execute` this creates no files
and makes no source HTTP or provider call; the limits below are admission
ceilings, not a cost estimate:

```bash
uv run --extra benchmark python -m benchmarks.locomo prepare-images \
  --dataset /absolute/path/locomo10.json --tier smoke \
  --cache /private/locomo-image-cache --output /private/locomo-image-inputs \
  --max-conversions 1000 --max-cost-usd 10
```

To execute, add `--execute` and configure `REMEMBERSTACK_MISTRAL_OCR_API_KEY`
and `REMEMBERSTACK_IMAGE_DESCRIPTION_API_KEY`. The shared converter sends
original JPEG/PNG bytes to Mistral OCR and Luna vision (low reasoning,
Flex then standard OpenAI). It receives no question or reference answer.
`--workers` defaults to two images, each with its two native conversion lanes.
Successful independent lanes are cached by original image hash and native
settings, so retrying a failed vision lane does not repeat successful OCR.
The cache-absolute attempt/cost ceilings include failures and prior invocations;
already admitted calls finish and may exceed the reported-cost admission stop.
OCR uses its configured page-price meter, while vision records returned usage.
An unresolved interrupted attempt stops automatic paid replay for inspection.

Inaccessible remote originals fail by default. Explicit `--allow-unavailable`
records typed fetch/format failures and visible coverage markers. It never
allows a provider failure or missing conversion file to become a silent
caption-only result. The summary reports converted/unavailable counts. Keep
the private immutable bundle: it includes original pixels, native conversion
provenance, binary assets, and accounting. A reusable input bundle must cover
the same dataset and selected samples; the development and publication tiers
both select all ten conversations.

Once a bundle exists, preparation is local and makes no API or model call:

```bash
uv run --extra benchmark python -m benchmarks.locomo prepare \
  --dataset /absolute/path/locomo10.json \
  --tier smoke \
  --protocol full-v50 \
  --images /private/locomo-image-inputs \
  --output .benchmark-runs/locomo-smoke
```

The harness validates the pinned bytes, renders session documents, and fingerprints the
eight-question smoke plan. `--protocol` is prepare-only. Every later stage
reads the immutable `full-v50` choice from `run.json`. Full-v50 requires the
current (D163) query-surface manifest; a deployment serving another manifest
fails the surface check before benchmark execution. Review
[`locomo_benchmark_design.md`](../../plan/designs/locomo_benchmark_design.md).

The run contains its own `image-inputs/` copy. Its index and every original and
converted reading are hash-checked; changes to an ambient cache cannot alter
prepared input. Every source image requires a frozen reading or an explicitly
recorded unavailable-original marker. OCR/vision text retains its sample,
session, turn, speaker and image ordinal beside the source dialogue. Derived
image text is labeled, including observations versus interpretations. Session
documents remain ordinary E0 Markdown inputs; the archived native image source
maps are audit records, not Markdown's native source-origin labels. Standard
run-directory GCS backups include this complete input and accounting snapshot.
Changed image input requires a new run and fresh ingestion. The answer
template remains the selected baseline plus calendar clarification.
The primary judge retains the historical branch's explicit core-fact semantic policy:
an answer is correct when it identifies or encompasses the reference's core
fact, entity, date or event. Synonyms and additional context do not invalidate
that match. A contradiction, fundamentally different fact/entity/time or
missing/Unknown answer is wrong. Equivalent calendar and relative dates are
accepted without a fixed date-error tolerance. Luna high still judges; old
Sol grades are not relabeled. This is a new protocol identity, not a new score.

Full-v47 through Full-v50 ask the answerer to give its best-supported answer to every scored
question, including a qualified inference when evidence is indirect. It forbids
terminal abstentions such as `Unknown`; uncertainty belongs in `likely` or
`possibly` attached to an actual answer. The prompt still forbids invented source
details, preserves entity/time constraints, and exposes no reference answers.
This is benchmark answer-agent policy, not a change to engine evidence or typed
negatives. Relative-date answers name an explicit calendar date, range, or period
using the source timestamp at supported precision. Models, retrieval depths,
and call/cost guards are unchanged. Noncompliant model outputs and infrastructure failures remain visible;
the harness never fabricates an answer to replace them. Prepare a new run for
this protocol; preserve old answers and fingerprints. This prompt change adds
no cross-revision ingestion-adoption command or compatibility contract.

V17 must ingest into a fresh store built from the repository revision recorded
in `run.json`. Store backups protect interrupted work and allow restoration of
that exact run; they are not a license to carry ingestion across a changed
pipeline contract.

LoCoMo supplies session wall times without a timezone. The current adapter treats those values
as UTC in this adapter only, records `source_timezone_basis=assumed_utc` in
`documents.json`, discloses the assumption in each rendered document, and
forwards the aware timestamp to ingestion. RememberStack's general SDK and API
remain strict: arbitrary naive or non-UTC source timestamps are rejected.

V17 uses the ordinary public `claims_and_sources_context` operation as its first-recall path:
independent semantic and BM25 claim search plus live-confirmed semantic and
BM25 source-chunk search. The durable trace keeps each complete envelope. The
repeated answer-agent prompt removes rank-score bookkeeping and empty
containers so retrieved evidence does not get crowded out by audit metadata.
Freshness, hydration-drop counts, and meaningful default-valued fields remain
visible.

V17 requires the shortest phrase that fully names the requested entities or
values and forbids explanations or reasoning. Its `answer_word_cap` is a
persisted, fingerprinted protocol field, but the protocol leaves it unset: the
prompt renders no word-count sentence and the runner applies no
word-count guard. The two-retry malformed-completion allowance remains shared
across the answer loop, including a completion returned before the first tool
call.

If the trace contains only identity or metadata reads, v17 rejects terminal
`Unknown` until the agent attempts one ordinary content-bearing testimony,
fact, context, primitive, row-returning query, or P3 search/read. The guard uses
the existing call and cost budgets and records `unknown_guard_retries`; it does
not grant an extra retry budget.

V17 also fingerprints D100 entity resolution: one match-biased simple-model T4
call sees the complete bounded candidate snapshot and returns a supplied
candidate id or `new`. There is no insufficient-evidence result or
confidence-routed frontier call.

V24 fingerprints D107 WP-T.4: extraction teaches all four temporal kinds,
open-ended state windows, and full source timestamps. Relative hour offsets
use the source instant; missing or unrepresentable times remain unknown.
The extractor generation and protocol identity roll; the fact schema is unchanged.

V23 fingerprints D107 WP-T.0b: the query space exposes the same canonical
half-open bounds as `memory_v1.canonical_bounds` and `claims_canonical`, and
`examples.claims_as_of` overlaps those bounds and counts unknown precision by
precision alone. Ingestion, adjudication, and the library `claims_as_of` path
are those of v22; the surface manifest hash rolls.

V22 fingerprints D107 WP-T.0a: the observation adjudicator and `claims_as_of`
compare canonical half-open bounds (a day is the whole calendar day, an
instant a non-empty point, adjacent units do not overlap); everything else is
v21's.

V21 fingerprints the D106 observation adjudicator: dated events with disjoint
resolved windows never collapse onto or supersede each other (they may only
contradict or stay distinct), a dated event is never `evidence` for an undated
statement (nor the reverse), open-ended windows stay unbounded, and the verdict
prompt shows when each statement was said and what time it is about. The
`adjudicate_observations` component version pins
that generation; the dataset, rendered documents, retrieval surface, answer
and judge prompts, budgets, and scoring are those of v20. V20 and v21 scores
are directional, not a one-variable comparison — the fact layer a v21 store
serves differs from a v20 store's.

Build the image from the revision under test — Compose otherwise serves the
published release image, and the harness refuses to run against an engine whose
stamped revision does not match the prepared run:

```bash
REMEMBERSTACK_BUILD_REVISION=$(git rev-parse HEAD) docker compose build
docker compose up --detach
```

`ingest` runs a provider preflight (one chat call, one embedding call) after its
authorization guards and before any upload, so a bad credential fails in seconds
instead of surfacing later as per-stage dead-letters.

The stock Compose deployment now includes all eleven continuous E/P1 workers. After ingesting one
isolated conversation and waiting for them to settle, settle identity convergence and record
it as in [Identity settlement](#identity-settlement) below (`answer` refuses a sample without
it), then publish the aggregate projections once:

```bash
docker compose --profile operations run --rm projections
```

### Identity settlement

Before projections, settle identity convergence and record it
([design §5.1](../../plan/designs/locomo_benchmark_design.md#51-identity-settlement-d166)).
The settle command runs in the deployment's API container; an identity
snapshot, taken just before and just after it, is one read-only SQL statement
that the harness prints and `psql` runs in the PostgreSQL container:

```bash
uv run --extra benchmark python -m benchmarks.locomo identity-report-sql \
  --deployment "$REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID" > identity-report.sql
snapshot() {
  docker compose exec -T postgres sh -c 'psql --username "$POSTGRES_USER" \
    --dbname "$POSTGRES_DB" --no-psqlrc --tuples-only --no-align --quiet \
    --set ON_ERROR_STOP=1' < identity-report.sql
}
snapshot > conv-26-pre-settle.json
docker compose exec -T api remember ops converge-identities \
  --deployment "$REMEMBERSTACK_SELFHOST_DEPLOYMENT_ID" \
  --until-settled --max-wait-s 1800 > conv-26-settle.json
snapshot > conv-26-post-settle.json
uv run --extra benchmark python -m benchmarks.locomo settle \
  --run .benchmark-runs/locomo-smoke \
  --sample conv-26 \
  --report conv-26-settle.json \
  --pre-settle conv-26-pre-settle.json \
  --post-settle conv-26-post-settle.json \
  --execute
```

`settle` accepts only a settled report (`settled = true`, no parked or
unparked requests, `stopped_because = null`) under the protocol's pinned
identity generation, and two snapshots of the deployment the sample was
ingested into. It checkpoints the
report, its SHA-256 and both snapshots; answering refuses a sample without
them. `summarize` reports them per sample under `identity_settlements`:

- from the settle report: merges, cannot-links, outcomes by kind, current
  guard refusals by guard, and the settle command's own Jev calls and spend;
- from each snapshot: active and merged entities, the `recognition_basis`
  distribution, every merge with both canonical names, the `guard_merged`
  pairs, the current guard refusals (D166 §8.3's query, under the pinned
  identity settings) with both names, and provider calls by ledger, stage and
  metering tier, with calls, calls made on a retried work attempt, failed
  calls, spend and median and 95th-percentile latency. Jev T4 is the worker
  tier `T4_small`; identity convergence is the worker tier
  `identity_pair_jev` and the surface call site `identity_convergence`.

A provider's own retries within one call, for example after a rate limit, show
only in that call's latency. Snapshots are taken before answering, so they
exclude answer-time spend.

The `answer` command then calls the public readiness endpoint. It refuses to run unless every
requested version completed the exact composed stages, live-graph readiness passes, and the P3
publication began after that work completed. It also requires the deployment's exact prepared
`surface_manifest_hash`, the canonical four public operation descriptors, the
fingerprinted complete answer catalog, and (D143) `GET /processing-layers`
reporting both the claims and the facts layer `enabled`: the protocol measures
every layer, so a deployment that switched one off or is still backfilling it
is refused, at ingest and at answer time. Before each
upload, the exact public `documents_live` to `document_versions_visible` join
must equal the run's durable lineage/version checkpoints (empty on a new
deployment), and every ingest must create a new version. The version relation
is used because `documents_live.current_version_id` remains null until content
is ready. Before answering, those exact checkpointed tuples must equal the
complete prepared sample.
There is no manual “index ready” acknowledgement.

Readiness also records the API process's current non-secret model configuration for operator
review. Those values are not processing-time provenance; freeze one Compose environment for the
run and retain the provider/cost artifacts.

The primary protocol uses a bounded answer agent over the complete public read
plane: four assured operations, seven direct primitives, seven open-query
operations, and list/search/read over the ordinary P3 mount. It does not read
Postgres, the object store, graph files, or internal handlers directly. Limits are
run-absolute: allow up to nine agent calls per selected question and one judge
call per answer. The shared evaluator-cost value is a reported-spend stop threshold: a completed
call can cross it, is recorded, and stops the run. Use the provider account cap as the hard
monetary boundary. If that leaves later questions unanswered, they remain visible as zero-scored
missing records; resuming them requires an explicitly higher threshold.

An answer-agent completion that is not a valid JSON step is retried at most
twice, whether it occurs before the first tool call or while reading retrieved
evidence. The two-retry allowance is shared across both positions. Every
attempt consumes the same nine-call per-question and run-absolute call budgets;
these are not extra calls outside the cap. Each item records reader-position
attempts in `reader_attempts` and pre-tool additional calls in
`first_step_retries`; the summary sums both signals separately. Plain provider
outages and judge failures are not retried.

The protocol pins Luna's reasoning effort to `high` for both answer and judge
calls and verifies the provider-reported model identity for both seats. Ambient
OpenRouter settings or model aliases therefore cannot silently change the
prepared protocol.

Corpus publication follows served versions automatically. Wait for each source's
`p3` readiness, then mount or copy the corpus bucket read-only as described in
[Filesystem views](../../website/src/app/docs/self-hosting/filesystem-views/page.mdx).
The normal operations command verifies/repairs the same live tree:

```bash
docker compose --profile operations run --rm projections
```

Pass its readable local directory to `answer --p3-root`. The runner resolves
`p3_path` through document search, obtains each exact version's marker, verifies
ready folder identities and streamed reader hashes, and stores a frozen inventory.
It rejects an unrelated publication or a changed/incomplete reading. There is no
global P3 snapshot version or pointer. The root starts at `llms.txt`; type/topic
indexes lead to copied originals and derivatives. Only the document suffix is
stable after type/topic/title moves.

### Scoring retained ingestion after a serving-only upgrade

Use `reuse-ingestion` to prepare a new current-code run over an already processed
conversation. First migrate its existing database with the normal setup command
and publish/verify its current projections. Do not rerun ingestion. Then run:

```bash
uv run --extra benchmark python -m benchmarks.locomo reuse-ingestion \
  --source-run /private/original-run --sample conv-42 \
  --output /private/current-serving-run --execute
```

This command makes readiness and query-surface requests, but no model call and no
upload. It requires identical document bytes, dataset selection, processing
generations, model bindings and per-version processing rows. Changed extraction
or embedding generations require a fresh ingestion instead. Current code/build,
public query-surface and exact live-document guards still apply.

The new run records the current serving revision and surface fingerprint. Its
`retained_ingestion` origin records the original processing revision/fingerprint
and hashes of the original configuration and state; their exact bytes are saved
under `provenance/retained-ingestion/`. Original files and results stay unchanged.
New answer/judge state starts empty. Ingestion is refused for the derived run.
Always derive from the original processing run, rather than another scoring fork.
Normal `summarize --run ... --run ...` can combine disjoint retained forks only
when their serving identities and original processing revision/fingerprint match.
Its summary retains all per-sample origins; mixing ordinary and retained runs fails.

Keep the matching P3 mount root and frozen dataset available to the new run;
this command does not republish or copy the mount. Record the sample's identity
settlement on the live store with `settle`, then use normal answer/judge or
`retrieval-ablation --profile full` with that run. Native store backups then name
the actual serving revision for restoration, while retaining the paid processing
origin. A partially prepared output is inspected and removed explicitly before
retrying; the command refuses a nonempty output. No automatic paid retry occurs.


## Retrieval-access ablations (development only)

The additive D124 runner reuses one completely processed current-protocol sample and
compares answer routes or full-surface prompt variants without re-ingesting it:

| Profile | Answer runtime | Available evidence |
| --- | --- | --- |
| `codex-p3` | native Codex subscription | local P3 filesystem only |
| `codex-p3-mcp` | native Codex subscription | local P3 plus read-only OSS MCP |
| `mcp` | OpenRouter Luna | read-only OSS MCP only |
| `mcp-p3` | OpenRouter Luna | read-only OSS MCP plus bounded P3-like tools |
| `full` | source-pinned canonical Luna | all 22 SDK/P3 tools, optional frozen `--answer-prompt` template |

The `full` profile keeps source models, retrieval budgets, judge and call limits
unless an explicit evaluation override is recorded;
it saves exact prompt bytes plus independent answers/traces/grades. Use a new
output for each template; identical inputs resume missing work. Provider routing
uses the canonical Flex-to-normal OpenAI allowlist, and HTTP timeout comes from
the saved source. Keep all trials and report them as development results.

For a retained source with older judge wording, explicitly pass
`--use-current-judge-prompt` to grade with the current canonical prompt. The
choice and effective prompt hash are frozen in the new identity; changing it
rejects resume. The source, golds, prior grades, ingestion contracts and all
other readiness/schema/provider guards remain unchanged. Without this option,
judge-wording drift remains an error. This is evaluation-only and requires no
re-ingestion. `--judge-model` separately selects the grader model.

This starts with OSS artifacts only. P3 is already an ordinary published
directory, so copy it from the benchmark host or restore it with the existing
OSS backup workflow; no UMC, RememberFS, FUSE mount, or new download service is
involved. For example, copy the live corpus and retain the matching run evidence:

```bash
rsync -a bench-host:/absolute/published/mount/p3/ /local/conv-42-p3/
test -s /local/conv-42-p3/llms.txt
```

Run one profile into its own empty output directory. The P3 argument is required
for `full` and profile names containing `p3`:

```bash
uv run --extra benchmark python -m benchmarks.locomo retrieval-ablation \
  --run /local/source-run \
  --sample conv-42 \
  --profile codex-p3 \
  --output /local/ablations/conv-42-codex-p3 \
  --p3-root /local/conv-42-p3 \
  --max-questions 20 \
  --max-agent-calls 40 \
  --max-judge-calls 40 \
  --max-evaluator-cost-usd 20 \
  --execute
```

Use the same command with a distinct output and another profile. The MCP
profiles need a worst-case nine answer-model calls per question, so use at least
`--max-agent-calls 200` for a 20-question run with interrupt headroom. These
ceilings are run-absolute authorizations, not first-N selectors; leave headroom
if you want an identical command to resume after an interrupted paid call.
Those profiles require the source deployment to be running and reachable
through the normal `REMEMBERSTACK_*` client environment. `mcp-*` answer calls
and every judge call use OpenRouter. `codex-*` answer calls use the operator's
existing `codex login` ChatGPT subscription and write a result-free action audit to
`codex-runtime-answer.jsonl`.

Native Codex is deliberately governed by the owner-selected instruction and
audit policy, not a hard filesystem/network security boundary. Inspect the
audit for parent traversal, writes, network use, or attempts to find evaluator
artifacts, then record its status:

```bash
uv run --extra benchmark python -m benchmarks.locomo \
  retrieval-ablation-review \
  --output /local/ablations/conv-42-codex-p3 \
  --status clean \
  --note "Reviewed every command and MCP action"
```

Run both Codex profiles under the same stable operator Codex configuration.
The current Codex SDK overlays the experiment MCP server but has no public
reset-to-empty option, so unrelated ambient tool schemas can remain visible;
any out-of-profile action fails the question and appears in the audit. The
runner does not copy or link ChatGPT subscription credentials into a separate
Codex home merely to hide those schemas.

Only compare `codex-p3` with `codex-p3-mcp`, and `mcp` with `mcp-p3`, as causal
access changes. Cross-runtime scores are directional because native Codex has
its own agent loop and shell semantics. A Codex result with `audit_status`
`pending` or `invalid` is not comparable. The canonical protocol and
its source state are never modified by this command.

## D167 recognition qualification (`conv-42`)

The single paid run for D166 and D167
([design §8.2](../../plan/designs/locomo_benchmark_design.md#82-d167-recognition-qualification))
uses the recorded Full-v49 revision with the published run's answer settings.
For a Full-v50 development comparison against that baseline, use retrieval `k=50` and
`candidate_k=200` per channel, fixed at `prepare`, and `openai/gpt-6-luna-pro`
for the answerer and both judges, through the comparison controls of the
`full` profile (high reasoning and temperature 0 are that profile's fixed
values). It needs the owner's authorization of revision, call budget and spend
ceiling; the limits below are placeholders for it.

```bash
uv run --extra benchmark python -m benchmarks.locomo prepare \
  --dataset /absolute/path/locomo10.json --tier publication --protocol full-v50 \
  --retrieval-k 50 --retrieval-candidate-k 200 \
  --images /private/locomo-image-inputs --output /private/d167-qualification
```

Ingest `conv-42` alone into one fresh deployment of the prepared revision,
drain it, record its [identity settlement](#identity-settlement), then build
projections and the P3 mount as above. The protocol's own `answer` step does
not run, so `attest` checkpoints the settled sample's readiness and P3 evidence
without answering; the comparison re-verifies it live. Then answer and grade
with the native judge, and grade the same answers with the Mem0-style judge:

```bash
uv run --extra benchmark python -m benchmarks.locomo attest \
  --run /private/d167-qualification --sample conv-42 \
  --p3-root /private/conv-42-p3 --execute
uv run --extra benchmark python -m benchmarks.locomo retrieval-ablation \
  --run /private/d167-qualification --sample conv-42 --profile full \
  --answer-model openai/gpt-6-luna-pro --judge-model openai/gpt-6-luna-pro \
  --answer-workers 8 --p3-root /private/conv-42-p3 \
  --output /private/d167-qualification-answers \
  --max-questions 199 --max-agent-calls AUTHORIZED --max-judge-calls AUTHORIZED \
  --max-evaluator-cost-usd AUTHORIZED --execute
uv run --extra benchmark python -m benchmarks.locomo.mem0_style_judge \
  --run /private/d167-qualification \
  --answers /private/d167-qualification-answers \
  --output /private/d167-qualification-mem0-grades \
  --judge-model openai/gpt-6-luna-pro --sample conv-42 \
  --max-calls AUTHORIZED --max-cost-usd AUTHORIZED --execute
```

The run's identity report is `summarize --run /private/d167-qualification`'s
`identity_settlements["conv-42"]`.

## Sharded runs

Publication samples can run concurrently on independent hosts while preserving the required
per-sample deployment isolation. The harness accepts repeated `summarize --run` flags and
recomputes one full-manifest score from disjoint item records. See the
[`sharding/` operator guide](sharding/README.md) for balanced planning, the per-host driver,
collection, and merge validation.

Historical runs used earlier protocol identities. They are not executable
compatibility modes and are not comparable to the current protocol.
