# Provider cost by ingestion stage

**2026-12-04 · Non-binding evidence for Autoboard `1b296702` and
`93b08b8d`.** The November ledger already attributes the largest line
item. Relation normalization consumed USD 0.695 of USD 1.738 on the 16
versions with successful billing outcomes. Extraction and grounding used
USD 0.518. Both use the same generation model. The same two stages led in
December's first-attempt sample of two short Markdown files, at 46% and
35% of their version-attributed provider cost.
[November cohort and billing outcomes][november].

## How to attribute a call

The engine records the owning job, attempt, stage, call key, native input
and output tokens, and USD on each `cost_ledger` row. Use the stage and call
key together. For example, a `profile:` call on the `label_relation` job
refreshes an entity's profile vector. The fact-label text itself is
deterministic, and the same job's `embed_facts:` calls embed the label.
Group resolver `T3` calls with embeddings and count the resolver's model
decisions as ingestion-time entity recognition. Periodic `converge_identities`
work can compare entities from many documents and has a deployment-level
job. Keep any such spend separate from the version-attributed denominator.
[Ledger schema][ledger], [fact-label handler][label],
[normalizer][normalize], [periodic convergence handler][convergence].

Join the ledger to `processing_state` on deployment and processing ID.
Resolve the version from the job's `payload.version_id`. For
`fact_application` targets, join `fact_applications.claim_id`, the incoming
claim, to its originating chunk and version. The first entry in
`input_claim_ids` comes from UUID-ordered evidence and can be an older
supporting claim. A reused incoming claim can itself have an earlier
origin. This is retrospective attribution by claim origin. A source
charge under D127 requires a dispatch-time binding and a closed attestation.
Join durable `managed_ingest_outcomes` by version and reconcile the call
count and USD against the raw ledger. Use normalized source tokens before
any minimum for the denominator. Native input can include repeated prompt
material. [Application snapshot][application-inputs], [D127 cost evidence][cost-evidence].

## November 26–28 reference cohort

A read-only December 4 regrouping recovered all 32,850 ledger rows and
USD 5.766767. All rows had native token counts and USD. Successful outcomes
covered 76,964 source tokens, with 467,507 source tokens across all 42
versions. The historical ledger has no calls that charge for generating
relation-label text or for periodic identity convergence.

| Stage | Calls, successful outcomes | Native input | Native output | Provider USD, successful | USD / million source tokens, successful | Provider USD, all outcomes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Relation normalization | 1,935 | 3,554,010 | 501,408 | 0.694633 | 9.03 | 2.001707 |
| Extraction and grounding | 476 | 2,421,859 | 431,062 | 0.518235 | 6.73 | 1.714807 |
| Entity recognition | 1,377 | 1,455,780 | 168,300 | 0.251253 | 3.26 | 0.838249 |
| Adjudication and supersession | 1,210 | 5,536,708 | 195,185 | 0.232534 | 3.02 | 1.103177 |
| Conversion and structure | 209 | 200,364 | 21,946 | 0.033928 | 0.44 | 0.084867 |
| Profile refresh | 2,406 | 517,763 | 0 | 0.005175 | 0.07 | 0.016917 |
| Embeddings outside profile refresh | 2,752 | 215,067 | 0 | 0.001763 | 0.02 | 0.007043 |
| Relation labelling | 0 | 0 | 0 | 0 | 0 | 0 |
| Periodic identity convergence | 0 | 0 | 0 | 0 | 0 | 0 |
| **Total** | **10,365** | **13,901,551** | **1,317,901** | **1.737521** | **22.58** | **5.766767** |

The incoming-claim join changed the attributed origin on 2,875 rows
relative to the first-supporting-claim join in the original readback.
Net spend attributed to failed versions rose by USD 0.000052. The 26
failed billing outcomes account for USD 4.029246, or 69.87% of recorded
provider cost, including recovery after terminal billing failure. The
November worker and connection-pool incident limits inference about
ordinary unbilled work.
[Incident and billing reconciliation][november].

## December 4 sandbox method

