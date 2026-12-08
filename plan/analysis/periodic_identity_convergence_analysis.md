# Periodic identity convergence decided by Jev (D166) — analysis

**Status:** analysis supporting [D166](../../decisions.md#d166-periodic-identity-convergence-decided-by-jev-with-a-pair-decision-log).
Non-binding. The binding contract is
[`periodic_identity_convergence_design.md`](../designs/periodic_identity_convergence_design.md).
**Date:** 2026-11-30. **Note, 2026-12-03:** the owner's simplification (§13) removed
fact consolidation (§6's consolidation costs, §9's consolidation bullet, §11), principal
attribution, the merge-order sequence and `keep_apart`'s automatic reversal (parts of
§12). Those passages are kept as the record of what was weighed; the design is binding.
**Note, 2026-12-08:** D172 superseded four things this analysis assumes: one merge
bar for every pair, a hub guard that also refuses two entities with the same name,
asking both record orders for every pair, and ordering equally similar spelling
candidates by entity id. The first evaluation on real data showed the first two keep
the job from joining the duplicates D167 creates, the third doubles the cost of pairs
that cannot merge, and the fourth leaves which pairs are compared to chance; evidence and the current
rules are in the [same-name merge bar analysis](same_name_merge_bar.md).
**Scope:** post-hoc identity convergence only ("are these two existing entities one
referent?"). Recognition — how a new mention is attached to an entity by the
T0–T4 cascade in [`spine/resolver.py`](../../src/rememberstack/spine/resolver.py) — is
explicitly out of scope and unchanged; it is the subject of a separate later
decision (Design B, D167).

## 1. The problem in plain language

RememberStack keeps one **entity** row per real-world thing (a person, a company, a
product, a document, an event). Text names things inconsistently, so the engine
decides identity in two places:

1. **Recognition.** When a claim mentions "Caroline", the resolver
   ([`CascadeResolver`](../../src/rememberstack/spine/resolver.py)) gathers candidate
   entities by exact name (T0), spelling similarity (T1, trigram) and sound-alike
   spelling (T2, phonetic), accepts a lone candidate whose profile embedding is very
   close (T3, cosine ≥ 0.88), and otherwise asks one LLM selection call (T4,
   match-biased per D100). D102 replays a T4 match for later exact repeats of the same
   name inside one document. Recognition sometimes mints a second entity for a thing
   that already exists, for example when the first entity had no facts yet.
2. **Post-hoc convergence.** Later, when an entity has accumulated facts, the engine
   should notice that two entities are one referent and merge them. Today this is
   D21/D99 *neighbourhood convergence*, refined in execution by D164.

D166 replaces the second mechanism. Two independent defects motivate it: **cost
grows with the size of every document, not with what changed**, and **the deciding
signal (profile-embedding cosine) measures topical relatedness, not identity**.

## 2. How convergence works today

### 2.1 Where it runs

[`ConvergingProfileRefresher`](../../src/rememberstack/spine/profile_convergence.py#L11-L90)
wraps the profile refresher. After `EntityProfileRefresher.refresh_many` returns, its
[`_converge`](../../src/rememberstack/spine/profile_convergence.py#L79-L90) passes every
result with `has_evidence=True` to
[`EntityClusterer.recluster_entities`](../../src/rememberstack/spine/clustering.py#L63-L305).
Note the filter: **every refreshed entity that still has evidence** is nominated,
including entities whose profile did not change (`updated=False`).

The stock self-host composition
([`selfhost.py:1828-1836`](../../src/rememberstack/profiles/selfhost.py#L1828-L1836))
builds that wrapper with `ClusterConfig()` defaults and hands it to these worker
stages, all of which converge inline before the task can finish:

| Stage / caller | Call site | Breadth of the nominated set |
|---|---|---|
| `adjudicate_observations` entity flush | [`e3.py:643-652`](../../src/rememberstack/workers/e3.py#L643-L652) | one entity, once per entity per document version |
| `adjudicate_supersession` | [`e3.py:749-758`](../../src/rememberstack/workers/e3.py#L749-L758) | every endpoint of every relation of the version (document-wide) |
| `reconcile` (normal, deleted-testimony and archive branches) | [`reconcile.py:266`](../../src/rememberstack/workers/reconcile.py#L266), [`:387`](../../src/rememberstack/workers/reconcile.py#L387), [`:499`](../../src/rememberstack/workers/reconcile.py#L499) | every fact endpoint whose support or validity was recounted (document-wide) |
| `label_relation` | [`p1.py:253-264`](../../src/rememberstack/workers/p1.py#L253-L264) | every relation and observation of the document (`document_fact_ids`) |
| support-withdrawn review verdicts inside `reconcile` | [`review.py:330`](../../src/rememberstack/spine/review.py#L330) | the reviewed fact's endpoints |

Archive ([`selfhost.py:2180`](../../src/rememberstack/profiles/selfhost.py#L2180)),
forget ([`selfhost_forget.py:72`](../../src/rememberstack/profiles/selfhost_forget.py#L72)),
merge, unmerge, human merge review and setup backfill already use the **base**
refresher, so in the shipped composition they publish profiles without nominating
anything. A document version therefore triggers three document-wide convergence
passes (supersession, reconcile, label) plus one per entity at observation flush.

### 2.2 What one convergence pass does

For each nominated entity the clusterer loads every distinct alias spelling
(`_SELECT_ENTITY_LEMMAS`). **Each spelling is its own decision.** For one spelling it:

1. *Gathers* the 1-hop neighbourhood: every active or merged entity with an alias
   whose trigram similarity to the spelling is ≥ 0.3 or that shares a phonetic code
   (`_GATHER_NEIGHBORHOOD_MANY`, GIN-indexed since D164).
2. *Attests* every member's profile under evidence locks and reads its profile
   embedding.
3. *Decides* with **hierarchical agglomerative clustering** (HAC) on profile-embedding
   cosine distance, centroid linkage, cut at `distance_cut = 0.15`
   ([`_hac_pieces`](../../src/rememberstack/spine/clustering.py#L883-L965)). In plain
   language: repeatedly glue together the two closest groups of entities whose average
   profile vectors are within cosine distance 0.15, until no pair is that close; each
   resulting group is "one entity".
4. With `auto_merge_enabled=False` (the default, and the only value the stock profile
   can produce, see [`model/clustering.py:16-30`](../../src/rememberstack/model/clustering.py#L16-L30)),
   every multi-entity group becomes a `merge_cluster` row in `review_queue`
   ([`_queue_for_review`](../../src/rememberstack/spine/clustering.py#L704-L804)). With
   it enabled, small groups are merged automatically and merged members that the
   joint decision disagrees with are split back out
   ([`_split_disagreeing_members`](../../src/rememberstack/spine/clustering.py#L596-L642)).

A human verdict is applied by
[`ReviewQueue.decide_merge`](../../src/rememberstack/spine/review.py#L127-L230). No
shipped surface calls it: D108 deleted the `remember review` CLI, and no HTTP, SDK or
MCP operation exposes the queue. In practice, queued proposals are never decided.

## 3. Evidence

All numbers below are aggregate measurements from the owner's hosted remember.dev
project, taken while preparing D164 and this analysis. No entity, alias, document or
rationale content from that project appears in this corpus.

### 3.1 Cost follows document size, not change

- Registry shape: 1,364 active entities, 1,133 with profiles, 4,128 distinct alias
  lemmas. Neighbourhoods have mean 7.9, median 4 and maximum 76 members.
- The largest document's facts touch **609 entities and 2,941 lemmas**. Every one of
  the three document-wide passes nominates all of them, whether or not anything
  changed.
- In the job that hit the hosted 1,800 s task limit
  ([D164 analysis §1](bounded_profile_convergence_analysis.md#1-production-evidence-hosted-rememberdev-2026-11-28)),
  **zero profiles changed**, yet convergence re-checked every touched lemma. Before
  D164 each entity's profile was re-attested about 27 times in one task because it
  sat in many neighbourhoods.
- D164 made the same pass roughly 300 times cheaper (from ~287,052 queries to ~930)
  by batching and indexing, but kept the trigger breadth. Work per pass is still
  proportional to *touched lemmas × neighbourhood density*, runs three
  document-wide times per version, and sits inside stages whose purpose is fact
  processing. The D164 design records the remaining linear ceiling
  ([§4](../designs/bounded_profile_convergence_design.md#4-residual-bound-and-scope-boundary))
  and an unchosen continuation proposal for when it is approached.

A system that targets millions of documents needs the opposite shape: work
proportional to *the entities whose evidence actually changed*, and none of it on the
ingestion critical path.

### 3.2 The signal is wrong for identity

The hosted project holds **15 pending merge proposals** written by HAC. A manual
review judged **1 correct, 2 borderline and 12 wrong**. Every wrong proposal paired
two *related but distinct* entities: an endpoint and the service that implements it;
two different numbered decisions; a hosting provider and a product hosted on it.
Auto-merge is off, so **0 merges were applied**; had it been on, at most one of the
fifteen would have been a correct merge.

Why this happens is structural, not a tuning problem. A profile is a short prose
summary plus the eight most-supported facts about the entity, embedded as one
vector. Two closely related entities are described by **the same facts seen from both
ends**. An invented neutral example:

| Entity | Salient facts (abridged) |
|---|---|
| "billing endpoint" | billing endpoint is implemented by billing service; billing endpoint returns invoices; billing endpoint requires an API key |
| "billing service" | billing service implements billing endpoint; billing service generates invoices; billing service runs on the payments cluster |

The vocabulary overlaps almost completely, so the cosine distance is small, and HAC
glues them. The same happens in LoCoMo-style conversations: "Caroline" and
"Caroline's LGBTQ support group" share most of their facts ("Caroline attends the
support group", "the support group meets on Fridays and Caroline speaks there").
Cosine similarity of profile embeddings answers *"are these about the same topic?"*,
while convergence needs *"are these the same referent?"*. Tightening the cut makes
the related pairs slightly less likely to merge, but it also loses the true
duplicates, which are precisely the pairs with *thin* profiles (a fragment minted
before facts existed) whose vectors drift furthest from the full entity.

### 3.3 A better decider already exists in the engine

D126 made Jev — TypeSafe's System One model `jev-latest`, served through
OpenRouter's `/systemone` endpoint with zero-data-retention routing — the default fact
adjudication engine
([design](../designs/jev_adjudication_design.md),
[port](../../src/rememberstack/ports/systemone.py),
[adapter](../../src/rememberstack/adapters/typesafe.py)). D126 was adopted partly
because generative models made "false merges on shared topical context" when deciding
whether two propositions are the same. Identity convergence is the same shape of
problem one level up.

What Jev offers, verified against TypeSafe's public documentation on 2026-11-30
([Choice](https://docs.typesafe.ai/primitives/choice.md),
[Confidence](https://docs.typesafe.ai/confidence.md),
[State](https://docs.typesafe.ai/concepts/state.md)):

- A **Choice** question names a closed set of options with a description each. The
  answer returns the chosen option, a **probability for every option** (summing to 1)
  and a confidence derived from how peaked that distribution is. For a three-option
  Choice, confidence is `(3 × largest probability − 1) / 2`, so thresholds can be
  stated directly on the probability of the option the code acts on.
- TypeSafe's guidance is to act automatically only in a high-probability band,
  route a middle band to caution, and not act on a low band, with **stricter
  thresholds for destructive actions** — exactly the shape a merge needs.
- State is arbitrary JSON evaluated as data; all questions see the same state and are
  answered independently.
- Price: $0.042 per million input tokens, output free (the adapter's own pricing,
  [`typesafe.py`](../../src/rememberstack/adapters/typesafe.py), i.e. about $0.00042
  per 10,000 input tokens). OpenRouter reports the billed `usage.cost` and the
  serving model verbatim (for example `typesafe/jev-1.13-20260917`).

## 4. Requirements for the replacement (owner decisions, 2026-11-30)

1. All post-hoc merge checking leaves the ingestion stages and becomes a periodic
   job. Profile refresh stays inline, because recognition (T3/T4) needs current
   profiles.
2. Every trigger records the entity in a durable *needs identity check* set — only
   entities whose profile actually changed, which includes the first profile of a
   newly minted entity. Duplicate touches coalesce. A check that fails stays queued.
   No fragile locks or gates.
3. Cosine and name similarity only **nominate** candidate pairs. Jev **decides**
   with a Choice of `same` / `different` / `insufficient`.
4. A **pair decision log** keyed by both entity ids, both profile input hashes, the
   Jev model, the question version and the state configuration, so an unchanged pair
   is never paid for twice.
5. No chaining: every absorbed entity is judged `same` directly against the survivor.
   Size and blast-radius guards stay. Merges stay reversible.
6. Merges are applied automatically; auto-merge is **on by default** with a setting to
   turn it off (supervisor decision, 2026-11-30, following the owner's "split early,
   merge late" model: D167 makes recognition conservative, which only works if
   convergence actually merges). Calibration is release qualification, not a reason to
   ship it off. The LoCoMo protocol settles the job before answering and conv-42 is
   measured with auto-merge on.
7. Per-change cost is proportional to what changed, using set-based SQL.
8. A minimal agent surface (API, CLI, MCP): list recent merges, unmerge, list and
   decide pending pair proposals (superseded by §12: list merges, unmerge, record an
   explicit pair decision). Reversibility must be reachable without spine code.
9. Entity order is a calibration measurement with an explicit rule: above a stated
   order-flip tolerance, ask both orders and require agreement.
10. After a merge, the survivor's facts are consolidated through the existing fact
    adjudication, bounded and idempotent (§11). (Withdrawn 2026-12-03, §13.)

## 5. Alternatives considered

### 5.1 Keep HAC, tighten the cut (rejected)

Lowering `distance_cut` from 0.15 to, say, 0.05 leaves both defects in place. The
trigger breadth (§3.1) does not change. The signal (§3.2) does not change either:
related entities with mirrored facts are among the *closest* pairs in profile space,
while genuine duplicates with thin fragment profiles are among the *farthest*. A
stricter cut removes true merges faster than false ones. There is also no calibration
record for any cut; `ClusterConfig` itself says auto-merge must stay off "until a
profile-space clustering cut has evaluation provenance".

### 5.2 A generative LLM judge (rejected)

Asking a chat model "are these the same?" was tried for proposition identity and is
the failure D126 documents: shared topical context produced confident false merges,
and generated "confidence" numbers are not calibrated probabilities, so a threshold
on them does not bound an error rate. A generative call also costs more per pair
(`gpt-6-luna` at $0.10 per million input tokens plus output, versus Jev's $0.042 and
no output charge) and needs output-format repair. Jev returns a calibrated
distribution over a closed set, which is what a threshold needs.

### 5.3 Inline Jev inside the stages (rejected)

Replacing HAC with Jev but keeping the call sites would keep the trigger breadth and
put network calls on the ingestion critical path: one large document would issue
thousands of provider calls inside `adjudicate_supersession`, `reconcile` and
`label_relation`, three times over, each attempt replayed on retry. It would also
couple ingestion availability to a second provider. The periodic job decouples them:
facts land and become searchable immediately; identity converges shortly after.

### 5.4 Full-registry periodic sweep (rejected as the steady-state mechanism)

Re-checking every entity on a timer is simple, but its cost is proportional to the
registry, not to change. At 10⁷ entities and ~8 candidate pairs each, every sweep
would re-evaluate ~4–8 × 10⁷ pairs even when nothing changed. Even with a pair cache
that makes unchanged pairs free of provider cost, the nomination SQL still scans the
whole registry. The design keeps a sweep only as a **one-time seed** when the
convergence generation changes (new question version, model, thresholds or
auto-merge setting), where re-evaluating everything is the point.

### 5.5 One work-ledger row per entity (rejected)

The work ledger's idempotency key is `(deployment, target, stage, component
version)`. A completed row with the same key blocks re-enqueue, so "entity X changed
again" would need a content hash in the key, producing one ledger row per profile
change and one task per entity. That multiplies per-task overhead and defeats
set-based processing. A dedicated coalescing table ("dirty set") plus one periodic
ledger task that drains it in batches is simpler and cheaper.

### 5.6 All candidates of one entity in one Jev call (rejected)

Asking one Choice question per candidate over a shared state that contains the
changed entity and all its candidates would send the changed entity's evidence once
instead of once per pair. But every verdict would then depend on which *other*
candidates were present, so it could not be cached under a pair key; adding one new
candidate would invalidate all verdicts of that entity. One pair per call keeps the
verdict a pure function of the two entities' evidence. The token saving is small
because each call is already cheap (§6).

### 5.7 Merge by transitive closure of `same` verdicts (rejected)

If A~B and B~C were enough to merge A, B and C, one confident but wrong link would
fuse two real groups (the "J. Smith" chaining failure described in
[registries §6](../designs/registries_design.md#6-clustering--reversibility-d21)). The
design requires a direct `same` verdict between the two *current roots* being merged,
on their current profiles, and absorbs star-shaped: per run, at most one merge per
connected component of qualifying pairs, always into the component's oldest root, so
every later merge is judged against the survivor's updated profile and fragments never
form a balanced tree of mid-sized roots that the guards would refuse to join (finding 1
of the D167 round-1 review).

### 5.8 Automatically split earlier merges on a later `different` (rejected)

HAC could split a merged member back out when the joint re-decision disagreed. Doing
the same with pair verdicts would need a separate "member-local" profile for every
absorbed entity and a survivor profile *without* that member, re-asked whenever
either changes. That is a second identity-maintenance loop with its own failure
modes, for an event that a calibrated high merge threshold makes rare. Reversal stays
explicit: an operator unmerge, which now also records a human cannot-link so the job
cannot re-merge the pair. With HAC gone, the member-local profiles kept on merged
rows "solely for joint neighbourhood re-decision" lose their only consumer
([`entity_vectors`](../../src/rememberstack/adapters/postgres_p1.py#L480-L489) is called
only from the clusterer) and are retired.

### 5.9 Keep the review queue as the default path (rejected)

> **Superseded by §12 (2026-12-02).** The reasoning below kept a review queue for
> auto-merge-off deployments and hub merges; the autonomy amendment removed the
> identity review path entirely.

The queue has no consumer on any shipped surface (§2.2), and the proposals it holds
are mostly wrong (§3.2). Routing every decision to it would make convergence a no-op
in practice. Human review keeps value in two places only: deployments that choose to
keep a human gate (auto-merge disabled), where the queue now receives Jev-filtered
proposals instead of cosine groups; and merges between two large entities ("hubs"),
where a wrong merge is most damaging and least likely to be noticed. D166 also adds
the minimal agent surface that lets people list and decide those proposals and undo
merges (design §10.1), so the queue finally has a consumer.

## 6. Cost model on the measured shape

Definitions: a *check* processes one entity from the needs-check set; it nominates up
to `name_candidates = 10` roots by spelling and up to `vector_candidates = 5` by
profile-vector nearest neighbour (starting points), removes the entity itself,
entities in the same identity closure and pairs with an effective cannot-link, and
asks Jev only for pairs whose verdict key changed.

**Tokens per call.** Each state carries, per entity: canonical name and up to ten
alias spellings (~40 tokens), profile summary (~60), eight salient facts (~200), three
source-claim contexts with titles and dates (~150); plus up to three facts that link
the two entities (~60) and the question (~250). Estimate **1,000–2,000 input tokens**,
so **$0.00004–$0.00008 per call**.

| Scenario | Pairs asked | Jev cost | Notes |
|---|---:|---:|---|
| Largest measured document, every touched profile changed (609 entities) | expected ~3,700; worst 9,135 | ~$0.16–$0.77 | worst = 609 × 15 with no shared pairs, 2,000 tokens/call |
| Same document re-ingested with 0 profile changes (the 1,800 s incident) | **0** | **$0** | nothing enters the set; stages run no convergence SQL |
| One-time seed of the hosted project (1,133 profiled entities) | expected ~6,000; worst ~17,000 | ~$0.36–$1.43 | paid once per convergence generation |
| Steady state, per changed entity | ≤ 15, typically ~8 | ≤ $0.0012 | only pairs whose key changed |
| Registry of 10⁷ entities, seed | ~5 × 10⁷ | ~$3,000 | one-time; run at the configured concurrency, off the ingestion path |

For comparison, one D164 document-wide pass on the measured shape costs no provider
money but ~930–1,590 SQL statements and 17–20 s of WAN time, three times per version,
and produces proposals that are 80 % wrong.

**Fact consolidation (§11; removed 2026-12-03, §13).** Each merge re-places the smaller side's current facts
against the other side, one Jev call per incoming fact that has at least one nominated
candidate (none otherwise). A D121 presentation with up to 20 candidate facts and
their source claims is larger than an identity state: estimate **2,000–5,000 input
tokens, $0.00008–$0.00021 per call**.

| Merge shape | Incoming facts | Consolidation cost |
|---|---:|---:|
| Thin fragment (the common case) into a protagonist | 1–20 | ≤ $0.004 |
| A LoCoMo conversation whose two speakers were split into ~20 fragments each (the D99/D100 scale) | ~400–800 | ~$0.03–$0.17 |
| Human-approved merge of two hubs with 5,000 facts on the smaller side | 5,000 | ~$0.40–$1.05 |

The smaller side bounds the work, every call is stored and reused on retry, and the
hub and closure guards keep the expensive shape out of the automatic path.

**Wall time.** Jev calls run concurrently inside the job (starting concurrency 8). At
an *assumed* 1 s per call (to be measured), the largest document's ~3,700 calls take
about 8 minutes, spread over successive job runs, none of it inside an ingestion
stage. Each run stops opening new checks after a 900 s budget, half the hosted
1,800 s task limit.

**SQL.** A run processes up to 256 checks with a fixed number of set-based statements
(load roots and hashes; one gather over all their spellings; one nearest-neighbour
lateral query; load cached verdicts and cannot-links; load state evidence; write
verdicts and cannot-links; delete completed requests) — about a dozen statements per
batch independent of batch size, plus one short transaction per applied merge.

**Storage.** The verdict table holds the *latest* verdict per entity pair, so it is
bounded by the number of nominated pairs (≈ entities × 8), not by the number of times
pairs were re-asked. Consequential verdicts are copied into their durable homes:
`merge_events.evidence`, `resolution_exclusions` and `review_queue`.

## 7. Failure and recovery behaviour

| Failure | Behaviour | Why it is safe |
|---|---|---|
| Profile publication commits but the process dies | The needs-check row was written in the same transaction as the profile | No lost trigger |
| Job task killed mid-run | Verdicts already written are durable; requests not yet deleted stay; merges are one transaction each | Re-run hits the verdict cache and repeats no paid call |
| Jev unavailable / invalid answer | The pair's entity keeps its request row, `failed_attempts` increments and `retry_after` backs off (capped); after a bounded number of attempts the row parks until a profile change, reseed or operator release; the run stops opening new checks on an availability failure | No retry storm, no head-of-line blocking, a fully parked deployment enqueues nothing; never silently merged or excluded |
| Profile changes while its check is in flight | The publication bumps the request's sequence number; the job deletes only the sequence it read | The newer change is checked again |
| Profile changes between verdict and merge | The merge transaction re-reads both profile hashes and refuses on mismatch | The publication already re-queued the entity |
| Merge target no longer active / already merged | `apply_merge`'s existing guards; the pair is skipped | No stale redirect |
| Survivor profile refresh after a merge fails | The merge transaction itself queues the survivor; the job refreshes queued entities whose profile is missing | Self-healing without waiting for new evidence |
| Two job runs overlap | Both may ask the same pair once (a few hundredths of a cent); the verdict upsert and `apply_merge` are idempotent | No lock needed for correctness |
| A consolidation call fails or its snapshot went stale | The item stays open and is retried; a stored answer is reused when the snapshot is unchanged; each item's writes commit together | No half-applied consolidation |
| An operator unmerges after consolidation | A short transaction marks the merge reversed and deletes open items (an in-flight item apply re-checks and drops its work); completed items reverse in per-item transactions; a fact changed since is not forced and its step records `reversal_result = kept` (no review item); an interrupted reversal is finished by the next run | Reversal never overwrites newer decisions and never freezes the deployment |
| The ledger task dead-letters | Any later profile publication enqueues the next slot; the next deployment setup also enqueues one | Durable requests outlive any single task |

**Wake-up without locks or timeouts.** A future `not_before` alone is not enough: a
writer that attached to a slot row just before that slot began can still be uncommitted
when the row is claimed, and a run that read an empty set would finish without seeing
it (round-1 design review). Three ways to close the gap were weighed:

1. *Bound the writers' transactions and schedule the slot beyond the bound.* The
   writers are not bounded in total time. The refresher's commit transaction sets a
   15 s statement timeout and a 15 s idle timeout, but those limit each statement and
   each idle gap, not the transaction. Merge transactions, review verdicts and setup
   seeding set no timeout at all. Making correctness depend on adding and maintaining
   timeouts everywhere is the fragile coupling the owner rejects.
2. *An advisory lock handshake.* Writers hold a shared lock and the run's final check
   takes it exclusively (round 1). The round-2 review found a real three-way deadlock:
   a queued exclusive request blocks new shared requests, and the seeding transaction's
   foreign-key check waits on a refresher's entity lock. Fixing it needs a global lock
   rank threaded through every writer — more machinery, and still a lock.
3. *Read which writers are in flight (chosen).* A writer upserts its request before
   enqueueing the slot, so it has a transaction id and holds the lock on it until its
   commit is visible. The run's final check first reads whether any such
   transaction-id lock is held (`pg_locks`), then, with a newer snapshot, the due work.
   If a writer that attached to the claimed slot is still uncommitted, the first read
   sees it and the run re-arms; if it committed, the second read sees its row.
   (`pg_snapshot_xip` was the first candidate, but it omits in-progress ids at or above
   the snapshot's `xmax`, so a lone writer holding the newest id would be missed; found
   while implementing slice 1.) Nothing waits and nothing
   is locked. The price is an occasional empty run when unrelated writes are in flight
   at a final check — a few indexed reads.

The design gives the case-by-case proof (§4.1) and the deadlock argument (§12). The
request table also drops its foreign key to `entities`: the key-share lock its check
took was the edge that let a seeding transaction wait on a refresher.

## 8. Calibration plan (D22)

Thresholds are starting points (`p_same ≥ 0.95` to merge, `p_different ≥ 0.90` to
write a cannot-link) until measured:

1. **Labelled pairs.** Draw candidate pairs from the nominator itself, stratified by
   nomination source (spelling / vector / both) and similarity band, on the retained
   LoCoMo Full-v45 stores (public conversations; examples: the many "Caroline" and
   "Melanie" fragments D99 and D100 recorded, versus "Caroline" and her support group
   or "Melanie" and her children). Add synthetic hard negatives for every observed
   failure class (endpoint vs implementing service, numbered decisions, provider vs
   hosted product, person vs their group or event, parent vs child with the same
   surname) and hard positives (nickname, possessive, inflection, abbreviation,
   thin-profile fragment). Labels are human-adjudicated, never produced by Jev
   (D22's circularity rule). Starting size: ≥ 200 pairs, ≥ 60 `same`, ≥ 100 hard
   `different` (*superseded by design §11 items 1 and 4*: ≥ 300 pairs with ≥ 150
   `same`, and the guarded stratum's own sizes, because a 0.97 Wilson bound needs at
   least 125 qualifying pairs). Public-content pairs are checked in as a benchmark fixture; a private
   deployment may add its own labels to its `golden_pairs` table, and only aggregate
   results leave it.
2. **Measure.** Run the exact question version and model over every labelled pair,
   in both entity orders, recording the three probabilities.
3. **Choose.** The merge threshold is the smallest value at which the Wilson 95 %
   lower bound on precision of `same` is ≥ 0.97 and no hard negative merges; the
   cannot-link threshold is the smallest value at which the Wilson lower bound on
   precision of `different` is ≥ 0.95 (a cannot-link is permanent, so it needs high
   precision too; *superseded by §12*: an automatic `pair_different` link now stands
   only while its verdict does, design §2). Report recall at both thresholds and the order-swap disagreement
   rate.
4. **Record** the result with the served model id and question version in
   `benchmarks/d166.md`. The record is part of release qualification (auto-merge is on
   by default, §10); a change of question version or served model invalidates it and
   requires a re-run before a release ships the change. Above a 2 % order-swap
   disagreement, the release asks both orders and requires agreement.

The hosted project's 15 owner-labelled proposals are re-evaluated privately as an
acceptance canary: the 12 wrong pairs must not merge; only aggregate counts are
reported.

## 9. What changes for LoCoMo

- **Auto-merge off:** the job writes verdicts, cannot-links and review proposals, but
  no entity row changes. (Superseded by §12: it writes no review proposals; it is a
  dry run that records `would_merge` or `guard_refused`.) Stored identity, retrieval and answers are unchanged.
- **Auto-merge on:** the job merges entities, which changes what `resolve_entity` and
  the graph return. The protocol therefore needs a new identity, an explicit settle
  step that runs convergence to completion after pipeline readiness and before
  answering, and its report checkpointed in the run. conv-42 is measured this way.
- **Consolidation** changes which facts are current for a merged survivor (duplicates
  fold, superseded states close), so the settle step waits for it too. (Removed
  2026-12-03, §13: the settle step waits for identity check requests only.)
- **Reuse boundaries (CLAUDE.md Rule 4):** no extraction, Selection, Claimify,
  chunking, embedding-input-policy, normalizer or resolver identity changes. Active
  entities' profile inputs and vectors are unchanged. New paid work is Jev calls
  keyed by the pair key, one consolidation call per incoming fact of a merge, and the
  survivor-profile re-embedding and label repair that any merge or fact decision
  already causes. Retiring merged rows' member-local profiles makes no provider call.

## 10. Decisions on the open questions (supervisor, 2026-11-30)

1. **Auto-merge default: on**, with a setting to turn it off. The calibration record
   is part of release qualification.
2. **Agent surface: yes, minimal** — list recent merges, unmerge, list and decide pair
   proposals, on API, CLI and MCP (design §10.1). (Superseded by §12: proposals are
   gone; the third operation records an explicit pair decision.)
3. **Entity order:** measured in calibration; above a 2 % order-flip tolerance the
   release asks both orders and requires agreement (design §7.2).
4. **Entities without facts:** accepted as a boundary. Under D167 recognition mints
   when candidates lack profile evidence; those entities enter the needs-check set when
   their facts land and their first profile is published.
5. **Member-local profiles:** retired, as proposed.
6. **Guards under split-early recognition** (agreed with the D167 design): both guards
   refuse only when *both* sides are large, so a protagonist absorbs single fragments
   one direct verdict at a time without a closure ceiling, while fusing two large
   groups goes to review. The hub guard counts **distinct documents** per root
   (`hub_document_cap`, starting 3) rather than mentions plus degree: under D167's
   document-local replay one long LoCoMo session can give a single-session fragment of
   a speaker over 100 mentions, and two such fragments would otherwise both count as
   hubs and never auto-merge. A fragment confined to one document always passes; two
   entities each evidenced by several independent documents still go to review.
7. **Fact consolidation after merges:** added (§11); removed again 2026-12-03 (§13).

## 11. What a merge leaves behind, and consolidation

> **Removed 2026-12-03 (§13).** The design no longer consolidates; a merge is a
> redirect (design §14). This section records what was found and weighed.

### 11.1 What happens today

- **Redirect only.** `apply_merge` sets the absorbed entity's `status='merged'` and
  `merged_into`, snapshots mention membership and appends `merge_events`
  ([`clustering.py:807-880`](../../src/rememberstack/spine/clustering.py#L807-L880)).
  No relation or observation row is touched; each keeps the entity id it was
  adjudicated under.
- **Reads re-point, never deduplicate.** The live graph's `relations_history` maps both
  endpoints through `v_memory_entity_survivor`
  ([`p9_17_0038:116-144`](../../src/rememberstack/spine/migrations/versions/p9_17_0038_postgres19_live_graph.py#L116-L144)),
  so both sides' facts appear under the survivor, each row separately. No retrieval
  path groups equivalent facts (the only text grouping, in `hydrate_claims`, is over
  claims).
- **Adjudication sees the closure only for new evidence.** `application_snapshot`
  nominates candidates with `subject_entity_id = ANY(:members)` over the survivor's
  closure ([`fact_application_inputs.py:48-140`](../../src/rememberstack/spine/fact_application_inputs.py#L48-L140)),
  so an assertion arriving *after* the merge is placed against both sides. Facts
  adjudicated *before* the merge were each placed against their own fragment only and
  are never compared again: adjudication is streaming, one incoming assertion at a
  time.
- **Superseded states stay open.** The default Jev engine never caps a predecessor:
  its translation keeps `updates`, `support_moves` and `contradict_with` empty
  ([`fact_adjudication.py:655-660`](../../src/rememberstack/spine/fact_adjudication.py#L655-L660),
  D126 §1C). Within one entity this is the documented streaming boundary; across a
  merge it is systematic, because "lives in Boston" on one fragment never saw "moved to
  Denver" on the other.
- **Profiles inherit the duplicates.** The survivor's profile aggregates the closure, so
  its eight salient facts can be filled with near-identical statements whose evidence
  is split between rows, which also weakens the next identity comparison.

### 11.2 Options

- **Do nothing; rely on retrieval.** Rejected: duplicates and stale open states are
  served as current truth, counts are split, and profiles degrade.
- **Deterministic dedup by identical triple or statement.** Rejected: D118 §3 forbids
  identity-by-equal-text (two tournaments can share participants and a date) and it
  cannot detect succession.
- **Re-run every original assertion of both sides through adjudication.** Rejected:
  completed applications are idempotent by design (a retry returns the recorded
  result), and replaying all evidence of a hub multiplies cost by evidence count.
- **Re-place the smaller side's facts against the other side through the existing
  writer's primitives (chosen).** One Jev call per incoming fact with D126's match and
  stance questions, a `keep`/`use_incoming` window question and one succession Choice.
  A dedicated consolidation entry point reuses the writer's support-pointer move,
  recount, window-update and projection-repair primitives rather than synthesizing a
  streaming `FactApplicationDecision` (which assumes one unapplied incoming application
  and a 100-assertion cap). It runs under D118's `application_block` coordination and
  stored-answer rule, keeps a transcript that unmerge replays backwards, is bounded by
  the smaller side and is idempotent per (merge, fact). Contradictions stay as two
  facts, so consolidation never rewrites contradiction groups and reversal never has to
  restore them.

The succession question is consolidation-only: adding it to streaming placement would
change D126's generation and every fact application's key, a separate decision.

## 12. Autonomy amendment: alternatives (2026-12-02)

> The 2026-12-03 simplification (§13) made several choices below moot: the principal
> table, the merge-order sequence, `keep_apart`'s merge choice, and every consolidation
> reversal alternative; and `human` now means "an explicit decision", with no
> attribution. The rest still describe the binding design.

The owner directed that identity be autonomous: no identity outcome waits for review
("Just ship it — no gates"). The amendment to the design and D166 weighed these
alternatives; each line names the choice and why.

- **Queue a guard-refused pair vs decide it at a stricter bar.** A stricter bar
  (`guarded_merge_accept`, unset until its own calibration passes): a queue nobody
  reads is a silent no-op (§3.2), and an uncalibrated bar must not merge, so refusals
  hold until a calibration record exists.
- **Rename the stored actor `human` vs keep it.** Keep `human`, redefined as "an
  explicit decision recorded by a principal": a rename breaks D160 expand-only
  compatibility and rolls the `memory_v1` surface hash for a wording change.
- **Reinstate retired explicit links by writes, or read them as standing, vs never
  retire explicit rows.** Never retire them: an explicit merge retires only automatic
  rows, and no row is consulted inside one closure, so an explicit keep-apart binds
  again by itself once explicit reversals separate its entities — with neither
  reinstatement writes nor a retired-row read rule, and no downgrade or rolling-upgrade
  residual.
- **LIFO-only unmerge vs reversing any merge.** Any merge is reversible, sibling and
  interior alike: LIFO would refuse the common sibling case the star rule produces.
  Its fact consolidation scope is kept to the reversed merge's own items. A rule that
  also reversed other merges' items touching the detached side was weighed and
  rejected: it needs newest-first ordering across merges, a wait rule behind backing-off
  or parked siblings and a monotonic completion order, while an item apply's side guard
  already stops new wrong folds; what stays (completed folds of other merges) is a
  named residual, not reported: an unmerge's counts cover its own merge only, so a
  caller cannot read them as everything the detached entity still carries.
- **Retire `pair_different` links at reseed vs a standing predicate.** A standing
  predicate read at nomination: the reseed write violated the retirement check, missed
  rows written before outcomes existed and inverted the lock order; the predicate
  needs no write, lock or constraint.
- **A floating model alias vs a pinned Jev release.** The pinned `jev_release`: a
  provider-side upgrade must not change what an unchanged pair is told, and the
  calibration record must measure the release the job asks; moving releases costs one
  declared re-ask per pair.
- **One migration with a deadlock retry vs one revision per table.** One revision per
  hot table: the live writers take these tables in conflicting orders, so any
  multi-table `ACCESS EXCLUSIVE` revision can close a lock cycle, and a runner retry
  helps only when the migration is the transaction aborted, not the job or forget it
  would abort instead.
- **Fail identity slots at run time vs refuse the profile at build.** Refuse at build,
  whatever the facts layer says: a stored facts setting can be switched on later, D167's
  recognition needs System One anyway, and a slot that fails at claim leaves only
  dead-lettered work behind.
- **A new principal table vs reusing `ingest_principals`.** Reuse it, with its
  trusted-perimeter headers and `ON DELETE SET NULL`: one typed principal per caller
  across ingest and identity, one erasure story, and no second trust rule.
- **Order merges by timestamp vs a sequence.** A `merge_seq` drawn under the
  identity epoch: `decided_at` is the transaction start, not the order merges took
  effect, a clock can step back, and `merge_id` is random; rows written before the
  column stay NULL and order first by `(decided_at, merge_id)`, so no table backfill.
- **`keep_apart` reverses the branch merge vs any merge on the path.** Any merge edge
  on the path between the two ids, automatic before explicit, then newest: choosing
  only between the two branch edges under their deepest common entity could undo an
  explicit merge above an automatic one on a single path and revive a keep-apart the
  explicit merge had overridden.
- **Filter known-different pairs at nomination vs at the cached-verdict lookup.** At
  nomination, by the standing `pair_different` arm: the lookup would also compare the
  alias digest, but it runs after each source's nomination slots are filled, so
  known-different neighbours would spend those slots on every check; the alias
  residual is the price.
- **A reversal whose sides were re-joined: keep it requested vs record `kept`.** Record
  `kept`, a terminal residual: a requested reversal with joined sides would re-arm a
  slot every backoff interval for as long as the join stands, or need a waiting state
  that some later reversal re-arms.
- **Another merge's completed folds: report vs name.** Named, not reported: a read-time
  report (`kept_by_other_merges`) was built and dropped as machinery whose only job was
  to report the residual; each item's own state records what it did.
- **Reverse chained folds transitively vs state a residual.** A named residual:
  undoing a later merge's fold whole leaves duplicates under a standing merge with no
  way to re-queue its item, and moving single applications back along the chain would
  also have to unwind windows; the case stays visible as `kept`.

## 13. Simplification (2026-12-03)

After the slice-2 design amendment (#722) merged, its post-merge review returned one
ordering defect and four major consolidation defects. The owner then cut the scope.

**What the review found.** (1) Setup published a new target generation without the
identity epoch, so a merge transaction that had read the old target under the epoch
could still commit a merge under superseded settings, for example after auto-merge was
switched off; a reseed cannot undo a redirect. (2) Forgetting one document erased a
fold's whole reversal transcript, so a later unmerge could not move a surviving
document's evidence back and left it on the wrong entity. (3) When two reversals
shortened the same fact's window, backoff could run the older one first; it recorded
`kept` against the newer window, the newer one then restored an intermediate window,
and the original was lost. (4) Dropping the consolidation table on downgrade destroyed
the only record of how to undo folds already applied to the fact tables. (5) Moving all
of a folded fact's applications removed the evidence links that belief-time queries
need, so a query before the fold could see neither fact.

**Why cut rather than fix.** Each of (2)–(5) needed new machinery — per-application
erasure-aware provenance, an apply-order rule across backoff, a fenced and refusing
downgrade, historical evidence associations — on top of a reversal contract already
carrying frozen sides, side guards, chained-fold residuals and never-parking backoff.
The harm consolidation repairs (duplicate or stale facts on a merged survivor) is real
but unmeasured, and new evidence after a merge is already placed against the whole
closure. Principal attribution and `merge_seq` were read by nothing outside
consolidation and `keep_apart`'s automatic reversal, and that reversal made the engine
guess which merge a caller wanted undone.

**What changed.**

- Fact consolidation is out of scope. The conv-42 evaluation decides whether it
  returns; if it does, it returns as a non-reversible design and a new decision.
- Explicit decisions are stored as `human` with no attribution; no `principal_id`
  column, foreign key, check or header handling. Document-ingestion principals are
  unaffected.
- No `merge_seq`; merges are listed by `decided_at` for display.
- `keep_apart` on two ids already in one closure is refused with `already_merged`,
  listing the unreversed forward merges on the path between them; the caller unmerges
  the one it chooses. Unmerge itself is unchanged.
- Downgrades are plain; the concurrent-index revision keeps its online-only refusal,
  and slice 1's downgrade refusal stays.
- Setup publishes the target generation under the identity epoch held exclusive, and
  the merge transaction re-reads the target under the epoch it holds through commit,
  which closes (1).
- The settle report's `remaining` is `{unparked, parked}` over identity check requests.

The alternative of fixing (2)–(5) was rejected as the larger change with the smaller
expected value; the alternative of keeping attribution "because it is cheap" was
rejected because two refusing downgrades, a foreign key and a lock-order exception are
not cheap and nothing reads the column.
