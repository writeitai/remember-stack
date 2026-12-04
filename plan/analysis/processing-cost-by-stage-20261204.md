# Provider cost by ingestion stage

**2026-12-04 · Non-binding evidence for Autoboard `1b296702` and
`93b08b8d`.** The November ledger already attributes the largest line
item. Relation normalization consumed USD 0.695 of USD 1.738 on the 16
versions with successful billing outcomes. Extraction and grounding used
USD 0.518. The model-level total hid both because they use the same
generation model. This historical split identifies where to look for
savings while the December comparison is being measured.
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

## December 4 sandbox cohort

The shared runtime reported RememberStack `v0.22.14` at commit
`a14889fa5af96f3b3b7cf7962108c9b4459325ed`. The shipped runtime code matches
RememberStack main at `0b8de4c84` under `src/rememberstack`. Main added
calibration, release automation and their tests after the tag. The live
adjudication binding was Jev, text generation GPT-6 Luna, and embeddings
Qwen3 Embedding 8B. [Release][release], [shared-runtime deploy][deploy].

The first synthetic fixture, a 660-byte Markdown terminal handover, was
accepted by the public upload API at 11:30:52 UTC. Its meter delivery
subsequently parked with `control_plane_unavailable` before conversion.
The initial checkpoint found zero provider calls for this fixture. The
remaining uploads are held while the original receipt is checked.

[november]: https://github.com/writeitai/ultimate-memory-cloud/blob/d904017a2/design/analysis/paid-processing-margin-qualification-2026-12-03.markdown
[ledger]: ../../src/rememberstack/spine/migrations/versions/p0_02_0002_infrastructure_registries.py
[label]: ../../src/rememberstack/workers/p1.py
[normalize]: ../../src/rememberstack/workers/e3.py
[convergence]: ../../src/rememberstack/workers/identity_convergence.py
[release]: https://github.com/writeitai/remember-stack/releases/tag/v0.22.14
[deploy]: https://github.com/writeitai/ultimate-memory-cloud/actions/runs/47321269321/job/145007438785