The shared runtime reported RememberStack `v0.22.14` at commit
`a14889fa5af96f3b3b7cf7962108c9b4459325ed`. Its engine source under
`src/rememberstack` matches RememberStack main at `0b8de4c84`. That main
revision adds calibration, release automation and their tests after the
tag. The live bindings were Jev for adjudication, GPT-6 Luna for text
generation and Qwen3 Embedding 8B for embeddings. Claims and facts were
enabled. [Release][release], [shared-runtime deploy][deploy].

The existing WriteIt.ai sandbox Project received four synthetic Markdown
documents and one edit through the normal upload API. The edit changed
one inspection day in a six-section register. It used the same lineage,
file name and title after the original completed its processing and
billing outcome. The 124-token handover used two admission deliveries
after a transient control-plane error, before any provider work. The
register lineage had retries after contention refreshing entity
profiles. The two compact fixtures give the first-attempt baseline.

Count source tokens by reading each full UTF-8 fixture, normalizing Unicode
whitespace and applying the bundled D123 `o200k_base` tokenizer. Use
the original length of each version, including the complete revised
register, as the denominator. The live sandbox posts legacy v3
character-based rated usage. Verify its actual charge separately on the
control plane by joining the outcome and rated usage on measurement ID.
The source-token ratios can inform a D127 cost-based quote. That path
requires a closed per-source attestation, with shared processing handled
as operator cost. [Tokenizer][tokens], [D127 cost evidence][cost-evidence].

### First-attempt sample

The atelier equipment record (84 source tokens) and the observatory signal
log (76) passed admission on the first delivery. Both reached full
pipeline readiness and have accepted successful outcomes and positive
control-plane processing charges. No provider call on either version has
a non-success outcome or a metered retry. Across 160 normalized source
tokens, their version-attributed provider cost is USD 0.008359.

| Stage | Calls | Native input | Native output | Provider USD | USD / million source tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Relation normalization | 12 | 21,930 | 2,271 | 0.003876 | 24.225 |
| Extraction and grounding | 4 | 12,921 | 2,638 | 0.002933 | 18.331 |
| Entity recognition | 11 | 5,925 | 926 | 0.001056 | 6.600 |
| Conversion and structure | 4 | 1,568 | 298 | 0.000306 | 1.913 |
| Adjudication and supersession | 2 | 3,913 | 232 | 0.000165 | 1.031 |
| Profile refresh | 18 | 1,795 | 0 | 0.000019 | 0.119 |
| Embeddings outside profile refresh | 19 | 574 | 0 | 0.000004 | 0.025 |
| Relation labelling | 0 | 0 | 0 | 0 | 0 |
| **Total attributed to the two versions** | **70** | **48,626** | **6,365** | **0.008359** | **52.244** |

Failed or uncharged versions account for 0% of the two documents'
recorded spend. Periodic identity convergence ran at deployment scope,
where a pair can span existing and newly created entities. The
whole-window readback below accounts for this operator spend.

### Full sandbox window

The read-only ledger snapshot covers 11:30:52–11:48:30 UTC on December 4.
The Project's five source versions use the source reference prefix
`cost-by-stage-20261204:`. All had a successful, complete, accepted legacy
outcome. Worker counts below show successful attempts and attempts that
scheduled a retry, matched by processing ID and attempt. The four first
ingests use the December 2 08:00 UTC source date. The register edit uses
December 3 08:00 UTC.

| Fixture | Source SHA-256 | Source tokens | Admission deliveries | Worker attempts succeeded / retry scheduled | Outcome completed (UTC) | Calls | Provider USD | Legacy charge (Credits) |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| Handover | `b5a1fa05927e369480518091ad50653a01d9cb36e8c6d5cb266280750489a84e` | 124 | 2 | 37 / 0 | 11:34:31 | 62 | 0.008862 | 0.020000 |
| Register | `fb0c59783524a58466d7a8bfb558dcfac17814e80069e7d3409709bff76d14ec` | 766 | 1 | 138 / 2 | 11:40:50 | 304 | 0.040588 | 0.081840 |
| Atelier | `b0baa97baf09ba1a8cabfb56414c32e68fe1a1e5816dfc6f6bfc28643b214e33` | 84 | 1 | 25 / 0 | 11:44:06 | 33 | 0.004252 | 0.020000 |
| Signal log | `ca31b26a0f01717d60407df1e2e09b04a89435f9cb7044a2f14d24f0f6724c89` | 76 | 1 | 25 / 0 | 11:43:55 | 37 | 0.004107 | 0.020000 |
| Register edit | `8c7087c7b47df06f754236c70e87fbcb35fbb83cd49f8e93ea4b03aae3f5581b` | 766 | 1 | 111 / 2 | 11:47:53 | 182 | 0.022590 | 0.081780 |
| **Total** | | **1,816** | **6** | **336 / 4** | | **618** | **0.080399** | **0.223620** |

