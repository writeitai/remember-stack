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
Resolve the source version from the job's `payload.version_id`. For
`fact_application` targets, join through the first input claim, falling
back to the application's claim, and take its originating chunk's version.
Join the durable `managed_ingest_outcomes` on that version and reconcile the
attributed call count and USD against the raw ledger. Record null usage,
unmapped calls, worker retries and late costs separately before computing
rates. Divide by the normalized source tokens before the former catalog
minimum. Native tokens are the provider's recorded usage across calls,
including repeated prompt material.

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
| Profile refresh | 2,434 | 523,283 | 0 | 0.005234 | 0.07 | 0.016917 |
| Embeddings outside profile refresh | 2,776 | 214,578 | 0 | 0.001756 | 0.02 | 0.007043 |
| Relation labelling | 0 | 0 | 0 | 0 | 0 | 0 |
| Periodic identity convergence | 0 | 0 | 0 | 0 | 0 | 0 |
| **Total** | **10,417** | **13,906,582** | **1,317,901** | **1.737573** | **22.58** | **5.766767** |

The 26 failed billing outcomes account for USD 4.029194, or 69.87% of
recorded provider cost. That figure includes spend during recovery after
terminal billing failure. The November worker and connection-pool incident
makes it unsuitable for estimating normal unbilled work.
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
after a transient control-plane error, before any provider work. Two
fact-label jobs for the original register retried after contention
refreshing an entity profile. The two compact fixtures give the
first-attempt baseline. The handover and the register lineage also show
the costs of a broader input and an edit.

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
tokens, their version-attributed provider cost is USD 0.008355.

| Stage | Calls | Native input | Native output | Provider USD | USD / million source tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Relation normalization | 12 | 21,930 | 2,271 | 0.003876 | 24.225 |
| Extraction and grounding | 4 | 12,921 | 2,638 | 0.002933 | 18.331 |
| Entity recognition | 11 | 5,925 | 926 | 0.001056 | 6.600 |
| Conversion and structure | 4 | 1,568 | 298 | 0.000306 | 1.913 |
| Adjudication and supersession | 2 | 3,913 | 232 | 0.000165 | 1.031 |
| Profile refresh | 16 | 1,377 | 0 | 0.000015 | 0.094 |
| Embeddings outside profile refresh | 17 | 556 | 0 | 0.000004 | 0.025 |
| Relation labelling | 0 | 0 | 0 | 0 | 0 |
| **Total attributed to the two versions** | **66** | **48,190** | **6,365** | **0.008355** | **52.219** |

Failed or uncharged versions account for 0% of the two documents'
recorded spend. Periodic identity convergence ran at deployment scope,
where a pair can span existing and newly created entities. The
whole-window readback below accounts for this operator spend.

[november]: https://github.com/writeitai/ultimate-memory-cloud/blob/d904017a2/design/analysis/paid-processing-margin-qualification-2026-12-03.markdown
[ledger]: ../../src/rememberstack/spine/migrations/versions/p0_02_0002_infrastructure_registries.py
[label]: ../../src/rememberstack/workers/p1.py
[normalize]: ../../src/rememberstack/workers/e3.py
[convergence]: ../../src/rememberstack/workers/identity_convergence.py
[release]: https://github.com/writeitai/remember-stack/releases/tag/v0.22.14
[deploy]: https://github.com/writeitai/ultimate-memory-cloud/actions/runs/47321269321/job/145007438785
[tokens]: ../../src/rememberstack/core/managed_tokens.py
[cost-evidence]: https://github.com/writeitai/ultimate-memory-cloud/blob/d904017a2/design/designs/project-metered-billing.md#provider-cost-evidence
