# D166 and D167 before and after: LoCoMo conv-42 and a brain re-ingestion

Status: complete (runs of 2026-12-06 and 2026-12-07). A conv-42 re-run is
planned once two engine changes are released: D171, one entity per document
and name ([#789](https://github.com/writeitai/remember-stack/pull/789)), and
a change to the merge job. It will route Jev through OpenRouter, where these
runs used TypeSafe's direct route.

The owner asked for two checks on D166 (periodic identity convergence with
auto-merge) and D167 (conservative recognition). First, that accuracy is not
significantly worse than before; the earlier setup was probably
over-optimized for LoCoMo. Second, that the system is much more efficient than
before, as designed. This record compares one release from before the change
with the engine that carries both. It runs the same inputs on the same kind
of host. The model bindings are the same except where the change itself
rebinds a tier: recognition moves from Luna to Jev (§1).

Brain content is private owner data. Only aggregate numbers appear here.

Terms used below:

- **Native judge** and **Mem0-style judge**: the LoCoMo harness's two graders
  of a finished answer. The native judge asks whether the answer conveys the
  gold answer. The Mem0-style judge applies a Mem0-inspired policy that
  accepts more answers; it is the published headline judge.
- **T0, T3, T4**: steps of the recognition cascade, which decides whether a
  mention is an existing entity or a new one. T0 replays a decision the same
  document already made, or mints an entity without asking a model. T3
  matches by profile embedding. T4 asks a model.
- **Settled**: the convergence job has no identity check left to run and
  nothing parked.

## Summary

| Question | Answer |
| --- | --- |
| Is accuracy not significantly worse? | **It is worse in this comparison.** 173 of 199 correct with the native judge (baseline 182) and 186 of 199 with the Mem0-style judge (baseline 191). The net losses are in multi-hop questions (4 under each judge), open-domain (3 native, 1 Mem0-style) and single-hop (2 native). The baseline is the published 2026-11-16 re-answer over older ingestion, with different documents, answer prompt and query surface, and each side is one answer run. The scores show a decline. They do not show how much of it D166 and D167 caused (§1.2, §2.1). |
| Is the system much more efficient? | **No.** Billed ingestion spend fell 23 % on conv-42 and 4 % on the brain corpus, while provider calls in the cost ledgers rose 31 % and 29 %. The brain figures are spend incurred up to an unfinished snapshot: identity checks were still open and 36 fact-adjudication rows had failed (§3.2). Fact adjudication got cheaper on both corpora. Recognition got cheaper on the brain corpus and 31 % dearer on conv-42. The additional spend on identity checks took back half to two thirds of what those two tiers saved (§2.2, §3.2). |
| What changed in identity? | **The tested bad-join patterns no longer match, and entities are now split.** On the brain corpus no entity has more than 16 spellings (before: up to 194), and the five alias patterns that matched 16, 44, 1, 0 and 2 entities before match none. That is a pattern count at an unfinished snapshot, not proof that no wrong join remains. Active entities rose from 1,910 to 7,455, the count observed at that unfinished snapshot. 89 merges had been applied. 659 further `same` verdicts at or above the merge bar, between active entities, had not; on their own they could remove at most 462 entities, a lower bound of 6,993 (§3.2). On conv-42 the two speakers are 37 and 19 active entities after settlement instead of one each (§2.3). |
| Why are entities split? | **On conv-42 three things add up (§2.3).** Recognition was unsure at Joanna's first decision in at least 19 of 29 documents and minted an entity. In 13 document-and-name pairs the same-document rule did not hold: they minted 99 entities where the rule allows 13. A race between concurrent matches explains it in the one document that was traced. The merge job joined 78 fragments; most verdicts with an unmerged one-mention entity stayed below its 0.80 bar, and its hub guard refused five pairs that map onto survivors which absorbed other fragments during the run. **On the brain corpus such pairs are rare** (42), and most of the growth is between entities with different names: merging every same-name group would still leave 6,115 entities, 3.2 times the "before" count (§3.2). |

The conv-42 run fails the pass criteria the D167 design set for itself (§2.4).

## 1. Setup

| Item | Value |
| --- | --- |
| Host | Throwaway `umc-locomo-gce-01` (c3-standard-8, 8 vCPU, 32 GB), created and destroyed with UMC's `infra/opentofu/locomo-bench-gcp` |
| "Before" engine | v0.22.18, `8dac2faa27a8f0736a59f617bbe61c5129a53b47`; the last release before D166 slice 2. D166 slice 1's convergence job runs as a dry run (auto-merge off, the shipped default) |
| "After" engine | engine source of v0.22.24 (c34605650), built at main f0a968982; GitHub release not yet published at run time (PyPI upload outage). The image was built on the host from `f0a9689822ae048972fcbf2eeda2bbc9e6860831` and stamped with that revision, because the Full-v49 harness refuses an engine built from another checkout. `c34605650..f0a968982` changes only `benchmarks/`, `plan/`, tests and website docs. The published image `ghcr.io/writeitai/remember-stack:0.22.24` (index digest `sha256:9d294c59fed468ea7a13e3b284d535e8b9ecd64dedaebd1b81ff7c5e37817e96`, linux/amd64 manifest `sha256:4c1d90a0f9c5bc1b4f91877fa6e7fbf69543babb6a7d1d2fb02b57a3da43d117`) resolved from the host; it was not the image that ran |
| Model environment | "Before": the Full-v47 protocol environment (`benchmarks.locomo.profile_environment full-v47`). "After": Full-v49. Both bind Luna 6 at low reasoning (Flex then OpenAI), Qwen3-Embedding-8B on Nebius and Jev for fact adjudication on TypeSafe's direct route, with `worker-llm` concurrency 40. Full-v49 adds the five identity settings (auto-merge on, both orders asked, Jev 1.14, merge bar 0.80, different bar 0.90) and drops `REMEMBERSTACK_OBS_SMALL_MODEL`, the Luna seat that generative T4 used |
| conv-42 inputs | The same 29 session documents in both runs: 335,505 bytes, identical SHA-256 per document |
| Image inputs | A Full-v46+ bundle (`desc-prompt-v2` readings), index SHA-256 `fe905871…`: 807 of 910 references converted, 103 unavailable. A fresh fetch from the bench host got 179 unavailable (mostly HTTP 403 and 429), 89 of them available in the 2026-11-10 bundle the baseline ingested. The 75 URLs that failed for transport reasons were restored from that bundle's frozen originals (`provenance: imported_source_snapshot`) and read again with the current prompt; policy refusals stayed unavailable. (179 and 103 count references and 75 counts URLs; the one-reference difference between them was not traced.) conv-42 has 7 of its 80 references unavailable, as in the baseline's bundle (one differs each way: D5:6 is a `data:` URL the current fetcher refuses, D18:8 is newly available). Readings cost $0.9148 in total. Archived at `gs://remember-stack-locomo-backups/experiments/d166-d167-eval-20261206/image-inputs-fe905871.tar.zst` |
| conv-42 "after" evidence | The run directory, answers with tool traces, both judges' grades and the identity snapshots: `gs://remember-stack-locomo-backups/experiments/d166-d167-eval-20261206/conv42-after-run-f0a968982.tar.zst` (1,238,898,714 bytes, SHA-256 `2566f316efe260d6064d7aba2c0c724d094a92f2af0c031a358d94dc36e5a432`). No brain data was archived |

### 1.1 Why "before" ingests through the SDK

The v0.22.18 harness pins Full-v47. Full-v47 requires the pre-D163 query
surface, and v0.22.18 serves the D163 surface, so its `ingest` command refuses
before upload. The "before" run therefore uploads the run's prepared session
documents through the same SDK call the harness makes, with the same
parameters, and measures ingestion only. It was not answered. The accuracy
baseline is the published 2026-11-16 result.

### 1.2 How "after" follows the baseline

"After" runs the README's D167 qualification procedure for conv-42 on
Full-v49: harness ingest, identity settle with snapshots, `attest`, answers
with the native judge, then the Mem0-style judge. Wherever the baseline's run
differed from the harness defaults, "after" uses the baseline's value:

| Setting | Baseline (2026-11-16) and "after" |
| --- | --- |
| Tier and profile | publication, `full` |
| Retrieval budget | k 50, candidate k 200 |
| Answer model | `openai/gpt-6-luna-pro`, high reasoning, temperature 0, 8 workers |
| Native judge | `openai/gpt-6-luna-pro`, high reasoning; same judge prompt and schema SHA-256 |
| Mem0-style judge | `openai/gpt-6-luna-pro`, policy `mem0-like-20261023-v1` (same policy SHA-256), without evidence |

Three differences remain and cannot be aligned:

- **Answer prompt.** The protocol pins it. Full-v49's prompt differs from the
  prompt of the baseline's re-answer run.
- **Ingested documents.** The baseline answered over retained Full-v45
  ingestion (engine revision `13ce4a52`). Its 29 session documents total
  228,381 bytes with the older image-reading prompt; 25 of the 29 differ from
  this run's.
- **Everything else released since 2026-11-16**, including the D163 query
  surface. The accuracy comparison therefore measures all of it, not D166 and
  D167 alone.

The harness reads the corpus filesystem from a directory. The engine's
`projections mounts` command no longer exists, so the corpus bucket was copied
to a directory, as the README's "mount or copy" step allows.

## 2. LoCoMo conv-42

### 2.1 Accuracy

The baseline is the conv-42 subset of the 2026-11-16 re-answer run. Its
per-question labels come from that run's retained answers and from UMC
`experiments/locomo-full-reanswer-20261116/paired-comparison.json`.

| Judge | Baseline | After | Lost | Gained |
| --- | ---: | ---: | ---: | ---: |
| Native | 182 / 199 (91.5 %) | **173 / 199 (86.9 %)** | 15 | 6 |
| Mem0-style | 191 / 199 (96.0 %) | **186 / 199 (93.5 %)** | 7 | 2 |

| Category | Questions | Native: baseline → after | Mem0-style: baseline → after |
| --- | ---: | ---: | ---: |
| 1 (multi-hop) | 37 | 29 → 25 | 35 → 31 |
| 2 (temporal) | 40 | 36 → 36 | 39 → 39 |
| 3 (open-domain) | 11 | 9 → 6 | 9 → 8 |
| 4 (single-hop) | 111 | 108 → 106 | 108 → 108 |

How much weight the drop can bear:

- **One run on each side.** An exact sign test on the changed questions gives
  p = 0.078 for the native judge (15 lost, 6 gained) and p = 0.18 for the
  Mem0-style judge (7 lost, 2 gained). How many labels flip between two answer
  runs of the same deployment was not measured.
- **Two answers failed with HTTP 500** and are scored as wrong, as the
  protocol requires: questions 0066 (already wrong in the baseline) and 0165
  (correct in the baseline). The API raised "PostgreSQL read concurrency
  limit reached before admission" on `GET /chunks/{id}/adjacent`. Brain
  batch A was ingesting on the same host at the time, and query embedding
  calls were taking a median of 15 to 20 s (§4), so this evaluation's own
  load may have caused them. Without question 0165 the sign tests give
  p = 0.115 and p = 0.29.
- **Two image references differ from the baseline's bundle.** Four questions
  cite D5:6 or D18:8 as gold evidence (0056, 0076, 0083, 0107). Only 0083
  changed label: it cites D18:8, which only this run's bundle has, and was
  lost under the native judge. This says nothing about the re-read images in
  the other documents (§1.2).

**What the tool traces show.** The analysis takes two things from each
question's saved trace: the largest `resolve_entity` result, and whether any
facts call carried an entity filter. In the baseline, the largest
`resolve_entity` result was one entity on every one of the 199 questions, and
each question made a facts call filtered to an entity. After, the largest `resolve_entity` result was 37
entities on 91 questions, 19 on 90, none on 17 and one on 1. The two sizes
equal the numbers of active Joanna and Nate entities (§2.3). One question
made an entity-filtered facts call; 124 made only unfiltered facts calls and
74 made none. The analysis does not check which name each lookup asked for,
which entities came back, or why the agent did not filter.

Retrieval still found most of the gold evidence. A gold turn counts as
covered when its text span overlaps a retrieved claim or chunk span. Two gold
turn references could not be located in the document text in either run and
are left out. Coverage is span overlap across all of a question's tool
responses. It does not show that the needed fact reached the final answer:

| Gold evidence coverage | Baseline | After |
| --- | ---: | ---: |
| Mean share of gold turns covered | 0.977 | 0.955 |
| Questions with every gold turn covered | 191 | 186 |
| Questions with no gold turn covered | 2 | 7 |

Every changed question, from its saved trace:

| Question | Category | Native | Mem0-style | Largest `resolve_entity` result after | Facts calls after | Gold coverage before → after | Note |
| --- | ---: | --- | --- | ---: | --- | --- | --- |
| 0001 | 1 | lost | same | 37 | unfiltered | 0.86 → 0.86 | |
| 0004 | 3 | lost | same | 37 | unfiltered | 1 → 1 | |
| 0010 | 1 | lost | same | 37 | unfiltered | 1 → 1 | |
| 0011 | 1 | gained | same | 37 | unfiltered | 1 → 1 | |
| 0023 | 1 | same | lost | 37 | unfiltered | 1 → 1 | |
| 0035 | 2 | lost | same | 19 | none | 1 → 1 | |
| 0041 | 2 | gained | gained | 37 | none | 1 → 1 | |
| 0053 | 1 | lost | lost | 19 | unfiltered | 1 → 1 | |
| 0054 | 2 | lost | lost | 37 | unfiltered | 0 → 1 | |
| 0058 | 1 | lost | same | 19 | none | 0.67 → 0.5 | |
| 0060 | 3 | lost | lost | 19 | unfiltered | 1 → 1 | |
| 0062 | 1 | lost | lost | 37 | none | 1 → 0.5 | |
| 0064 | 2 | gained | same | 19 | none | 1 → 1 | |
| 0074 | 1 | gained | same | 37 | none | 0.57 → 0.86 | |
| 0075 | 1 | gained | same | 19 | unfiltered | 1 → 1 | |
| 0078 | 1 | lost | lost | 19 | unfiltered | 1 → 1 | |
| 0083 | 1 | lost | same | 0 | unfiltered | 1 → 1 | cites D18:8 |
| 0084 | 3 | lost | same | 37 | unfiltered | 1 → 0 | |
| 0139 | 4 | lost | same | 0 | unfiltered | 1 → 1 | |
| 0165 | 4 | lost | lost | 19 | none | 1 → 1 | HTTP 500 on a tool call |
| 0167 | 4 | lost | same | 37 | none | 1 → 1 | |
| 0195 | 4 | gained | gained | 19 | none | 1 → 1 | |

Of the 15 questions lost under the native judge, 11 had every gold turn
covered after: 10 of them also in the baseline, and 0054 went from none to
all. 3 lost coverage (0058, 0062, 0084). None of the 15 made an
entity-filtered facts call. Neither did the 6 gained questions, and the one
question that did was correct in both runs. The traces therefore show a
changed retrieval path on 198 of 199 questions, losses and gains alike. They
do not show which losses that path caused.

16 questions became wrong under at least one judge. The immediate cause of
one, 0165, is the HTTP 500. The other 15 are not individually explained.

### 2.2 Efficiency: ingestion of the same 29 session documents (335,505 bytes)

| Measure | Before (v0.22.18) | After |
| --- | ---: | ---: |
| Provider calls in the cost ledgers, ingestion and settle | 7,831 | 10,255 |
| Spend (cost ledgers) | $1.0184 | $0.7863 |
| Wall time, upload start until the queue first emptied (periodic convergence job excluded) | 6 min 41 s, before the dead letters below were replayed | 15 min 18 s |
| Explicit identity settle | not run | 7 min 16 s, 30 convergence runs |
| `label_relation` dead letters (`ProfileRefreshContendedError`) | 52 of 921; their replay finished 14 min 26 s after the first row was enqueued | 0 |

Calls and spend by tier:

| Stage / tier | Before: model, calls, spend | After: model, calls, spend |
| --- | ---: | ---: |
| adjudicate_observations / fact_adjudication_jev | Jev 1.14.0, 1,342, $0.6076 | Jev 1.14.0, 597, $0.1232 |
| normalize_relations / normalize | Luna, 972, $0.1541 | Luna, 929, $0.1582 |
| ground_claims / decontextualize | Luna, 190, $0.1227 | Luna, 187, $0.1242 |
| extract_claims / selection | Luna, 237, $0.0754 | Luna, 227, $0.0776 |
| normalize_relations / **T4_small** (recognition) | Luna, **540**, $0.0290 | Jev 1.14.0, **384**, $0.0380 |
| structure (6 tiers) | Luna, 246, $0.0208 | Luna, 249, $0.0231 |
| converge_identities / **identity_pair_jev** (periodic job) | Jev 1.14.0, **35**, $0.0015 | Jev 1.14.0, **3,882**, $0.1906 |
| identity convergence, explicit settle | not run | Jev 1.14.0, **978**, $0.0473 |
| normalize_relations / T3 | Qwen embedding, 266, <$0.0001 | Qwen embedding, 381, <$0.0001 |
| other embeddings (chunks, claims, facts, profiles) | Qwen embedding, 4,003, $0.0073 | Qwen embedding, 2,441, $0.0039 |

- **Where the saving comes from.** Fact adjudication fell by $0.48. That is
  larger than the whole net saving of $0.23.
- **What it was spent on.** Jev identity pair checks rose from 35 calls to
  4,860 and from $0.0015 to $0.2379.
- **Recognition itself.** T4 made 29 % fewer calls and cost 31 % more
  ($0.0290 before, $0.0380 after). 62 mentions were minted from their names
  alone with no provider call. Recognition and fact adjudication together
  cost $0.48 less ($0.6366 before, $0.1612 after).
- **Wall time is confounded.** Embedding calls averaged about 6 s each during
  the "after" ingestion. The "before" run's latencies were not recorded, so
  the slowdown cannot be divided between the engine and the provider.

Answering was slightly cheaper than the baseline's: 732 answer-model calls
(baseline 792), 535 tool calls (593) and $2.8074 for answers and the native
judge ($3.0175).

### 2.3 Identity

| Measure | Before (v0.22.18) | After |
| --- | ---: | ---: |
| Active entities when processing finished | 176 | 351 |
| Active entities after settle | 176 | 283 |
| Entities with >30 / 11–30 / 2–10 distinct spellings | 2 / 1 / 63 (max 47) | 0 / 0 / 83 (max 4) |
| Merges | 0 (dry run) | 78, all automatic: 10 while ingesting, 12 more before the settle step, 56 during it (43 by the settle command, 13 by the periodic job beside it) |
| Joanna / Nate active entities | 1 / 1 | 37 / 19 |
| Merges into a Joanna / Nate survivor | 0 | 50 / 28 |
| Canonical names shared by two or more active entities | not measured | 13 names, 79 entities |

Recognition decisions in force:

| Decision | Before | After |
| --- | ---: | ---: |
| Document replay (T0) | 775 | 843 |
| Mint with no candidates (T0) | 152 | 128 |
| Mint from names only, no provider call | none (150 names-only T4 matches instead) | 62 |
| T3 match | 5 | 1 |
| T4 match | 514 | 54 |
| T4 match by confidence <0.5 / 0.5–0.7 / 0.7–0.9 / ≥0.9 | 3 / 18 / 188 / 305 | 0 / 37 / 11 / 6 |
| T4 new entity | 24 | 171 (169 `unsure`, 2 `new`) |

Convergence, after: 1,696 pair verdicts, of them 1,490 `same`, 100
`insufficient` and 106 `different`. 78 `same` verdicts merged and 66
`different` verdicts became cannot-links. Before, the dry run recorded 33
pair verdicts, all `different`.

**Why the speakers stay split.** The settle step reported `settled: true`
with nothing parked. 1,102 `same` verdicts led to no action; all but one of
them were below the 0.80 merge bar (median `p_same` 0.67). Among the entities
still named Joanna, 91 pairs have a verdict: 73 say `same`, and only 9 reach
0.80.
The hub guard refused 5 pairs at `p_same` 0.83 to 0.86; 4 refusals are
current, 3 between Joanna entities and 1 between Nate entities. There were no
closure-guard refusals.

**What is left apart.** The figures below come from an export of the same
store after settle. Each verdict's two sides are mapped to the surviving
entities. Mapped this way the verdicts cover 165 pairs of surviving speaker
entities, 124 of them Joanna pairs; the 91 Joanna pairs above are those with
a verdict directly between two surviving entities. An entity's count below is
its own row's `mention_count`. A merge does not add the absorbed entities'
mentions to the survivor, so the count is not the mentions a survivor holds.

Ten of the 56 surviving speaker entities absorbed others:

| Speaker | Survivor's own mention count | Entities it absorbed |
| --- | ---: | ---: |
| Joanna | 53 | 35 |
| Joanna | 44 | 7 |
| Joanna | 31 | 2 |
| Joanna | 35 | 1 |
| Joanna | 1, 1 and 1 (three survivors) | 3, 1 and 1 |
| Nate | 5 | 25 |
| Nate | 8 | 2 |
| Nate | 6 | 1 |

The other 46 absorbed nothing. 28 Joanna and 13 Nate entities among them
have a count of one: these are the unmerged one-mention entities. The other
five have counts of 31 and 11 (Joanna) and 24, 13 and 4 (Nate). Two patterns
keep them apart:

- **The hub guard's refusals map onto survivors that absorbed others.** All
  five refusal rows map onto pairs of surviving entities that each absorbed
  other fragments during the run. For Joanna the rows pair the survivor that
  absorbed 35 with those that absorbed 7, 2 and 1 (own count 35), and the
  survivor that absorbed 7 with the one that absorbed 2. For Nate the row
  pairs the survivor that absorbed 25 with the one that absorbed 2. Each
  row's verdict was `same` above the merge bar. The export does not show
  whether those merges came before the refusals, or whether the one refusal
  that is no longer current stood directly between the two survivors.
- **Unmerged one-mention entities score low.** 1,056 verdicts are between two
  different surviving entities of one speaker: 964 `same` and 92
  `insufficient`. 352 of the `same` verdicts have an unmerged one-mention
  entity on at least one side; their median `p_same` is 0.65 and 26 reach
  0.80. All 26 have no recorded outcome. That fits a verdict recorded
  against an entity that was absorbed later and mapped here onto its
  survivor, rather than one directly between the two survivors; the export
  does not show the original sides. 56 of the 92 `insufficient` verdicts also
  have an unmerged one-mention entity on at least one side. The other 612
  `same` verdicts have a median of 0.69, and 118 reach 0.80.

**Where the fragments come from.** A read-only follow-up on the same store,
made for the engine fix, counted recognition decisions by name. Its counts of
new entities add up to the 361 mints in the table above (128 + 62 + 171):

- Joanna has 466 decisions in force: 338 replays, 41 T4 matches, 86 `unsure`
  mints and one mint without a call. That is 87 new entities over 29
  documents. Nate has 399: 342 replays, 10 T4 matches, 46 `unsure` mints and
  one mint without a call, so 47 new entities.
- **Recognition is unsure across documents.** In at least 19 of 29 documents
  the first decision for Joanna was `unsure`, which mints an entity (the
  follow-up lists the first decisions of 28 documents). Minting when
  unsure is D167's design, which relies on convergence to merge the entities
  later. The 29 documents were uploaded within 16 seconds and processed in
  parallel, so how much evidence the other Joanna entities carried at that
  moment is not known.
- **The same-document rule does not hold.** 262 document-and-name pairs
  minted one entity and 27 minted none. 13 pairs minted 2, 2, 4, 5, 5, 7, 8,
  8, 10, 10, 12, 12 and 14: 99 entities where the rule allows 13.
  [#789](https://github.com/writeitai/remember-stack/pull/789) describes a
  mechanism and proposes the fix (D171, one entity per document and name).
  The follow-up traced it in the document that minted 14. Two mentions of
  one name in one document are resolved at the same time. The first commits
  a match to one entity; the second, working from an earlier snapshot,
  commits a match to another. The document then holds two entities for the
  name, and replay fails closed on the conflict. Later mentions of that name
  in the document go through the recognition cascade again, where an unsure
  T4 answer mints. The counts show that 13 pairs exceeded one mint. They do
  not show that this race caused every one of them.

### 2.4 The D167 design's pass criteria

The [conservative recognition analysis](conservative_recognition_split_early_merge_late.md)
§9.3 defines when a conv-42 run on the final protocol passes, and this run
followed that procedure (§1.2). A failed qualification is, by its §9.4, a
defect in the shipped system to be fixed forward.

| Criterion | Result |
| --- | --- |
| 1. At least 182 native and 191 Mem0-style | **Fails**: 173 and 186 |
| 2. Every newly wrong answer explained from its trace; a loss caused by identity fails the run | **Not met**: 15 of the 16 questions that became wrong under at least one judge are not explained from their traces. For 0165 the immediate cause is the HTTP 500. For the other 15 the traces show the changed retrieval path (§2.1) and nothing that tells an identity cause from answer variation |
| 3. Joanna and Nate each exactly one active entity after settle, no merge joining two different people, and no current guard refusal involving a speaker | **Fails**: 37 and 19 entities; 4 current hub-guard refusals, all between speaker entities. Whether a merge joined two different people was not verified: all 78 merges went into a survivor named Joanna (50) or Nate (28), and the names of the absorbed entities were not checked |
| 4. D22 same-name canaries stay at zero false merges | Not evaluated |

## 3. Brain re-ingestion

### 3.1 Corpus

The hosted brain was not built from one known snapshot. The §4.1 figures in
the
[conservative recognition analysis](conservative_recognition_split_early_merge_late.md#41-the-risk-d100-accepted-has-materialized-in-production)
come from a partially ingested, unpinned set of documents, including older
versions. They are reported for context only. The comparison ingests one
pinned snapshot twice, once on each engine, each into its own fresh private
deployment.

The brain's own sync script chooses the files, at pinned source commits. Each
file is ingested with that script's SDK call: the same source pair, tags,
living or snapshot mode and version reference. The script's whole selection
is 1,642 files, about 22 MB, which the evaluation's budget cannot cover
twice. The corpus is therefore a deterministic 2.56 MB subset: 85 files,
2,561,877 bytes, ingested in two batches. Batch B is uploaded after batch A
has finished processing. The selection rule and the pinned commits are kept
in the private operations repository's infrastructure history, with the
bench host's record; they are not reproduced here.

| Batch | Files | Size |
| --- | ---: | ---: |
| A: two long decision logs | 2 | 768 KiB |
| B: design documents | 83 | 1,733 KiB |

### 3.2 Aggregates, both batches

Both runs use `worker-llm` concurrency 40 and
`REMEMBERSTACK_E1_EMBED_BATCH_SIZE=16` (§4). The setting is identical in both
runs; the "after" engine now also caps each embedding request by tokens. Each
run uses a fresh private deployment on the bench host, which is destroyed
afterwards.

**Batch B's convergence did not finish.** The TypeSafe organization ran out
of API credits at 21:43 UTC on 2026-12-07, while the periodic job was working
through batch B's entities (§4). Every Jev call after that failed with
HTTP 402. The queue first emptied at 21:45 UTC, with all 85 files through
the pipeline. Replays of the failed fact-adjudication rows failed again until
21:48 UTC, and convergence runs went on without progress until 22:07 UTC.
The "after" column is the state when the host was torn down, not a settled
one:

- 2,324 identity check requests were open, none of them parked. A request is
  filed each time an entity's profile is published, so they include entities
  that had been checked before;
- 716 `same` verdicts at or above the merge bar had no recorded outcome. 659
  of them are between entities that are still active; they connect 707
  entities in 245 groups;
- 36 `adjudicate_observations` rows dead-lettered on the 402, and their
  replay failed the same way.

If every one of those 245 groups became one entity, 462 more merges would
leave 6,993 active entities. That bounds what the recorded verdicts could
merge. It is not a forecast: each merge re-checks profiles, cannot-links and
guards, and the open checks can nominate new pairs. The evidence supports the
unfinished count of 7,455 and no settled count.

Calls and spend come from the cost ledgers, which hold completed calls. The
Jev calls rejected with HTTP 402 are not in them, so "after" is the spend
incurred up to the snapshot, not the cost of a finished run.

| Measure | Before (v0.22.18) | After (convergence unfinished) |
| --- | ---: | ---: |
| Active entities | 1,910 | 7,455 observed at the unfinished snapshot; the recorded verdicts not yet applied give a lower bound of 6,993 (see above) |
| Entities with >30 distinct spellings | 35 (max 194) | 0 (max 16) |
| Entities with 11–30 spellings | 97 | 2 |
| Entities with 2–10 spellings | 804 | 1,167 |
| Canonical names shared by two or more active entities | not measured | 670 names, 2,010 entities (largest group 26) |
| T0 replays / T0 mints | 7,459 / 897 | 8,068 / 2,415 |
| Mints from names only, no provider call | none | 1,493 of the 2,415 |
| T3 matches | 23 | 34 |
| T4 matches / T4 new entity | 7,425 / 1,013 | 610 / 5,129 (4,903 `unsure`, 226 `new`) |
| T4 matches <0.5 / 0.5–0.7 / 0.7–0.9 / ≥0.9 | 317 / 1,523 / 2,263 / 3,322 | 0 / 321 / 208 / 81 |
| T4 matches that were names-only | 1,416 | 0 |
| Merges | 0 (auto-merge off) | 89, all automatic. 659 further `same` verdicts at or above the bar, between active entities, were not applied, so this is not the merge job's settled result |
| Convergence pair verdicts: different / same / insufficient | 8,306 / 29 / 7 (dry run) | 18,320 / 2,238 / 2,340 |
| Guard refusals | not recorded by this release | 0 |
| Provider calls / spend (cost ledgers) | 82,967 / $7.9207 | 106,876 / $7.6070 |
| T4 recognition calls / spend | 8,584 Luna / $0.9583 | 6,497 Jev / $0.4084 |
| Jev identity calls / spend | 9,709 / $0.6150 | 47,853 / $2.1527 |
| Jev fact adjudication calls / spend | 8,015 / $2.3406 | 4,020 / $0.5083 |
| Wall time, batch B upload until the queue first emptied, before any replay | 71 min | 133 min |
| Dead letters | 214 `label_relation`, replayed successfully (215 rows were replayed in all; the other one belonged to another stage) | 36 `adjudicate_observations` (TypeSafe 402); replay failed the same way |

Spend by tier:

| Stage / tier | Before: model, calls, spend | After: model, calls, spend |
| --- | ---: | ---: |
| adjudicate_observations / fact_adjudication_jev | Jev 1.14.0, 8,015, $2.3406 | Jev 1.14.0, 4,020, $0.5083 |
| normalize_relations / normalize | Luna, 11,774, $2.0740 | Luna, 11,407, $2.3316 |
| ground_claims / decontextualize | Luna, 1,617, $1.1180 | Luna, 1,618, $1.2825 |
| normalize_relations / **T4_small** | Luna, **8,584**, $0.9583 | Jev 1.14.0, **6,497**, $0.4084 |
| extract_claims / selection | Luna, 1,762, $0.6479 | Luna, 1,777, $0.7683 |
| converge_identities / **identity_pair_jev** | Jev 1.14.0, **9,709**, $0.6150 | Jev 1.14.0, **47,853**, $2.1527 |
| structure (6 tiers) | Luna, 1,386, $0.1010 | Luna, 1,409, $0.1197 |
| normalize_relations / T3 | Qwen embedding, 6,982, $0.0026 | Qwen embedding, 6,529, $0.0026 |
| other embeddings (chunks, claims, facts, profiles) | Qwen embedding, 33,137, $0.0632 | Qwen embedding, 25,766, $0.0328 |

- **Spend incurred is about level.** Recognition and fact adjudication cost
  $2.38 less; identity checks cost $1.54 more, with 2,324 check requests
  still open. The three Luna tiers (normalize, decontextualize, selection)
  cost $0.54 more for slightly fewer calls (14,802 after, 15,153 before),
  which this record cannot attribute.
- **One call is in no tier row.** The "before" total of 82,967 includes one
  failed Luna response at zero cost.
- **Jev latency.** T4 took a median of 147 ms (95th percentile 194 ms) and an
  identity pair check 141 ms (180 ms). On conv-42 the figures were 148 ms
  (181 ms) and 144 ms (185 ms).

Spot checks for the wrong-join shapes that §4.1 of the analysis lists as
examples. Each row counts the active entities whose aliases match the
pattern:

| Shape | Before | After |
| --- | ---: | ---: |
| Two or more differently numbered decisions | 16 | 0 |
| Two or more differently numbered items under any one prefix word | 44 | 0 |
| A shared control database together with per-customer or per-project databases | 1 | 0 |
| A command-line flag together with a generic access token | 0 | 0 |
| A generic access token together with an error-code-like alias | 2 | 0 |

The alias patterns are heuristics. They count candidates of each shape. A
count does not prove that every counted entity is wrong, and a zero does not
prove that no wrong join remains.

**Where the extra entities are.** A second read-only pass over the same
store, before teardown, gave these aggregates for "after":

| Measure | After |
| --- | ---: |
| Document-and-name pairs that minted one entity | 7,435 |
| Pairs that minted 2 / 3 to 5 / 6 or more (largest 7) | 30 / 10 / 2; 109 entities in all |
| Canonical names shared by two or more active entities | 670 names, 2,010 entities, 3,786 possible pairs |
| Of those 2,010 entities: with a published profile / in at least one pair verdict / holding one mention | 1,506 / 1,382 / 1,062 |
| Pairs of active same-name entities with a verdict | 1,331 of 3,786 |
| Stored pair verdicts, one row per pair | 22,898 |
| Nominated by spelling only / by vector only / by both | 20,412 / 1,704 / 782 |
| Verdicts between entities with different names, including entities merged since | 21,448: 18,292 `different`, 2,229 `insufficient`, 927 `same` (37 merged, 138 at or above the bar and not applied) |
| Verdicts between entities with the same name, including entities merged since | 1,450: 1,311 `same` (52 merged, 578 at or above the bar and not applied, 681 below it), 111 `insufficient`, 28 `different` |
| `unsure` mints with no candidate / at least one candidate from the exact-name blocking tier | 3,671 / 1,232 |

- **Few pairs exceed one mint here.** 42 document-and-name pairs minted 109
  entities, 67 more than one each. The aggregates do not show what caused
  them.
- **Most of the growth is between different names.** 2,010 of the 7,455
  entities share their name with another one. If every same-name group
  became one entity, 6,115 would remain, 3.2 times the "before" count. Three
  quarters of the `unsure` mints (3,671 of 4,903) had no candidate from the
  exact-name blocking tier, and no match was accepted. The aggregates cannot
  say how many of those entities are separate
  things that "before" had joined wrongly, and how many are aliases of one
  thing that are now apart.
- **The merge job compares mostly different names.** 94 % of the pair
  verdicts are between entities with different names, and 89 % of the pairs
  were nominated by spelling alone. Between same-name entities Jev answered
  `same` in 90 % of the verdicts, and 630 of those 1,311 reached the bar.
  2,455 of the 3,786 possible same-name pairs have no verdict.
- **37 of the 89 merges joined entities with different names.** Whether
  those are aliases of one thing was not checked.

### 3.3 Batch A alone, and run-to-run variance

Batch A was ingested twice on v0.22.18, in two fresh deployments on
2026-12-06. The first host was destroyed after batch A. The two "before" runs
give an observed range for one engine on identical input. Two runs are not a
measured variance.

| Batch A only | Before, run 1 | Before, run 2 | After |
| --- | ---: | ---: | ---: |
| Active entities | 852 | 845 | 1,939 |
| >30 / 11–30 spellings | 2 / 21 | 6 / 24 | 0 / 0 (max 3) |
| T4 matches / names-only matches | 1,432 / 914 | 1,635 / 926 | 1 / 0 |
| Mints from names only, no provider call | none | none | 991 |
| Merges | 0 | 0 | 54 |
| Numbered-decision joins | 9 | 13 | 0 |
| Provider calls | 19,472 | 20,972 | 23,086 |
| Spend | $1.65 | $1.82 | $1.78 |
| T4 recognition calls / spend | 1,736 Luna / $0.140 | 1,953 Luna / $0.154 | 539 Jev / $0.036 |
| Jev identity calls / spend | 1,138 / $0.069 | 1,230 / $0.075 | 10,252 / $0.488 |
| Jev fact adjudication calls / spend | 1,920 / $0.521 | 2,153 / $0.609 | 1,260 / $0.182 |
| `label_relation` dead letters, replayed | 228 | not recorded separately | 0 |

Batch A "after" took 51 min 3 s from upload until the queue first emptied. It ran
while conv-42 was being answered on the same host. The "before" time is not
comparable either: an embedding rate limit (§4) stalled one document for
42 minutes.

## 4. Findings

- **The TypeSafe organization ran out of API credits during batch B.** From
  21:43 UTC on 2026-12-07 every Jev call on TypeSafe's direct route returned
  HTTP 402 ("no available TypeSafe API credits"). Fact adjudication rows
  dead-lettered after three attempts and again on replay, identity checks
  recorded `identity_jev_unavailable` and waited for retry, and
  `converge-identities --until-settled` stopped with `no_progress`. This
  evaluation's ledgers price its Jev calls at $8.14 in total (87,587
  calls), $3.47 of it in the "after" runs (64,211 calls), where identity
  pair checks are the largest Jev tier. The
  account's balance was not checked before the run.
- **The same-document rule does not hold (new, "after").** 13
  document-and-name pairs on conv-42 minted 99 entities, and 42 pairs on the
  brain corpus minted 109, where the rule allows one each. In the one conv-42
  document that was traced, a concurrent match gave the document two entities
  for one name; replay then failed closed and later mentions went through
  the cascade again, where unsure answers minted. Whether that race caused
  every such pair was not established (§2.3, §3.2).
  [#789](https://github.com/writeitai/remember-stack/pull/789) proposes the
  fix as D171.
- **The hub guard's refusals map onto survivors that absorbed others (new,
  "after").** All five refusal rows on conv-42 map onto pairs of surviving
  entities of one speaker that each absorbed other fragments during the run,
  with `same` verdicts at 0.83 to 0.86. The export does not show whether
  those merges came before the refusals (§2.3).
- **The merge job compares mostly different names (new, "after").** On the
  brain corpus 94 % of the pair verdicts are between entities with different
  names, and 2,455 of 3,786 possible same-name pairs have no verdict (§3.2).
- **Entity lookups return many entities (new, "after").** Conservative
  recognition mints a new entity when it is unsure, and convergence then
  merges only pairs at or above 0.80. On conv-42 this leaves 37 Joanna and 19
  Nate entities after settle, and the largest `resolve_entity` result was 37
  or 19 entities on 181 of 199 questions (§2.1, §2.3).
- **The API answers HTTP 500 when its read slots run out (new, "after").**
  Two `GET /chunks/{id}/adjacent` requests failed with "PostgreSQL read
  concurrency limit reached before admission". Query embedding calls were
  taking a median of 15 to 20 s at the time, which is the likely reason slots
  were held. The answer runner records a failed tool call as a failed answer.
- **`run_shard.sh` calls a command that no longer exists (new, "after").**
  `benchmarks/locomo/sharding/run_shard.sh` runs `projections mounts --root`;
  the self-host entry point at `f0a968982` has no `mounts` command.
- **Fewer fact-adjudication calls may be a side effect of the split.** Jev
  adjudication calls fell 56 % on conv-42 and 34 % to 41 % on brain batch A
  (against its two "before" runs) for about the same number of claims. A likely reason is that a new observation meets
  fewer existing facts when its entity is a fresh fragment. This was not
  verified.
- **`label_relation` dead letters are gone.** On v0.22.18, `workers/p1.py`
  did not catch `ProfileRefreshContendedError`, while `workers/e3.py` did: 52
  of 921 conv-42 rows (53 of 856 in the superseded first run, §5) and 228 of
  2,667 rows in brain batch A's first run dead-lettered after three attempts
  and succeeded on `remember ops replay`. The "after" engine dead-lettered no
  `label_relation` row in any of its three ingestions. Its only dead letters
  are the 36 fact-adjudication rows that hit the TypeSafe 402.
- **Large embedding batches dead-lettered under a provider rate limit
  ("before").** Self-host `embed_chunk` sent up to 64 chunks per request and
  was not token-capped. On 2026-12-06 at about 23:30 UTC, OpenRouter's Nebius
  route for Qwen3-Embedding-8B refused requests above about 20,000 tokens
  with HTTP 429. The adapter classified this as an outage, so the batch was
  not split. It retried and dead-lettered one long batch A document twice.
  With `REMEMBERSTACK_E1_EMBED_BATCH_SIZE=16` in `.env` it succeeded.
  Both brain runs keep that setting, which changes only the number of
  embedding calls.
- **The embedding route was slow on 2026-12-07.** Embedding calls averaged
  about 6 s during ingestion and a median of 15 to 20 s for query embeddings
  while a second ingestion ran on the same key. All wall times and tool
  latencies in this record carry that provider effect.

## 5. Spend and host time

| Run | Provider spend |
| --- | ---: |
| Image readings | $0.91 |
| conv-42 before, first run (superseded: freshly fetched bundle) | $0.90 |
| conv-42 before | $1.02 |
| Brain batch A before, run 1 | $1.65 |
| Brain batches A and B before | $7.92 |
| conv-42 after: ingestion and settle | $0.79 |
| conv-42 after: answers and native judge | $2.81 |
| conv-42 after: Mem0-style judge | $0.03 |
| Brain batches A and B after (convergence unfinished) | $7.61 |
| **Total** | **$23.64** |

The first "before" conv-42 ingestion used the freshly fetched bundle (18
conv-42 references unavailable; 9 of the 29 documents differ). It cost $0.9009
for 7,298 calls and gave 151 entities. The run in §2 supersedes it.

The bench host ran three times: 2026-12-06 09:43 to 12:55 UTC, 2026-12-06
23:06 to 2026-12-07 02:30 UTC, and 2026-12-07 15:34 to 22:25 UTC. About two
hours of the third cycle were idle: 96 minutes while the operator's session
was suspended, and about half an hour at the end. Each cycle ended with the
host, its disk and its service account destroyed; the private evaluation
deployments were destroyed with it.