The 1,816 source tokens give the denominator for the stage rates. The
periodic identity row uses the same denominator to show the effect of
allocating the window's shared cost to this workload.

| Stage | Calls | Native input | Native output | Provider USD | USD / million source tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Relation normalization | 111 | 202,493 | 28,924 | 0.037882 | 20.860 |
| Extraction and grounding | 28 | 102,527 | 19,644 | 0.022637 | 12.465 |
| Entity recognition | 76 | 57,776 | 8,132 | 0.010412 | 5.733 |
| Adjudication and supersession | 61 | 174,857 | 7,866 | 0.007342 | 4.043 |
| Conversion and structure | 25 | 8,424 | 1,943 | 0.001816 | 1.000 |
| Profile refresh | 172 | 27,181 | 0 | 0.000280 | 0.154 |
| Embeddings outside profile refresh | 145 | 5,224 | 0 | 0.000030 | 0.017 |
| Relation labelling | 0 | 0 | 0 | 0 | 0 |
| **Attributed to the five versions** | **618** | **578,482** | **66,509** | **0.080399** | **44.273** |
| Periodic identity convergence (deployment scope) | 80 | 99,323 | 3,198 | 0.004169 | 2.296 |

The raw ledger had 698 rows and USD 0.084568, with zero null cost or
token fields. The incoming-claim join moved 50 rows and USD 0.000066
from the original register to the edit, and four rows and USD 0.000004
from historical sources to the signal log. All rows matched Cloud Logging
`worker.run` on processing ID and attempt at `umc-llm-00106-sfw`.
The 80 convergence rows include 78 Jev pair calls and two profile-vector
calls. Fifty-eight pair calls touched an entity created during the
window. The remaining 20 compared two older entities. The
deployment-level work belongs to operator cost under D127's
source-attribution rule. USD 0.004169 of USD 0.084568 gives **4.93%** of
recorded provider spend in the full window.
[D127 cost evidence][cost-evidence].

Failed or uncharged source versions under legacy settlement account for
**0%** of the USD 0.080399 attributed to versions. Four first attempts
in fact labelling scheduled retries after their provider calls returned
success. The original register's two attempts posted eight embedding
and profile calls totaling USD 0.000013. The edited register's two
attempts posted eight calls totaling USD 0.000012. The handover,
atelier and signal log each recorded zero of these calls and USD 0.
Every version recorded zero calls and USD 0 on higher attempt numbers.
A read-only follow-up through **12:27:19 UTC** found zero calls and USD
0 for each version after its precise `managed_ingest_outcomes.completed_at`
timestamp.

D127 collectability requires dispatch-time attribution and closed
per-source attestations. The shares collectable or unbilled under
D127 remain undetermined in this legacy sample. Total observed
provider spend stayed below the USD 5 ceiling with existing accounts.
The ledger records USD to six decimal places. Supplier invoices are
needed to qualify true costs and any spend missing from the ledger.

The original register made seven Selection calls and seven Claimify
calls. The edited register had seven corresponding chunks, numbered
0–6. Only chunk 3 changed content, embedding-input hash, Selection-input
hash and text-origin date. It made the edit's only chunk embedding and
Selection calls. Chunks 0–2 retained their Claimify input hashes and
made zero Claimify calls. Chunks 3–6 had new Claimify hashes and reran
that stage. Changed chunk 3 was within the preceding-eight reference
window of each unchanged chunk 4–6. They kept their text-origin
dates and caused zero chunk embedding or Selection calls. The edit
cost USD 0.022590 by version attribution. [D56 reuse contract][reuse-rule].

## Ranked savings experiments

Use the four first ingests for the scenarios below. They contain 1,050
normalized source tokens, 436 calls and USD 0.057809 in recorded
version-attributed provider cost through their initial completions.
That includes eight calls costing USD 0.000013 across the original
register's two failed first attempts. There is zero spend on higher
attempt numbers or late rows in this baseline. The normalization
experiment can run independently, and the recognition estimate depends
on D167 qualification. The ranges are targets for measurement. The Luna
scenarios price only removed
input at the dated uncached USD 0.10 per million native input tokens
and hold output fixed. Actual cached pricing and provider usage can
change the savings. [Dated provider rates][november].

| Rank and experiment | Estimated provider savings per million source tokens | Quality risk and effort | Autoboard |
| --- | ---: | --- | --- |
| 1. Share or shorten the relation-normalization instructions. Test a compact prompt before batching independently keyed claims. | **USD 3.26–5.21** if this removes 25–40% of the 136,812 input tokens across 75 calls. | Medium effort. Check omissions, attribution, predicates, temporal scope and context references per claim. A batch must keep per-claim provenance and retry behavior. | `c38e05ee` |
| 2. Measure the Jev recognition cut in the existing D167 plan. Account for D166 identity settlement and consequent reprocessing. | **USD 4.95–7.09 gross** versus the 71 Luna T4 calls at USD 0.009698, assuming one Jev pass with 1–2× their 53,614 input tokens at the direct TypeSafe tariff of USD 0.042 per million native input. Deduct added convergence and repair. Use provider-reported USD for an OpenRouter qualification. | Low incremental measurement effort within the D167 rollout. Recognition errors can fragment entities or merge unrelated ones. Use D167's precision, reuse and retrieval gates and report the net provider delta after settlement. | `403fe164` |
| 3. Render a source interval once when Claimify repeats it in the chunk bundle, focus or passage catalog. Keep the labels required for grounding. | **USD 0.82–1.37** at a 15–25% reduction in the 57,721 input tokens across 11 Claimify calls. | Low to medium effort. Check exact evidence spans, omitted claims, cross-section and conversational references, and reuse on single-section edits. Declare any extractor-generation change and measure its one-time effect on reuse and inherited text dates. | `f4e439c0` |

Use the version-reuse and text-origin tests to check that each candidate
preserves paid-work reuse outside its declared change boundary. Under
Option C, while cost plus markup remains above any applicable minimum,
each dollar of successfully billed provider work removed lowers the
corresponding USD processing charge by USD 1.30 before tax. Shared
operator spend affects contribution separately. Representative document
mix, format expansion, supplier invoices, worker compute and payment fees
remain qualification inputs. [D56 reuse tests][reuse],
[D167 delivery plan][recognition], [D127 cost evidence][cost-evidence].

[november]: https://github.com/writeitai/ultimate-memory-cloud/blob/d904017a2/design/analysis/paid-processing-margin-qualification-2026-12-03.markdown
[ledger]: ../../src/rememberstack/spine/migrations/versions/p0_02_0002_infrastructure_registries.py
[label]: ../../src/rememberstack/workers/p1.py
[normalize]: ../../src/rememberstack/workers/e3.py
[convergence]: ../../src/rememberstack/workers/identity_convergence.py
[release]: https://github.com/writeitai/remember-stack/releases/tag/v0.22.14
[deploy]: https://github.com/writeitai/ultimate-memory-cloud/actions/runs/47321269321/job/145007438785
[tokens]: ../../src/rememberstack/core/managed_tokens.py
[cost-evidence]: https://github.com/writeitai/ultimate-memory-cloud/blob/d904017a2/design/designs/project-metered-billing.md#provider-cost-evidence
[reuse]: ../../src/tests/workers/test_reuse_lifecycle.py
[reuse-rule]: ../../CLAUDE.md#rule-4--a-new-version-costs-only-its-edit-d56
[recognition]: ../plans/conservative_recognition.md#work-packages
[application-inputs]: ../../src/rememberstack/spine/fact_application_inputs.py
